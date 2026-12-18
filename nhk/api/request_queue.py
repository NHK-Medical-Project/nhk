"""The Operations queue of Requests (V3 ticket 10; spec: Requests and Reminders on ERPNext Task).

A Sales Person raises a Request (`nhk.api.sales_person.raise_request`): a Task
with a Request Type, Open, assigned to nobody. It waits in one queue shared by
everyone in Operations; whoever is free takes it.

* **Take** moves it to Working and assigns it to the taker (an open ToDo, the
  desk's Assigned To). The first taker owns it: anyone else is refused while that
  assignment is open.
* **Complete** marks it Completed, which closes the assignment; the Sales Person
  sees Complete in their Tasks tab, and their phone is alerted (`nhk.overrides.task`,
  V3 ticket 15). Only its taker may complete a taken Request;
  an untaken one can be completed at once. A Pickup Request is answered by
  assigning the Pickup on the Sales Order as usual, then completed here by hand.

The desk buttons (`public/js/task.js`, the Tasks section on the Sales Order in
`public/js/sales_order.js`) and the Office tab (`nhk.api.ops.requests`,
`take_request` and `complete_request`, ticket 13) call these same functions, so
the rules live only here. Every function refuses anyone outside
Operations (`OPERATIONS_ROLES`) before reading its arguments.

Who holds a Task is read from its open ToDos, not from a field of its own, so an
assignment made or taken off with the desk's Assign To counts the same.
"""

import frappe
from frappe import _
from frappe.desk.form import assign_to
from frappe.utils import cstr, get_fullname, today

from nhk.api import notify
from nhk.api.sales_order_lock import assert_operations, is_operations
from nhk.api.sales_person import (
	CLOSED_STATUSES,
	PRIVATE,
	REQUEST_TYPE,
	REQUEST_TYPE_FIELD,
	SALES_ORDER_FIELD,
	TASK,
	login_of,
	task_rows,
)

#: Task statuses that are still to be done. ERPNext's Overdue job no longer sets
#: Overdue on a Request (`nhk.overrides.task`), but one may already have it.
OPEN_STATUSES = ("Open", "Overdue", "Working", "Pending Review")


def urgent_types():
	"""The Request Types with the Urgent check (owner, ticket 13): urgent wherever the queue is shown and counted
	(spec stories 62 and 69), and alerted to every NHK Admin who is not a Sales Person when raised (`nhk.api.notify._nhk_admins`). Urgent call is
	ticked once by `nhk.patches.v3_0.mark_urgent_call_urgent`; afterwards the desk decides."""
	return set(frappe.get_all(REQUEST_TYPE, filters={"urgent": 1}, pluck="name"))


class AlreadyTaken(frappe.ValidationError):
	"""Someone else in Operations has taken this Request."""


def _holders(names):
	"""{task: [users]} for each Task in `names` with an open assignment, oldest assignment first."""
	if not names:
		return {}
	holders = {}
	for t in frappe.get_all(
		"ToDo",
		filters={"reference_type": TASK, "reference_name": ["in", list(names)], "status": "Open"},
		fields=["reference_name", "allocated_to"],
		order_by="creation asc",
		ignore_permissions=True,
	):
		holders.setdefault(t.reference_name, []).append(t.allocated_to)
	return holders


def _actions(row, held_by, user):
	"""What `user` may do with this row: `take` and `complete` on an untaken Request, `complete` on
	one they took, nothing on one someone else took, on a closed one, or on a Task that is not a Request."""
	if not row["request_type"] or row["task_status"] in CLOSED_STATUSES:
		return []
	if not held_by:
		return ["take", "complete"]
	return ["complete"] if user in held_by else []


def _rows(filters, order_by):
	"""`task_rows` with who holds each Task, whether it is an urgent call, its Sales Order's state, and what the
	caller may do with it."""
	rows = task_rows({**filters, PRIVATE: ["!=", 1]}, order_by=order_by)
	holders = _holders([r["name"] for r in rows])
	orders = _order_states({r["sales_order"] for r in rows if r["sales_order"]})
	user = frappe.session.user
	urgent = urgent_types()
	for row in rows:
		# The Office tab opens an order only through `nhk.api.ops.sales_order`, which serves submitted orders
		# alone; a Request is often raised on a fresh draft from the order form. Any other order is shown as
		# Draft or Cancelled and not opened. (Not the order's `status`: NHK's form drafts say Pending.)
		state = orders.get(row["sales_order"])
		row["sales_order_submitted"] = state == "Submitted"
		row["sales_order_state"] = state
		held_by = holders.get(row["name"], [])
		row["taken_by"] = held_by[0] if held_by else None
		row["taken_by_name"] = get_fullname(held_by[0]) if held_by else None
		row["urgent"] = row["request_type"] in urgent
		row["actions"] = _actions(row, held_by, user)
	return rows


ORDER_STATES = {0: "Draft", 1: "Submitted", 2: "Cancelled"}


def _order_states(names):
	"""{sales order: Draft, Submitted or Cancelled} for each of `names`."""
	if not names:
		return {}
	return {o.name: ORDER_STATES[o.docstatus] for o in frappe.get_all("Sales Order",
		filters={"name": ["in", list(names)]}, fields=["name", "docstatus"])}


def _row(name):
	return _rows({"name": name}, order_by="creation asc")[0]


@frappe.whitelist()
def queue():
	"""Every open Request from every Sales Person, oldest first, with who has taken each.

	Private Reminders and Tasks that are not Requests are never in it.
	"""
	assert_operations()
	return _rows({REQUEST_TYPE_FIELD: ["is", "set"], "status": ["in", OPEN_STATUSES]},
		order_by="creation asc, name asc")


@frappe.whitelist()
def desk_tasks():
	"""The Operations workspace's tasks column (V3 ticket 21, the client's item 5): every open Request, as
	`queue` lists it, and every other open Task, oldest first, with what the caller may do with each. A Sales
	Person's private Reminders are never in it.

	`request_types` are the Request Types with their Urgent check, for the column's filters.
	"""
	assert_operations()
	urgent = urgent_types()
	return {
		"rows": _rows({"status": ["in", OPEN_STATUSES]}, order_by="creation asc, name asc"),
		"request_types": [{"name": name, "urgent": name in urgent}
			for name in frappe.get_all(REQUEST_TYPE, order_by="name asc", pluck="name")],
	}


@frappe.whitelist()
def order_tasks(sales_order):
	"""The Tasks on one Sales Order for its Tasks section: its Requests and any other Task Operations made
	on it, newest first, open or closed. A Sales Person's private Reminders are left out."""
	assert_operations()
	return _rows({SALES_ORDER_FIELD: cstr(sales_order)}, order_by="creation desc, name desc")


@frappe.whitelist()
def task_actions(name):
	"""What the caller may do on the Task form: `actions` as `queue` gives them, whether they may assign it to
	a Sales Person, and who has taken it. Nothing for anyone outside Operations, and nothing is refused, so
	the form can ask on every load."""
	none = {"actions": [], "can_assign": False, "taken_by_name": None}
	if not is_operations():
		return none
	task = frappe.db.get_value(TASK, cstr(name), ["name", "status", PRIVATE], as_dict=True)
	if not task or task[PRIVATE]:
		return none
	row = _row(task.name)
	return {
		"actions": row["actions"],
		"can_assign": not row["request_type"] and task.status not in CLOSED_STATUSES,
		"taken_by_name": row["taken_by_name"],
	}


def _task(name, for_update=False):
	"""The Task `name` with what the rules here read; a private Reminder is refused as if it were not there.

	`for_update` locks its row until the transaction ends, so two takers queue behind each other.
	"""
	task = frappe.db.get_value(TASK, cstr(name), ["name", "status", REQUEST_TYPE_FIELD, PRIVATE],
		as_dict=True, for_update=for_update)
	if not task or task[PRIVATE]:
		frappe.throw(_("Task {0} not found.").format(name), frappe.DoesNotExistError)
	return task


def _request_for_update(name):
	"""The Request `name`, its row locked (`_task`)."""
	task = _task(name, for_update=True)
	if not task[REQUEST_TYPE_FIELD]:
		frappe.throw(_("Task {0} is not a Request.").format(task.name))
	return task


def _refuse_if_taken_by_another(task, user):
	held_by = _holders([task.name]).get(task.name, [])
	if held_by and user not in held_by:
		frappe.throw(
			_("{0} has already taken {1}.").format(", ".join(get_fullname(u) for u in held_by), task.name),
			AlreadyTaken,
			title=_("Already taken"),
		)
	return held_by


def _assign(task, user, held_by):
	"""Assign `task` to `user` (an open ToDo, the desk's Assigned To) unless they already hold it."""
	if user not in held_by:
		assign_to.add({"assign_to": [user], "doctype": TASK, "name": task.name}, ignore_permissions=True)


def _save(task, **values):
	"""Write `values` on the Task through its own save, so ERPNext's Task rules run (Completed closes the
	assignments). The caller's Operations role was checked; the desk's Task rights are not needed."""
	doc = frappe.get_doc(TASK, task.name)
	doc.update(values)
	doc.save(ignore_permissions=True)


@frappe.whitelist(methods=["POST"])
def take(name):
	"""Take a Request: assign it to the caller and move it to Working. Taking one's own again changes nothing.

	Refused when someone else has taken it, or when it is Completed or Cancelled.
	Returns the Request as `queue` lists it.
	"""
	assert_operations()
	user = frappe.session.user
	task = _request_for_update(name)
	if task.status in CLOSED_STATUSES:
		frappe.throw(_("{0} is already {1}.").format(task.name, _(task.status)))
	_assign(task, user, _refuse_if_taken_by_another(task, user))
	if task.status in ("Open", "Overdue"):
		_save(task, status="Working")
	return _row(task.name)


@frappe.whitelist(methods=["POST"])
def complete(name):
	"""Mark a Request Completed, by the caller, today. Completing it closes its assignment.

	Refused when someone else has taken it, or when it is Cancelled. Completing
	a Completed one again changes nothing. Returns the Request as `queue` lists it.
	"""
	assert_operations()
	user = frappe.session.user
	task = _request_for_update(name)
	if task.status == "Cancelled":
		frappe.throw(_("{0} is Cancelled.").format(task.name))
	if task.status != "Completed":
		_refuse_if_taken_by_another(task, user)
		_save(task, status="Completed", completed_by=user, completed_on=today())
	return _row(task.name)


@frappe.whitelist(methods=["POST"])
def assign_to_sales_person(name, sales_person):
	"""Hand a Task to a Sales Person: it shows under `assigned` in their Tasks tab
	(`nhk.api.sales_person.tasks`).

	The desk's own Assign To offers only desk logins, and a Sales Person's login
	is a Website User, so the desk calls this with the Sales Person instead. It
	is an ordinary assignment (an open ToDo), so the desk shows and removes it as
	any other. A new assignment alerts the Sales Person's phone after commit
	(`nhk.api.notify.task_assigned`). Assigning the same person again changes nothing.

	A Request is refused: whoever holds a Request has taken it, so handing one to a
	Sales Person would lock Operations out of it. Make a Task for them instead.
	"""
	assert_operations()
	task = _task(name)
	if task[REQUEST_TYPE_FIELD]:
		frappe.throw(_("{0} is a Request for Operations. Make a new Task for the Sales Person instead.")
			.format(task.name))
	user = login_of(sales_person)
	if not user:
		frappe.throw(_("{0} has no app login to assign a Task to.").format(sales_person))
	held_by = _holders([task.name]).get(task.name, [])
	_assign(task, user, held_by)
	if user not in held_by:
		# A new assignment: their phone is told after commit (V3 ticket 15).
		notify.task_assigned(task.name, user)
	return {"name": task.name, "assigned_to": user}


# ---------------------------------------------------------------------------
# a Sales Person's private Reminders stay theirs in the desk
# ---------------------------------------------------------------------------
# Operations may read every Task in the desk (`nhk.patches.v3_0.task_permissions_for_operations`). A private
# Reminder (ticket 11) is still its Sales Person's alone (spec story 42): these two hooks keep it out of
# everyone else's Task list, reports and form.

def task_query_conditions(user=None):
	"""`permission_query_conditions` for Task: private Reminders only for the login that made them."""
	user = user or frappe.session.user
	owner = frappe.db.escape(user)
	return "(ifnull(`tabTask`.`{0}`, 0) = 0 or `tabTask`.`owner` = {1})".format(PRIVATE, owner)


def task_has_permission(doc, ptype=None, user=None, debug=False):
	"""`has_permission` for Task: no one but its maker may open a private Reminder; otherwise the usual rights
	(a hook can only take rights away, so True leaves them as they are)."""
	user = user or frappe.session.user
	return not (doc.get(PRIVATE) and doc.owner != user)
