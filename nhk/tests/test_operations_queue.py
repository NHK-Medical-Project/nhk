"""Operations works the Request queue in the desk (V3 ticket 10): the shared queue,
Take and Complete, Tasks assigned to a Sales Person, and ERPNext's daily Overdue
job leaving Requests alone.

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_operations_queue.py

Needs `bench migrate` (ticket 09's Request types and Task fields, and the Task
permissions for Operations). Every Task, Sales Order and User made here is
deleted afterwards, with the assignments on them. The Operations logins are made
for each test; Sales Person logins are the site's own, and the two tests that
assign them a Task send no assignment notice.
"""

import contextlib
import sys
import uuid

import frappe
from frappe.utils import add_days, today

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from test_order_form import _as, _sales_users, _submit
from test_requests import _raise

from nhk.api.sales_order_lock import OPERATIONS_ROLES
from nhk.api.sales_person import TASK


@contextlib.contextmanager
def _no_assignment_notices():
	"""Frappe queues a notice to whoever is assigned a Task; a worker would write it after the test has
	deleted the Task, and nothing would delete it. Notices are not this ticket's (ticket 15), so none here."""
	from frappe.desk.form import assign_to

	notify = assign_to.notify_assignment
	assign_to.notify_assignment = lambda *args, **kwargs: None
	try:
		yield
	finally:
		assign_to.notify_assignment = notify


def _sales_person_only():
	"""A login that resolves to exactly one enabled Sales Person and holds no Operations role.

	On this site some Sales Persons are office staff with NHK Admin as well
	(`_sales_users` picks those first); they are Operations by role, so they
	cannot show what a Sales Person alone is refused. The phone-check login
	(`*@nhk-test.local`) sorts last, so a phone check in progress is not disturbed.
	"""
	rows = frappe.db.sql(
		"""
		select e.user_id from `tabSales Person` sp join `tabEmployee` e on e.name = sp.employee
		where sp.enabled = 1 and sp.is_group = 0 and coalesce(e.user_id, '') != ''
			and e.user_id not in (
				select parent from `tabHas Role` where parenttype = 'User' and role in %(roles)s)
		group by e.user_id having count(*) = 1
		order by e.user_id like '%%@nhk-test.local', e.user_id
		""",
		{"roles": [*OPERATIONS_ROLES, "System Manager"]},
		pluck=True,
	)
	assert rows, "the site needs a sales person with a login and no Operations role"
	return rows[0]


def _two_sales_users():
	"""Two Sales Person logins, the second with no Operations role (`_sales_person_only`)."""
	only = _sales_person_only()
	return next(u for u in _sales_users(3) if u != only), only


def _operations(cleanup, role="NHK Admin"):
	"""A new enabled desk login holding one role (an Operations role unless asked) and nothing else."""
	email = "v3.ops.%s@nhk-test.local" % uuid.uuid4().hex[:8]
	# `in_test`: the Contact a new login gets is made now, not by a worker after the clean-up.
	in_test, frappe.flags.in_test = frappe.flags.in_test, True
	try:
		frappe.get_doc({
			"doctype": "User", "email": email, "first_name": "Ops " + email[7:11], "send_welcome_email": 0,
			"user_type": "System User", "roles": [{"role": role}],
		}).insert(ignore_permissions=True)
	finally:
		frappe.flags.in_test = in_test
	cleanup.add("User", email)
	# A new login gets a Contact, which deleting the login only unlinks.
	for contact in frappe.get_all("Contact", filters={"user": email}, pluck="name"):
		cleanup.add("Contact", contact)
	return email


def _queue(user):
	from nhk.api import request_queue

	return {r["name"]: r for r in _as(user, request_queue.queue)}


def _take(user, name):
	from nhk.api import request_queue

	return _as(user, request_queue.take, name)


def _complete(user, name):
	from nhk.api import request_queue

	return _as(user, request_queue.complete, name)


def _open_assignees(name):
	return frappe.get_all("ToDo", filters={"reference_type": TASK, "reference_name": name, "status": "Open"},
		pluck="allocated_to")


def _refused(fn, error, says=None):
	try:
		fn()
	except error as exc:
		if says:
			assert says in str(exc), exc
		return exc
	raise AssertionError("not refused")


def _desk_task(cleanup, subject="Desk task", **fields):
	"""A Task made in the desk, not a Request."""
	task = frappe.get_doc({"doctype": TASK, "subject": "%s %s" % (subject, uuid.uuid4().hex[:6]), **fields})
	task.insert(ignore_permissions=True)
	cleanup.add(TASK, task.name)
	return task.name


# --------------------------------------------------------------------------
# the queue
# --------------------------------------------------------------------------

def test_operations_sees_every_open_request_from_every_sales_person(cleanup):
	mine, theirs = _sales_users(2)
	ops = _operations(cleanup)
	a = _raise(cleanup, mine, "Urgent call", "From the first")["name"]
	b = _raise(cleanup, theirs, "Doctor visit", "From the second")["name"]
	done = _raise(cleanup, mine, "Urgent call", "Already done")["name"]
	frappe.db.set_value(TASK, done, "status", "Completed")
	desk = _desk_task(cleanup)

	rows = _queue(ops)
	assert a in rows and b in rows, list(rows)
	assert done not in rows and desk not in rows, list(rows)
	assert rows[a]["status"] == "Open" and rows[a]["taken_by"] is None, rows[a]
	assert rows[a]["raised_by"] and rows[a]["raised_by"] != rows[b]["raised_by"], (rows[a], rows[b])
	assert set(rows[a]["actions"]) == {"take", "complete"}, rows[a]
	# Oldest first: the queue is worked in the order it came in.
	names = list(rows)
	assert names.index(a) < names.index(b), names


def test_every_operations_role_works_the_queue_and_others_are_refused(cleanup):
	from nhk.api import request_queue

	user = _sales_person_only()
	name = _raise(cleanup, user, "Urgent call")["name"]
	for role in ("NHK Admin", "Sales User", "Sales Manager"):
		assert name in _queue(_operations(cleanup, role)), role

	outsider = _operations(cleanup, role="Projects User")
	for fn in (request_queue.queue, lambda: request_queue.take(name), lambda: request_queue.complete(name)):
		_refused(lambda: _as(outsider, fn), frappe.PermissionError)
	for fn in (request_queue.queue, lambda: request_queue.take(name), lambda: request_queue.complete(name)):
		_refused(lambda: _as(user, fn), frappe.PermissionError)
	assert frappe.db.get_value(TASK, name, "status") == "Open"


def test_operations_reads_the_requests_in_the_desk_task_list(cleanup):
	mine, theirs = _sales_users(2)
	ops = _operations(cleanup)
	a = _raise(cleanup, mine, "Urgent call")["name"]
	b = _raise(cleanup, theirs, "Urgent call")["name"]

	assert frappe.has_permission(TASK, "read", user=ops) and frappe.has_permission(TASK, "write", user=ops)
	assert frappe.has_permission(TASK, "create", user=ops)
	frappe.set_user(ops)
	try:
		listed = frappe.get_list(TASK, filters={"custom_request_type": ["is", "set"]}, pluck="name", limit=0)
	finally:
		frappe.set_user("Administrator")
	assert {a, b} <= set(listed), listed


def test_a_sales_person_sees_only_their_own_requests(cleanup):
	from nhk.api import sales_person

	theirs, mine = _two_sales_users()
	own = _raise(cleanup, mine, "Urgent call", "Mine")["name"]
	other = _raise(cleanup, theirs, "Urgent call", "Theirs")["name"]

	names = [r["name"] for r in _as(mine, sales_person.tasks)["requests"]]
	assert own in names and other not in names, names
	# Nor through the desk's own list, which a Sales Person login has no right to.
	frappe.set_user(mine)
	try:
		try:
			listed = frappe.get_list(TASK, pluck="name", limit=0)
		except frappe.PermissionError:
			listed = []
	finally:
		frappe.set_user("Administrator")
	assert other not in listed and own not in listed, listed


# --------------------------------------------------------------------------
# take and complete
# --------------------------------------------------------------------------

def test_taking_a_request_makes_it_working_and_assigns_it_to_the_taker(cleanup):
	from nhk.api import sales_person

	user = _sales_users(1)[0]
	ops = _operations(cleanup)
	name = _raise(cleanup, user, "Urgent call")["name"]

	row = _take(ops, name)
	assert frappe.db.get_value(TASK, name, "status") == "Working"
	assert _open_assignees(name) == [ops], _open_assignees(name)
	assigned_to = frappe.parse_json(frappe.db.get_value(TASK, name, "_assign"))
	assert ops in assigned_to, "not on the desk's Assigned To"
	assert row["status"] == "In Progress" and row["taken_by"] == ops, row
	assert row["actions"] == ["complete"], row
	shown = [r["status"] for r in _as(user, sales_person.tasks)["requests"] if r["name"] == name]
	assert shown == ["In Progress"], shown

	# Taking it again is harmless; the queue still shows it, taken.
	assert _take(ops, name)["taken_by"] == ops
	assert _open_assignees(name) == [ops]
	assert _queue(ops)[name]["taken_by"] == ops


def test_the_first_taker_owns_it_and_a_second_taker_is_refused(cleanup):
	from nhk.api.request_queue import AlreadyTaken

	user = _sales_users(1)[0]
	first, second = _operations(cleanup), _operations(cleanup)
	name = _raise(cleanup, user, "Urgent call")["name"]
	_take(first, name)

	exc = _refused(lambda: _take(second, name), AlreadyTaken)
	assert frappe.utils.get_fullname(first) in str(exc), exc
	_refused(lambda: _complete(second, name), AlreadyTaken)
	assert _open_assignees(name) == [first]
	assert frappe.db.get_value(TASK, name, "status") == "Working"
	assert _queue(second)[name]["actions"] == [], _queue(second)[name]


def test_completing_a_request_marks_it_complete_for_the_sales_person(cleanup):
	from nhk.api import sales_person

	user = _sales_users(1)[0]
	ops = _operations(cleanup)
	name = _raise(cleanup, user, "Urgent call")["name"]
	_take(ops, name)

	row = _complete(ops, name)
	task = frappe.db.get_value(TASK, name, ["status", "completed_by", "completed_on"], as_dict=True)
	assert task.status == "Completed" and task.completed_by == ops and str(task.completed_on) == today(), task
	assert row["status"] == "Complete" and row["actions"] == [], row
	assert _open_assignees(name) == [], "the taker's assignment is still open"
	assert name not in _queue(ops)
	shown = [r["status"] for r in _as(user, sales_person.tasks)["requests"] if r["name"] == name]
	assert shown == ["Complete"], shown
	# Done is done: taking it now is refused.
	_refused(lambda: _take(_operations(cleanup), name), frappe.ValidationError, says="Complete")


def test_an_untaken_request_can_be_completed_at_once(cleanup):
	user = _sales_users(1)[0]
	ops = _operations(cleanup)
	pickup_order = _submit(cleanup, user)
	date = add_days(today(), 2)
	name = _raise(cleanup, user, "Pickup", sales_order=pickup_order, expected_date=date)["name"]

	# A Pickup is answered by assigning the pickup on the order; the Request is then closed by hand.
	_complete(ops, name)
	assert frappe.db.get_value(TASK, name, ["status", "completed_by"]) == ("Completed", ops)


def test_only_requests_are_taken_from_the_queue(cleanup):
	ops = _operations(cleanup)
	desk = _desk_task(cleanup)
	user = _sales_users(1)[0]
	cancelled = _raise(cleanup, user, "Urgent call")["name"]
	frappe.db.set_value(TASK, cancelled, "status", "Cancelled")

	_refused(lambda: _take(ops, desk), frappe.ValidationError, says="not a Request")
	_refused(lambda: _complete(ops, desk), frappe.ValidationError, says="not a Request")
	_refused(lambda: _take(ops, "TASK-NO-SUCH"), frappe.DoesNotExistError)
	_refused(lambda: _take(ops, cancelled), frappe.ValidationError, says="Cancelled")
	_refused(lambda: _complete(ops, cancelled), frappe.ValidationError, says="Cancelled")
	assert _open_assignees(desk) == [] and _open_assignees(cancelled) == []


# --------------------------------------------------------------------------
# the Tasks section on a Sales Order
# --------------------------------------------------------------------------

def test_a_sales_orders_tasks_show_its_requests_and_tasks_with_their_actions(cleanup):
	from nhk.api import request_queue

	user = _sales_person_only()
	ops = _operations(cleanup)
	order, other = _submit(cleanup, user), _submit(cleanup, user)
	request = _raise(cleanup, user, "Call for order", sales_order=order)["name"]
	elsewhere = _raise(cleanup, user, "Call for order", sales_order=other)["name"]
	desk = _desk_task(cleanup, "Follow up", custom_sales_order=order)
	reminder = _desk_task(cleanup, "Private", custom_sales_order=order, custom_private=1)
	_take(ops, request)

	rows = {r["name"]: r for r in _as(ops, request_queue.order_tasks, order)}
	assert set(rows) == {request, desk}, rows
	assert rows[request]["request_type"] == "Call for order", rows[request]
	assert rows[request]["taken_by"] == ops, rows[request]
	assert rows[request]["actions"] == ["complete"], rows[request]
	assert rows[desk]["request_type"] is None and rows[desk]["actions"] == [], rows[desk]
	assert elsewhere not in rows and reminder not in rows
	_refused(lambda: _as(user, request_queue.order_tasks, order), frappe.PermissionError)


# --------------------------------------------------------------------------
# Tasks Operations assigns to a Sales Person
# --------------------------------------------------------------------------

def test_a_task_operations_assigns_to_a_sales_person_shows_in_their_tasks(cleanup):
	from nhk.api import request_queue, sales_person

	mine, theirs = _two_sales_users()
	ops = _operations(cleanup)
	order = _submit(cleanup, mine)
	task = _desk_task(cleanup, "Call the doctor back", custom_sales_order=order,
		exp_end_date=add_days(today(), 1))

	with _no_assignment_notices():
		_as(ops, request_queue.assign_to_sales_person, task, sales_person.current_sales_person(mine))
	assert _open_assignees(task) == [mine]
	assigned = {r["name"]: r for r in _as(mine, sales_person.tasks)["assigned"]}
	assert task in assigned, assigned
	assert assigned[task]["status"] == "Open" and assigned[task]["sales_order"] == order, assigned[task]
	assert assigned[task]["assigned_by"] == frappe.utils.get_fullname(ops), assigned[task]
	assert task not in [r["name"] for r in _as(theirs, sales_person.tasks)["assigned"]]
	assert task not in [r["name"] for r in _as(mine, sales_person.tasks)["requests"]]

	# Twice is harmless; a Sales Person cannot hand out work.
	_as(ops, request_queue.assign_to_sales_person, task, sales_person.current_sales_person(mine))
	assert _open_assignees(task) == [mine]
	_refused(lambda: _as(theirs, request_queue.assign_to_sales_person, task,
		sales_person.current_sales_person(theirs)), frappe.PermissionError)


def test_assigning_the_usual_desk_way_also_shows_in_their_tasks(cleanup):
	from frappe.desk.form import assign_to

	from nhk.api import sales_person

	user = _sales_users(1)[0]
	ops = _operations(cleanup)
	task = _desk_task(cleanup, "Visit Dr Rao")
	with _no_assignment_notices():
		_as(ops, assign_to.add, {"assign_to": [user], "doctype": TASK, "name": task})
	assert task in [r["name"] for r in _as(user, sales_person.tasks)["assigned"]]

	# Once it is done, or the assignment is taken off, it is no longer theirs to do.
	with _no_assignment_notices():
		_as(ops, assign_to.remove, TASK, task, user)
	assert task not in [r["name"] for r in _as(user, sales_person.tasks)["assigned"]]


def test_a_request_is_not_handed_to_a_sales_person(cleanup):
	"""Whoever holds a Request has taken it: handed to a Sales Person, it would lock Operations out."""
	from nhk.api import request_queue, sales_person

	user = _sales_users(1)[0]
	ops = _operations(cleanup)
	name = _raise(cleanup, user, "Urgent call")["name"]
	sp = sales_person.current_sales_person(user)
	_refused(lambda: _as(ops, request_queue.assign_to_sales_person, name, sp), frappe.ValidationError,
		says="Make a new Task")
	assert _open_assignees(name) == []
	assert set(_queue(ops)[name]["actions"]) == {"take", "complete"}


# --------------------------------------------------------------------------
# the Task form's buttons
# --------------------------------------------------------------------------

def test_the_task_form_offers_what_the_viewer_may_do(cleanup):
	from nhk.api import request_queue

	user = _sales_person_only()
	first, second = _operations(cleanup), _operations(cleanup)
	request = _raise(cleanup, user, "Urgent call")["name"]
	desk = _desk_task(cleanup)

	def actions(who, name):
		return _as(who, request_queue.task_actions, name)

	assert actions(first, request) == {
		"actions": ["take", "complete"], "can_assign": False, "taken_by_name": None}
	assert actions(first, desk) == {"actions": [], "can_assign": True, "taken_by_name": None}
	_take(first, request)
	assert actions(first, request)["actions"] == ["complete"]
	taken = actions(second, request)
	assert taken["actions"] == [] and taken["taken_by_name"] == frappe.utils.get_fullname(first), taken
	# Outside Operations the form offers nothing, and is not refused.
	assert actions(user, request) == {"actions": [], "can_assign": False, "taken_by_name": None}
	_complete(first, request)
	assert actions(first, request)["actions"] == []


# --------------------------------------------------------------------------
# a Sales Person's private Reminders stay theirs in the desk
# --------------------------------------------------------------------------

def test_operations_does_not_see_a_private_reminder_in_the_desk(cleanup):
	ops = _operations(cleanup)
	user = _sales_person_only()
	reminder = frappe.get_doc({
		"doctype": TASK, "subject": "Call Ravi " + uuid.uuid4().hex[:6], "custom_private": 1})
	_as(user, reminder.insert, ignore_permissions=True)
	cleanup.add(TASK, reminder.name)
	ordinary = _desk_task(cleanup)

	frappe.set_user(ops)
	try:
		listed = frappe.get_list(TASK, filters={"name": ["in", [reminder.name, ordinary]]}, pluck="name")
	finally:
		frappe.set_user("Administrator")
	assert listed == [ordinary], listed
	assert not frappe.has_permission(TASK, "read", doc=reminder.name, user=ops)
	assert frappe.has_permission(TASK, "read", doc=ordinary, user=ops)
	_refused(lambda: _take(ops, reminder.name), frappe.DoesNotExistError)


# --------------------------------------------------------------------------
# ERPNext's daily Overdue job
# --------------------------------------------------------------------------

def test_the_overdue_job_leaves_requests_alone_and_still_marks_ordinary_tasks(cleanup):
	from erpnext.projects.doctype.task.task import set_tasks_as_overdue

	user = _sales_users(1)[0]
	ops = _operations(cleanup)
	order = _submit(cleanup, user)
	past = add_days(today(), -2)
	pickup = _raise(cleanup, user, "Pickup", sales_order=order, expected_date=today())["name"]
	taken = _raise(cleanup, user, "Call for order", sales_order=order, expected_date=today())["name"]
	_take(ops, taken)
	for name in (pickup, taken):
		frappe.db.set_value(TASK, name, "exp_end_date", past, update_modified=False)
	ordinary = _desk_task(cleanup, "Ordinary", exp_end_date=past)
	frappe.db.commit()

	set_tasks_as_overdue()

	assert frappe.db.get_value(TASK, pickup, "status") == "Open"
	assert frappe.db.get_value(TASK, taken, "status") == "Working"
	assert frappe.db.get_value(TASK, ordinary, "status") == "Overdue"


if __name__ == "__main__":
	import harness
	raise SystemExit(harness.run(sys.modules[__name__]))
