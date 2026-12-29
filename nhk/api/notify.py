"""Push a phone about something that is now its user's to act on, and tell the
office when a technician answers a visit.

**The push.** One sender for every alert, each with an `event` in its data that
the app routes a tap by (V3 ticket 15; spec: Notifications). Every alert goes
to each enabled device on the recipient's NHK User (`nhk.api.devices`), is
queued only after the transaction commits, never fails what caused it, and is
muted by `frappe.flags.nhk_mute_notifications` (the test harness):

* `assigned` -- a visit is now a technician's (below; unchanged since V2).
* `order_from_form` -- a new Sales Order came in through a Sales Person's form
  link: to that Sales Person (`nhk.api.order_form.submit`).
* `request_completed` -- a Request was completed: to the Sales Person who raised
  it (`nhk.overrides.task`, so the desk's own status change counts too).
* `task_assigned` -- a Task was assigned to a Sales Person: to them
  (`nhk.api.request_queue.assign_to_sales_person`).
* `urgent_request` -- a Request of a type with the Urgent check was raised: to
  every enabled NHK Admin who is not a Sales Person, as the Office tab
  (`nhk.overrides.task`; V3 ticket 35).

V3 ticket 30 (the owner, 17 Dec) adds three for the Sales Person:

* `order_submitted` -- the office submitted their Sales Order (`on_submit`).
* `visit_completed` -- a technician's visit on their order is done: its
  completion time was just set (`on_update` on Technician Visit Entry).
* `reminder_due` -- one of their Reminders is due today (`reminders_due`, an
  hourly cron job in the day).

**The notifications page.** Each alert is also kept for each recipient, phone
or not, push working or not (`nhk.api.notifications`), before it is pushed.

No one is alerted about what they did themselves: an office Sales Person who
completes their own Request, or raises an urgent one, is not told.

**To the technician.** Hooked on Technician Visit Entry `on_update`, which
runs on insert as well: a visit with no previous version is a new assignment,
and one whose `technician_user_id` changed has been reassigned. Only the
technician who now holds the job is told.

The notification says enough to decide from the lock screen -- when, customer,
address, item -- and carries Accept / Reject (decided 2026-09-29; this reverses
an earlier choice to keep patient details off an off-duty phone). Buttons need
the app to draw the notification itself, so the message is **data only**, high
priority, sent through `firebase_admin` directly: `fcm_360ithub`'s
`send_fcm_notification` always adds a notification payload, which Android draws
without buttons. Its Firebase initialisation and its log are reused.

It is queued **only after the transaction commits** -- an assignment that rolls
back must not ping anyone -- and a failure never fails the assignment.

**To the office.** `tell_office` is called when the technician accepts or
rejects (`nhk.api.staff`). The user who assigned the visit, or last reassigned
it (`assigned_by`, falling back to `owner`), gets a bell notification and a
pop-up (`nhk/public/js/nhk_desk.js`). Alert-type notifications never email.
"""

import functools
import re
from collections.abc import Callable
from typing import NamedTuple

import frappe
from frappe import _
from frappe.utils import cstr, format_date, format_datetime, get_fullname, getdate, strip_html

from nhk.api import addresses, notifications
from nhk.api.devices import tokens_for
from nhk.api.guards import OPEN_STATUSES, RESPONSE_REJECTED

#: Realtime event the desk listens for (`nhk_desk.js`).
OFFICE_EVENT = "nhk_visit_response"

#: Long text is cut here: a notification shows about two lines of each.
ADDRESS_LIMIT = 120

VISIT = "Technician Visit Entry"
SALES_ORDER = "Sales Order"
TASK = "Task"

#: The `event` of each alert, as the app routes a tap by it (`push_notification_controller.dart`).
ASSIGNED = "assigned"
ORDER_FROM_FORM = "order_from_form"
REQUEST_COMPLETED = "request_completed"
TASK_ASSIGNED = "task_assigned"
URGENT_REQUEST = "urgent_request"
ORDER_SUBMITTED = "order_submitted"
VISIT_COMPLETED = "visit_completed"
REMINDER_DUE = "reminder_due"

#: Each notification kept is its own step: one that fails leaves nothing half-written (`_deliver`).
SAVEPOINT = "nhk_notification"



# ---------------------------------------------------------------------------
# to the technician
# ---------------------------------------------------------------------------


def on_visit_update(doc, method=None):
	"""`on_update` on Technician Visit Entry: notify a newly assigned technician."""
	if frappe.flags.nhk_mute_notifications:
		# Set by the test harness: fixture visits go to real technicians, and
		# their phones must not buzz on every test run.
		return
	before = doc.get_doc_before_save()
	newly_theirs = not before or before.technician_user_id != doc.technician_user_id
	if not newly_theirs or not doc.technician_user_id:
		return
	if doc.status not in OPEN_STATUSES or doc.technician_response == RESPONSE_REJECTED:
		return

	frappe.db.after_commit.add(functools.partial(_deliver, ASSIGNED, doc.name, (doc.technician_user_id,)))


def assignment_message(visit_name):
	"""What the technician is told about one visit: title, body, and the data the
	app needs to draw it and act on it. Every value is a string, as FCM requires."""
	visit = frappe.db.get_value(
		"Technician Visit Entry", visit_name,
		["name", "type", "sales_order_id", "patient_id", "patient_name", "item_code", "area",
		 "scheduled_datetime", "slot"],
		as_dict=True,
	)
	order = frappe._dict()
	if visit.sales_order_id:
		order = frappe.db.get_value(
			"Sales Order", visit.sales_order_id,
			["customer_name", "delivery_date"],
			as_dict=True,
		) or frappe._dict()

	when = _when(visit, order)
	customer = visit.patient_name or order.customer_name or _("Customer not named")
	where = addresses.for_order(visit.sales_order_id, visit.area, visit.patient_id)
	address = _one_line(where["address"]) or _("No address on the order")
	item = _item(visit)

	title = _("New {0} job · {1}").format(_kind(visit.type), when)
	body = "\n".join([
		_("Customer: {0}").format(customer),
		_("Address: {0}").format(address),
		_("Item: {0}").format(item),
	])
	return title, body, {
		"event": "assigned",
		"visit_id": visit.name,
		"task_id": visit.name,
		"type": cstr(visit.type),
		"title": title,
		"body": body,
		"when": when,
		"customer": customer,
		"address": address,
		"map_url": where["map_url"],
		"item": item,
		"sales_order_id": cstr(visit.sales_order_id),
	}


def _kind(visit_type):
	"""A visit type as alerts name it. NHK does not say "Delivery" (the owner, 16 Dec; V3 ticket 32): a Delivery
	is a Technician visit, as the app calls it (`TechnicianVisit.deliveryLabel`, ticket 20). Every other type
	keeps its name."""
	if not visit_type:
		return _("Visit")
	return _("Technician") if visit_type == "Delivery" else _(visit_type)


def _when(visit, order):
	if visit.scheduled_datetime:
		when = format_datetime(visit.scheduled_datetime, "dd MMM, hh:mm a")
		return "%s (%s)" % (when, _(visit.slot)) if visit.slot else when
	if order.get("delivery_date"):
		# Only 4 of 2,810 visits carry their own schedule; the order's date is what
		# the office actually fills in.
		return _("due {0}").format(format_date(order.delivery_date, "dd MMM"))
	return _("not scheduled")


def _item(visit):
	if visit.item_code:
		return frappe.db.get_value("Item", visit.item_code, "item_name") or visit.item_code
	if not visit.sales_order_id:
		return _("Not given")
	names = frappe.get_all(
		"Sales Order Item", filters={"parent": visit.sales_order_id}, pluck="item_name", order_by="idx"
	)
	if not names:
		return _("Not given")
	return names[0] if len(names) == 1 else _("{0} + {1} more").format(names[0], len(names) - 1)


def _one_line(text):
	text = re.sub(r"\s+", " ", strip_html(cstr(text))).strip(" ,")
	return text if len(text) <= ADDRESS_LIMIT else text[: ADDRESS_LIMIT - 1].rstrip() + "…"


# ---------------------------------------------------------------------------
# to a Sales Person, and to the NHK Admins who are not Sales Persons (V3 tickets 15, 35)
# ---------------------------------------------------------------------------


def order_from_form(order_name, sales_person):
	"""A new Sales Order came in through `sales_person`'s form link: alert them."""
	from nhk.api.sales_person import login_of

	alert(ORDER_FROM_FORM, order_name, [login_of(sales_person)])


def task_assigned(task_name, user):
	"""Task `task_name` was just assigned to `user`, a Sales Person's login: alert them."""
	alert(TASK_ASSIGNED, task_name, [user], assigned_by=frappe.session.user)


def on_task_insert(task):
	"""A new Task (`nhk.overrides.task`): a Request of an Urgent type alerts every NHK Admin who is not a Sales
	Person (`_nhk_admins`)."""
	from nhk.api.request_queue import urgent_types
	from nhk.api.sales_person import REQUEST_TYPE_FIELD

	if task.get(REQUEST_TYPE_FIELD) and task.get(REQUEST_TYPE_FIELD) in urgent_types():
		alert(URGENT_REQUEST, task.name, _nhk_admins())


def on_task_update(task):
	"""A Task saved (`nhk.overrides.task`): a Request that has just become Completed alerts the Sales
	Person who raised it."""
	from nhk.api.sales_person import RAISED_BY, REQUEST_TYPE_FIELD, login_of

	if not task.get(REQUEST_TYPE_FIELD) or task.status != "Completed":
		return
	before = task.get_doc_before_save()
	if not before or before.status == "Completed":
		return
	alert(REQUEST_COMPLETED, task.name, [login_of(task.get(RAISED_BY))])


# ---------------------------------------------------------------------------
# to the order's Sales Person, for their notifications page (V3 ticket 30)
# ---------------------------------------------------------------------------


def on_order_submit(doc, method=None):
	"""`on_submit` on Sales Order: the office submitted the order, so its Sales Person is told."""
	from nhk.api.sales_person import login_of

	alert(ORDER_SUBMITTED, doc.name, [login_of(doc.get("sales_person"))], submitted_by=frappe.session.user)


def on_visit_completed(doc, method=None):
	"""`on_update` on Technician Visit Entry: a visit that just became done tells the order's Sales Person, once.

	Done is either of: its status moved into a completion status (the technician's app, the desk, the old
	`nhk.custom_script.change_status`), or its completion time was just set (the order's DELIVERED / Submitted
	To Office, whose status the core writes first with `db.set_value`; `nhk.api.visits`)."""
	from nhk.api.sales_person import login_of
	from nhk.api.visits import COMPLETION_STATUS

	if not doc.sales_order_id:
		return
	before = doc.get_doc_before_save()
	done = set(COMPLETION_STATUS.values())
	became_done = doc.status in done and not (before and before.status in done)
	stamped = doc.completed_at and not (before and before.completed_at)
	if not (became_done or stamped) or notifications.sent_since(VISIT_COMPLETED, VISIT, doc.name):
		return
	sales_person = frappe.db.get_value(SALES_ORDER, doc.sales_order_id, "sales_person")
	alert(VISIT_COMPLETED, doc.name, [login_of(sales_person)])


def reminders_due():
	"""Hourly from 9 in the morning to 9 at night (`scheduler_events`): each open Reminder due today tells the
	Sales Person who set it, once. Reminders have a due date and no time, so the first run of the day tells
	about all of them; later runs pick up a Reminder set for today after that, or a run that was missed."""
	from nhk.api.sales_person import PRIVATE

	today = getdate()
	for task in frappe.get_all(
		TASK,
		filters={PRIVATE: 1, "exp_end_date": today, "status": ("not in", ("Completed", "Cancelled", "Template"))},
		fields=["name", "owner"],
	):
		if not notifications.sent_since(REMINDER_DUE, TASK, task.name, today):
			alert(REMINDER_DUE, task.name, [task.owner])


def _nhk_admins():
	"""Every enabled login holding NHK Admin that is not a Sales Person. The urgent Request alert opens the
	Office tab's queue, and a Sales Person (PCC) holding NHK Admin has no Office tab (`nhk.api.ops.is_office`,
	V3 ticket 35), so is not told. Each gets it on the notifications page; those with no device get no push.
	Not `is_office` itself: that refuses Administrator, which keeps whatever it was told before."""
	from nhk.api.sales_person import sales_person_of

	admins = frappe.db.sql(
		"""select distinct hr.parent from `tabHas Role` hr join `tabUser` u on u.name = hr.parent
		where hr.parenttype = 'User' and hr.role = 'NHK Admin' and u.enabled = 1
		order by hr.parent""",
		pluck=True,
	)
	return [user for user in admins if not sales_person_of(user)]


def alert(event, name, users, **context):
	"""Send `event` (a key of `_EVENTS`) about record `name` to `users` once the transaction commits: kept on
	their notifications page and pushed to their devices. Muted in tests; the caller is left out, so nobody is
	alerted about what they did themselves."""
	if frappe.flags.nhk_mute_notifications:
		return
	me = frappe.session.user
	users = tuple(u for u in dict.fromkeys(users) if u and u != me)
	if users:
		frappe.db.after_commit.add(functools.partial(_deliver, event, name, users, **context))


def order_from_form_message(order_name):
	"""What a Sales Person is told about a new order from their form: who, what, and the mobile to call."""
	order = frappe.db.get_value(
		SALES_ORDER, order_name,
		["name", "customer_name", "order_type", "custom_of_patient_name", "custom_of_kind", "custom_of_mobile",
		 "custom_of_products"],
		as_dict=True,
	)
	patient = order.custom_of_patient_name or order.customer_name or _("Patient not named")
	# Each Requested line already says its kind ("Rent: Oxygen Concentrator, 7 days").
	products = "; ".join(line.strip() for line in cstr(order.custom_of_products).splitlines() if line.strip())
	wants = products or _(order.custom_of_kind or order.order_type)
	title = _("New order from your form · {0}").format(patient)
	body = "\n".join([
		_("Patient: {0}").format(patient),
		_("Mobile: {0}").format(order.custom_of_mobile or _("not given")),
		_("Wants: {0}").format(_one_line(wants)),
	])
	return title, body, {
		"event": ORDER_FROM_FORM,
		"sales_order_id": order.name,
		"customer": patient,
		"order_type": cstr(order.order_type),
		"title": title,
		"body": body,
	}


def _task(task_name):
	from nhk.api.sales_person import RAISED_BY, REQUEST_TYPE_FIELD, SALES_ORDER_FIELD

	task = frappe.db.get_value(
		TASK, task_name,
		["name", "subject", "exp_end_date", "completed_by", "owner", REQUEST_TYPE_FIELD, SALES_ORDER_FIELD,
		 RAISED_BY],
		as_dict=True,
	)
	task.request_type = cstr(task[REQUEST_TYPE_FIELD])
	task.sales_order = cstr(task[SALES_ORDER_FIELD])
	task.raised_by = cstr(task[RAISED_BY])
	return task


def _order_line(sales_order):
	"""'Sales Order: SAL-ORD-… (patient)' for a Task about an order, else nothing."""
	if not sales_order:
		return []
	patient = frappe.db.get_value(SALES_ORDER, sales_order, "customer_name")
	return [_("Sales Order: {0}").format("%s (%s)" % (sales_order, patient) if patient else sales_order)]


def _task_data(event, task, title, body, **extra):
	return {
		"event": event,
		"task_name": task.name,
		"request_type": task.request_type,
		"subject": cstr(task.subject),
		"sales_order_id": task.sales_order,
		**{k: cstr(v) for k, v in extra.items()},
		"title": title,
		"body": body,
	}


def request_completed_message(task_name):
	"""What a Sales Person is told when Operations completes their Request."""
	task = _task(task_name)
	title = _("Request completed · {0}").format(_(task.request_type))
	by = get_fullname(task.completed_by) if task.completed_by else None
	body = "\n".join([cstr(task.subject), *([_("Completed by {0}").format(by)] if by else []),
		*_order_line(task.sales_order)])
	return title, body, _task_data(REQUEST_COMPLETED, task, title, body, completed_by=by or "")


def task_assigned_message(task_name, assigned_by=None):
	"""What a Sales Person is told when a Task is assigned to them."""
	task = _task(task_name)
	by = get_fullname(assigned_by) if assigned_by else None
	title = _("New task from {0}").format(by) if by else _("New task for you")
	due = [_("Due: {0}").format(format_date(task.exp_end_date, "dd MMM"))] if task.exp_end_date else []
	body = "\n".join([cstr(task.subject), *due, *_order_line(task.sales_order)])
	return title, body, _task_data(TASK_ASSIGNED, task, title, body, assigned_by=by or "")


def urgent_request_message(task_name):
	"""What the NHK Admins (`_nhk_admins`) are told when an urgent Request is raised."""
	task = _task(task_name)
	who = task.raised_by or get_fullname(task.owner)
	title = _("{0} from {1}").format(_(task.request_type), who)
	body = "\n".join([cstr(task.subject), *_order_line(task.sales_order)])
	return title, body, _task_data(URGENT_REQUEST, task, title, body, raised_by=who)


def _data(event, title, body, **ids):
	"""An alert's push data: its event, the ids the app routes a tap by, and what it draws; strings only."""
	return {"event": event, **{k: cstr(v) for k, v in ids.items()}, "title": title, "body": body}


def order_submitted_message(order_name, submitted_by):
	"""What a Sales Person is told when the office submits their order."""
	order = frappe.db.get_value(SALES_ORDER, order_name, ["name", "customer_name", "order_type"], as_dict=True)
	patient = order.customer_name or _("Patient not named")
	title = _("Order submitted · {0}").format(patient)
	body = "\n".join([
		_("Sales Order: {0}").format(order.name),
		_("Submitted by {0}").format(get_fullname(submitted_by)),
	])
	return title, body, _data(ORDER_SUBMITTED, title, body, sales_order_id=order.name, customer=patient,
		order_type=order.order_type)


def visit_completed_message(visit_name):
	"""What a Sales Person is told when the technician's visit on their order is done. The same words for every
	type: the visit's status ("Delivered", "Picked up", …) is not shown (V3 ticket 32)."""
	visit = frappe.db.get_value(
		VISIT, visit_name,
		["name", "type", "sales_order_id", "patient_name", "technician_name", "item_code"],
		as_dict=True,
	)
	patient = visit.patient_name or frappe.db.get_value(SALES_ORDER, visit.sales_order_id, "customer_name") \
		or _("Patient not named")
	title = _("Technician visit done · {0}").format(patient)
	body = "\n".join([
		_("Sales Order: {0}").format(visit.sales_order_id),
		_("Technician: {0}").format(visit.technician_name or _("not named")),
		_("Item: {0}").format(_item(visit)),
	])
	return title, body, _data(VISIT_COMPLETED, title, body, visit_id=visit.name, type=visit.type,
		sales_order_id=visit.sales_order_id, customer=patient)


def reminder_due_message(task_name):
	"""What a Sales Person is told on the day one of their Reminders falls due."""
	task = _task(task_name)
	title = _("Reminder due today")
	body = "\n".join([cstr(task.subject), *_order_line(task.sales_order)])
	return title, body, _task_data(REMINDER_DUE, task, title, body)


class _Event(NamedTuple):
	"""What the sender knows about one event.

	Adding an event is one row in `_EVENTS` (with its constant and message) and one `alert(EVENT, name,
	users)` where it happens; the push and the notifications page follow from the row.
	"""

	#: The doctype of the record it is about (the FCM log's and the notification's reference).
	doctype: str
	#: Makes (title, body, data) from the record's name and the context `alert` was given. `data` has
	#: `event`, `title` and `body` (the app draws the push from them), the ids the app routes a tap by,
	#: and string values only (FCM).
	message: Callable
	#: Error Log titles when making or queueing it fails, when keeping it for the page fails, and when
	#: Firebase refuses it.
	failed: str = "Push notification failed"
	push_failed: str = "Push failed"
	save_failed: str = "Notification not kept"


_EVENTS = {
	# The visit alert keeps its V2 log titles.
	ASSIGNED: _Event(VISIT, assignment_message, "Assignment notification failed", "Assignment push failed"),
	ORDER_FROM_FORM: _Event(SALES_ORDER, order_from_form_message),
	REQUEST_COMPLETED: _Event(TASK, request_completed_message),
	TASK_ASSIGNED: _Event(TASK, task_assigned_message),
	URGENT_REQUEST: _Event(TASK, urgent_request_message),
	# V3 ticket 30 (the owner, 17 Dec): for the Sales Person's notifications page.
	ORDER_SUBMITTED: _Event(SALES_ORDER, order_submitted_message),
	VISIT_COMPLETED: _Event(VISIT, visit_completed_message),
	REMINDER_DUE: _Event(TASK, reminder_due_message),
}


# ---------------------------------------------------------------------------
# the sender
# ---------------------------------------------------------------------------


def _deliver(event, name, users, **context):
	"""Keep `event` about `name` for each of `users` (the app's notifications page, V3 ticket 30), then send
	it to every device they have. Runs after commit, so a raise here would show an error for something that
	did happen: nothing gets out, failures are logged."""
	kind = _EVENTS[event]
	try:
		title, body, data = kind.message(name, **context)
	except Exception:
		frappe.log_error(title=kind.failed, message=frappe.get_traceback())
		return

	for user in users:
		frappe.db.savepoint(SAVEPOINT)
		try:
			notifications.save(user, event, kind.doctype, name, title, body, data)
		except Exception:
			frappe.db.rollback(save_point=SAVEPOINT)
			frappe.log_error(title=kind.save_failed, message=frappe.get_traceback())
	# This runs after the commit, and nothing else would commit what was kept.
	frappe.db.commit()

	try:
		devices = [(user, token) for user in users for token in tokens_for(user)]
	except Exception:
		frappe.log_error(title=kind.failed, message=frappe.get_traceback())
		return
	for user, token in devices:
		try:
			_send_one(token=token, title=title, body=body, data=data, user=user, doctype=kind.doctype, name=name)
		except Exception:
			frappe.log_error(title=kind.failed, message=frappe.get_traceback())


def _send_one(**kwargs):
	"""Queue one push. The one seam this module has to Firebase; tests replace it."""
	frappe.enqueue("nhk.api.notify.push", queue="short", enqueue_after_commit=True, **kwargs)


def push(token, title, body, data, user, doctype=VISIT, name=None, visit_name=None):
	"""Background job: log the push the way `fcm_360ithub` does, then send it data-only.

	`visit_name` is the V2 job's argument, for a visit push queued before V3 ticket 15 was deployed.
	"""
	from fcm_360ithub.fcm_functions import create_fcm_log, initialize_firebase
	from firebase_admin import messaging

	create_fcm_log(
		title=title, body=body, doctype=doctype, task_id=name or visit_name,
		user_doctype="User", user=user, notification_type="Alert", details=data,
	)
	initialize_firebase()
	try:
		messaging.send(messaging.Message(
			token=token,
			data={k: cstr(v) for k, v in data.items()},
			# High priority so Android wakes the app to draw it; a day's life,
			# after which a job offer is stale.
			android=messaging.AndroidConfig(priority="high", ttl=86400),
		))
	except Exception:
		kind = _EVENTS.get(data.get("event"), _EVENTS[ASSIGNED])
		frappe.log_error(title=kind.push_failed, message=frappe.get_traceback())


# ---------------------------------------------------------------------------
# to the office
# ---------------------------------------------------------------------------


def tell_office(visit, response, reason=None):
	"""Tell whoever assigned `visit` that the technician accepted or rejected it.

	After commit, like the push: the answer is recorded first, and a failure
	here never takes it back.
	"""
	if frappe.flags.nhk_mute_notifications:
		return
	frappe.db.after_commit.add(functools.partial(
		_tell_office, visit.name, response, reason, frappe.session.user
	))


def tell_office_about(visit, subject):
	"""Tell whoever assigned `visit` something else the technician did -- a
	payment collected, or left pending. After commit, as `tell_office`."""
	if frappe.flags.nhk_mute_notifications:
		return
	frappe.db.after_commit.add(functools.partial(
		_tell_office_about, visit.name, subject, frappe.session.user
	))


def tell_office_replacement_cancelled(visit, subject):
	"""Tell the office that a Replacement visit was cancelled because its order was
	renewed, closed or cancelled (`nhk.api.order_closing`): whoever assigned it, and
	the NHK Admins, since the patient may still need the replacement booked again.
	Whoever finished the order is told on screen instead. After commit, as
	`tell_office`."""
	if frappe.flags.nhk_mute_notifications:
		return
	frappe.db.after_commit.add(functools.partial(
		_tell_office_replacement_cancelled, visit.name, subject, frappe.session.user
	))


def _tell_office_replacement_cancelled(visit_name, subject, by):
	try:
		visit = frappe.db.get_value(
			VISIT, visit_name, ["name", "sales_order_id", "assigned_by", "owner"], as_dict=True)
		for to in dict.fromkeys([visit.assigned_by or visit.owner, *_nhk_admins()]):
			if to and to not in (by, "Guest"):
				_office_alert(to, subject, visit, "Cancelled", None)
	except Exception:
		frappe.log_error(title="Office alert failed", message=frappe.get_traceback())


def _tell_office_about(visit_name, subject, technician_user):
	try:
		visit = frappe.db.get_value(
			"Technician Visit Entry", visit_name,
			["name", "sales_order_id", "assigned_by", "owner"], as_dict=True,
		)
		to = visit.assigned_by or visit.owner
		if to and to not in (technician_user, "Guest"):
			_office_alert(to, subject, visit, "Payment", None)
	except Exception:
		frappe.log_error(title="Office alert failed", message=frappe.get_traceback())


def _tell_office(visit_name, response, reason, technician_user):
	try:
		visit = frappe.db.get_value(
			"Technician Visit Entry", visit_name,
			["name", "type", "technician_name", "technician_id", "sales_order_id",
			 "patient_name", "assigned_by", "owner"],
			as_dict=True,
		)
		to = visit.assigned_by or visit.owner
		if not to or to == technician_user or to == "Guest":
			return

		who = visit.technician_name or visit.technician_id
		customer = visit.patient_name
		if not customer and visit.sales_order_id:
			customer = frappe.db.get_value("Sales Order", visit.sales_order_id, "customer_name")
		customer = customer or visit.name
		if response == RESPONSE_REJECTED:
			subject = _("{0} rejected {1} ({2}): {3}").format(
				who, customer, _kind(visit.type), reason or _("no reason"))
		else:
			subject = _("{0} accepted {1} ({2})").format(who, customer, _kind(visit.type))

		_office_alert(to, subject, visit, response, reason)
	except Exception:
		frappe.log_error(title="Office alert failed", message=frappe.get_traceback())


def _office_alert(to, subject, visit, response, reason):
	"""The bell notification and the pop-up. Tests replace this."""
	frappe.get_doc({
		"doctype": "Notification Log",
		"for_user": to,
		"from_user": frappe.session.user,
		"type": "Alert",
		"document_type": "Technician Visit Entry",
		"document_name": visit.name,
		"subject": subject,
	}).insert(ignore_permissions=True)
	frappe.publish_realtime(OFFICE_EVENT, {
		"visit": visit.name,
		"sales_order": visit.sales_order_id,
		"response": response,
		"reason": reason,
		"message": subject,
	}, user=to)
	frappe.db.commit()
