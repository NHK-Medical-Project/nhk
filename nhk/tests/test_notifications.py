"""In-app notifications: every alert is kept for the app's bell and page (V3 ticket 30).

Every alert the push sender sends (`nhk.api.notify`, ticket 15) is also saved
as a Notification Log for each recipient, with its `event` and the same data
the push carries, whether the recipient has a phone or not and whether the
push works or not. `nhk.api.notifications` lists, counts and marks the
caller's own.

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_notifications.py

Nothing here reaches Firebase: `_Captured` (test_notify) replaces the sender.
"""

import sys
import uuid

import frappe

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from test_notify import _Captured, _register
from test_operations_queue import _operations, _sales_person_only
from test_order_form import _as, _submit
from test_push_alerts import VISIT_KEYS, _events, _other_sales_user, _users
from test_requests import _raise
from test_staff_api import PILOT_USER

from nhk.api.sales_person import TASK

LOG = "Notification Log"
EVENT_FIELD = "custom_nhk_event"
DATA_FIELD = "custom_nhk_data"


def _saved(cleanup, doctype, name):
	"""The in-app notifications about one record, by recipient; each is deleted after the test."""
	rows = frappe.get_all(
		LOG,
		filters={"document_type": doctype, "document_name": name, EVENT_FIELD: ("is", "set")},
		fields=["name", "for_user", "subject", "read", "type", EVENT_FIELD, DATA_FIELD],
	)
	for row in rows:
		cleanup.add(LOG, row.name)
	by_user = {}
	for row in rows:
		assert row.for_user not in by_user, "%s got two notifications about %s" % (row.for_user, name)
		row.data = frappe.parse_json(row[DATA_FIELD])
		by_user[row.for_user] = row
	return by_user


def _notification(cleanup, user, event="task_assigned", **data):
	"""One saved notification for `user`, as the sender saves it."""
	from nhk.api import notifications

	title = "Test %s" % uuid.uuid4().hex[:6]
	data = {"event": event, "task_name": "TASK-TEST", "title": title, "body": "Line 1\nLine 2", **data}
	name = notifications.save(user, event, TASK, "TASK-TEST", title, data["body"], data)
	frappe.db.commit()
	return cleanup.add(LOG, name)


def _plain_log(cleanup, user, subject="A desk notification"):
	"""A Notification Log that is not an alert of ours: a desk mention, or the office's accept/reject alert."""
	doc = frappe.get_doc({"doctype": LOG, "for_user": user, "type": "Alert", "subject": subject})
	doc.insert(ignore_permissions=True)
	frappe.db.commit()
	return cleanup.add(LOG, doc.name)


def _refused(fn, *args):
	try:
		fn(*args)
	except frappe.PermissionError as exc:
		return str(exc)
	raise AssertionError("%s%s was not refused" % (fn.__name__, args))


# --------------------------------------------------------------------------
# every alert is saved, for exactly the push's recipients
# --------------------------------------------------------------------------

def test_an_alert_is_saved_for_its_recipient_with_the_push_data(cleanup):
	user = _sales_person_only()
	_register(cleanup, user)

	with _Captured() as captured:
		order = _submit(cleanup, user, patient_name="Bell Patient")
		assert not _saved(cleanup, "Sales Order", order), "saved before the order was committed"
		frappe.db.commit()

	pushed = _events(captured, "order_from_form")[0]
	saved = _saved(cleanup, "Sales Order", order)
	assert set(saved) == {user}, set(saved)
	row = saved[user]
	assert row[EVENT_FIELD] == "order_from_form", row
	assert row.data == pushed["data"], (row.data, pushed["data"])
	assert row.subject == pushed["title"] and row.read == 0 and row.type == "Alert", row


def test_saved_even_when_the_recipient_has_no_phone(cleanup):
	"""An urgent Request alerts every enabled NHK Admin in the bell; only those with a device get a push."""
	from nhk.api import notify

	user = _sales_person_only()
	admin = _operations(cleanup)  # a new NHK Admin: no device
	frappe.db.commit()
	everyone = set(notify._nhk_admins()) - {user}
	assert admin in everyone

	with _Captured() as captured:
		request = _raise(cleanup, user, "Urgent call", "Bell urgent")["name"]
		frappe.db.commit()

	saved = _saved(cleanup, TASK, request)
	assert set(saved) == everyone, (sorted(set(saved) - everyone), sorted(everyone - set(saved)))
	pushed = _users(_events(captured, "urgent_request"))
	assert admin not in pushed and pushed <= set(saved), pushed
	assert saved[admin][EVENT_FIELD] == "urgent_request" and saved[admin].data["task_name"] == request
	assert "Bell urgent" in saved[admin].data["body"]


def test_t35_an_urgent_request_skips_an_nhk_admin_who_is_a_sales_person(cleanup):
	"""The urgent Request alert opens the Office tab's request queue, which a Sales Person (PCC) holding NHK
	Admin no longer sees (V3 ticket 35): they are not told; an NHK Admin who is no Sales Person still is."""
	from test_ops import _pcc

	from nhk.api import notify

	user = _sales_person_only()
	admin = _operations(cleanup)
	pcc_admin = _pcc(cleanup, "NHK Admin")
	frappe.db.commit()
	assert pcc_admin not in notify._nhk_admins() and admin in notify._nhk_admins()

	with _Captured():
		request = _raise(cleanup, user, "Urgent call", "PCC admin urgent")["name"]
		frappe.db.commit()

	saved = _saved(cleanup, TASK, request)
	assert admin in saved and pcc_admin not in saved, sorted(saved)


def test_saved_even_when_the_push_fails(cleanup):
	from nhk.api import notify

	user = _sales_person_only()
	_register(cleanup, user)

	down = "Firebase is down %s" % uuid.uuid4().hex[:6]

	def fail(**kwargs):
		raise RuntimeError(down)

	try:
		with _Captured():
			notify._send_one = fail
			order = _submit(cleanup, user)
			frappe.db.commit()
		assert set(_saved(cleanup, "Sales Order", order)) == {user}
	finally:
		# The failure is logged, as it should be; the log goes with the test.
		for name in frappe.get_all("Error Log", filters={"error": ("like", "%%%s%%" % down)}, pluck="name"):
			cleanup.add("Error Log", name)


def test_the_visit_alert_is_saved_for_the_technician(cleanup):
	from test_staff_api import _visit

	with _Captured():
		visit = _visit(cleanup, response="Pending")
		frappe.db.commit()

	saved = _saved(cleanup, "Technician Visit Entry", visit)
	assert set(saved) == {PILOT_USER}, set(saved)
	assert set(saved[PILOT_USER].data) == VISIT_KEYS and saved[PILOT_USER].data["visit_id"] == visit


def test_nobody_is_told_twice_and_not_about_what_they_did(cleanup):
	"""The recipients are the push's: an office Sales Person who completes their own Request gets nothing."""
	from nhk.api import request_queue

	user = _sales_person_only()
	ops = _operations(cleanup)  # before the Request: it will be its completed_by, so is deleted after it
	request = _raise(cleanup, user, "Doctor visit")["name"]
	frappe.db.commit()

	with _Captured():
		_as(ops, request_queue.complete, request)
		frappe.db.commit()
		_as(ops, request_queue.complete, request)
		frappe.db.commit()

	saved = _saved(cleanup, TASK, request)
	assert set(saved) == {user}, set(saved)
	assert saved[user][EVENT_FIELD] == "request_completed"


def test_muted_or_rolled_back_nothing_is_saved(cleanup):
	user = _sales_person_only()
	order = _submit(cleanup, user)  # muted by the harness
	frappe.db.commit()
	assert not _saved(cleanup, "Sales Order", order)

	with _Captured():
		rolled_back = _submit(cleanup, user)
		frappe.db.rollback()
		frappe.db.commit()
	assert not _saved(cleanup, "Sales Order", rolled_back)


# --------------------------------------------------------------------------
# the Sales Person's own events (the owner, 17 Dec)
# --------------------------------------------------------------------------

def test_the_office_submitting_an_order_tells_its_sales_person_only(cleanup):
	"""Called as Frappe calls the hook: a real submit of a test order would reserve stock on a site with real
	data. That it is the hook is checked too."""
	from nhk.api import notify

	assert "nhk.api.notify.on_order_submit" in frappe.get_hooks("doc_events")["Sales Order"]["on_submit"]
	user = _sales_person_only()
	order = _submit(cleanup, user, patient_name="Submitted Patient")
	frappe.db.commit()
	ops = _operations(cleanup)

	with _Captured() as captured:
		_as(ops, notify.on_order_submit, frappe.get_doc("Sales Order", order))
		assert not _saved(cleanup, "Sales Order", order), "kept before the submit was committed"
		frappe.db.commit()

	saved = _saved(cleanup, "Sales Order", order)
	assert set(saved) == {user}, set(saved)
	data = saved[user].data
	assert data["event"] == "order_submitted" and data["sales_order_id"] == order, data
	assert "Submitted Patient" in data["title"], data
	assert _users(captured.sent) <= {user}, "someone else was pushed"


def test_a_completed_visit_tells_the_orders_sales_person_once(cleanup):
	from test_staff_api import _visit

	from nhk.api import visits

	user = _sales_person_only()
	order = _submit(cleanup, user)
	visit = _visit(cleanup, sales_order=order)
	frappe.db.commit()

	with _Captured():
		doc = frappe.get_doc("Technician Visit Entry", visit)
		visits.close_visit(doc, 5)
		assert not _saved(cleanup, "Technician Visit Entry", visit), "kept before the visit was committed"
		frappe.db.commit()
		# Saved again later, it is not completed again.
		doc = frappe.get_doc("Technician Visit Entry", visit)
		doc.notes = "Later note"
		doc.save(ignore_permissions=True)
		frappe.db.commit()

	saved = _saved(cleanup, "Technician Visit Entry", visit)
	assert set(saved) == {user}, set(saved)
	data = saved[user].data
	assert data["event"] == "visit_completed" and data["sales_order_id"] == order and data["visit_id"] == visit, data


def test_a_visit_marked_done_in_the_desk_tells_the_sales_person_once(cleanup):
	"""The old desk status change sets no completion time; the order's DELIVERED may stamp one later."""
	from test_staff_api import _visit

	user = _sales_person_only()
	visit = _visit(cleanup, sales_order=_submit(cleanup, user))
	frappe.db.commit()

	with _Captured():
		doc = frappe.get_doc("Technician Visit Entry", visit)
		doc.status = "Delivered"
		doc.save(ignore_permissions=True)
		frappe.db.commit()
		doc = frappe.get_doc("Technician Visit Entry", visit)
		doc.completed_at = frappe.utils.now_datetime()
		doc.save(ignore_permissions=True)
		frappe.db.commit()

	saved = _saved(cleanup, "Technician Visit Entry", visit)
	assert set(saved) == {user} and saved[user].data["event"] == "visit_completed", saved
	assert saved[user].subject.startswith("Technician visit done · "), saved[user].subject


# --------------------------------------------------------------------------
# no "Delivery" in what anyone is told (the owner, 16 Dec; V3 ticket 32)
# --------------------------------------------------------------------------

def _no_delivery(*texts):
	for text in texts:
		assert "deliver" not in text.lower(), text


def test_a_done_visit_of_any_type_says_technician_visit_done(cleanup):
	"""The title was the visit's status, so a Delivery read "Delivered · <patient>". Every type now reads the
	same, and the body still names the order, the Technician and the Item."""
	from test_staff_api import _visit

	from nhk.api import notify
	from nhk.api.visits import COMPLETION_STATUS

	user = _sales_person_only()
	order = _submit(cleanup, user)
	visit = _visit(cleanup, sales_order=order)
	frappe.db.commit()

	for type_, status in COMPLETION_STATUS.items():
		frappe.db.set_value("Technician Visit Entry", visit, {"type": type_, "status": status,
			"patient_name": "Meera Iyer", "technician_name": "Ravi Kumar"}, update_modified=False)
		title, body, data = notify.visit_completed_message(visit)
		assert title == "Technician visit done · Meera Iyer", (type_, title)
		lines = body.split("\n")
		assert lines[0] == "Sales Order: %s" % order and lines[1] == "Technician: Ravi Kumar", (type_, body)
		assert lines[2].startswith("Item: ") and len(lines) == 3, (type_, body)
		_no_delivery(title, body)
		assert (data["title"], data["body"], data["type"]) == (title, body, type_), data


def test_a_new_delivery_job_is_a_technician_job(cleanup):
	"""The technician's own alert named the visit type: "New Delivery job · …". The data keeps the type."""
	from test_staff_api import _visit

	from nhk.api import notify

	visit = _visit(cleanup, response="Pending", type_="Delivery")
	title, body, data = notify.assignment_message(visit)
	assert title.startswith("New Technician job · "), title
	_no_delivery(title, body)
	assert data["type"] == "Delivery" and data["title"] == title, data

	frappe.db.set_value("Technician Visit Entry", visit, "type", "Pickup", update_modified=False)
	assert notify.assignment_message(visit)[0].startswith("New Pickup job · ")


def test_the_office_hears_a_technician_visit_accepted_or_rejected(cleanup):
	"""The desk's accept / reject alert named the type too: "Ravi accepted Asha (Delivery)"."""
	from test_staff_api import _visit

	from nhk.api import notify
	from nhk.api.guards import RESPONSE_ACCEPTED, RESPONSE_REJECTED

	visit = _visit(cleanup, response="Pending", type_="Delivery")
	frappe.db.commit()
	with _Captured() as captured:
		notify._tell_office(visit, RESPONSE_ACCEPTED, None, PILOT_USER)
		notify._tell_office(visit, RESPONSE_REJECTED, "Too far", PILOT_USER)

	subjects = [a["subject"] for a in captured.office]
	assert len(subjects) == 2, subjects
	assert all("(Technician)" in s for s in subjects), subjects
	_no_delivery(*subjects)


def test_an_open_visit_saved_tells_nobody(cleanup):
	from test_staff_api import _visit

	user = _sales_person_only()
	visit = _visit(cleanup, sales_order=_submit(cleanup, user))
	frappe.db.commit()

	with _Captured():
		doc = frappe.get_doc("Technician Visit Entry", visit)
		doc.notes = "Still open"
		doc.save(ignore_permissions=True)
		frappe.db.commit()

	assert not _saved(cleanup, "Technician Visit Entry", visit)


def test_a_reminder_due_today_tells_its_sales_person_once_a_day(cleanup):
	from test_reminders import _remind, _set

	from nhk.api import notify

	assert "nhk.api.notify.reminders_due" in sum(frappe.get_hooks("scheduler_events")["cron"].values(), [])
	user = _sales_person_only()
	due = _remind(cleanup, user, "Bell reminder", frappe.utils.today())["name"]
	later = _remind(cleanup, user, due_date=frappe.utils.add_days(frappe.utils.today(), 1))["name"]
	done = _remind(cleanup, user, due_date=frappe.utils.today())["name"]
	_set(user, done, "complete")
	frappe.db.commit()
	start = frappe.utils.now_datetime()

	try:
		with _Captured():
			notify.reminders_due()
			frappe.db.commit()
			# Set for today after the first run: the next run of the day tells about it.
			set_later = _remind(cleanup, user, due_date=frappe.utils.today())["name"]
			frappe.db.commit()
			notify.reminders_due()  # a second run the same day
			frappe.db.commit()

		saved = _saved(cleanup, TASK, due)
		assert set(saved) == {user}, set(saved)
		assert saved[user].data["event"] == "reminder_due" and saved[user].data["task_name"] == due
		assert "Bell reminder" in saved[user].data["body"]
		assert set(_saved(cleanup, TASK, set_later)) == {user}
		assert not _saved(cleanup, TASK, later) and not _saved(cleanup, TASK, done)
	finally:
		# The site's own Reminders due today were told about too: those go as well.
		for name in frappe.get_all(LOG, filters={EVENT_FIELD: "reminder_due", "creation": (">=", start)},
				pluck="name"):
			if (LOG, name) not in cleanup._records:
				cleanup.add(LOG, name)


def test_every_event_has_a_message_and_a_doctype(cleanup):
	"""Adding an event is one row in the table: what it is about, and what it says."""
	from nhk.api import notify

	for event, kind in notify._EVENTS.items():
		assert frappe.db.exists("DocType", kind.doctype), (event, kind.doctype)
		assert callable(kind.message), event


# --------------------------------------------------------------------------
# the API: the caller's own, newest first
# --------------------------------------------------------------------------

def test_the_list_is_the_callers_own_newest_first_with_the_route_data(cleanup):
	from nhk.api import notifications

	user = _sales_person_only()
	other = _other_sales_user(user)
	older = _notification(cleanup, user, "request_completed", request_type="Doctor visit")
	newer = _notification(cleanup, user, "order_from_form", sales_order_id="SAL-ORD-TEST")
	theirs = _notification(cleanup, other)
	plain = _plain_log(cleanup, user)

	page = _as(user, notifications.notifications)
	ids = [r["id"] for r in page["rows"]]
	assert ids[:2] == [newer, older], ids[:3]
	assert theirs not in ids and plain not in ids, "another's or a non-alert row was listed"

	row = page["rows"][0]
	assert set(row) == {"id", "event", "title", "body", "created", "read", "data"}, sorted(row)
	saved = frappe.parse_json(frappe.db.get_value(LOG, newer, DATA_FIELD))
	assert row["event"] == "order_from_form" and row["data"] == saved, row
	assert row["title"] == saved["title"] and row["body"] == "Line 1\nLine 2", row
	assert row["read"] is False and len(row["created"]) == 19, row
	assert page["unread_count"] == _as(user, notifications.unread_count)["unread_count"]


def test_the_list_pages(cleanup):
	from nhk.api import notifications

	user = _sales_person_only()
	mine = [_notification(cleanup, user) for _ in range(3)]
	total = len(_as(user, notifications.notifications, 0, 100)["rows"])

	first = _as(user, notifications.notifications, 0, 2)
	assert [r["id"] for r in first["rows"]] == mine[::-1][:2], first
	assert first["next_start"] == 2, first
	second = _as(user, notifications.notifications, first["next_start"], 2)
	assert second["rows"][0]["id"] == mine[0], second
	last = _as(user, notifications.notifications, total - 1, 2)
	assert len(last["rows"]) == 1 and last["next_start"] is None, last


def test_unread_count_and_marking_one_read(cleanup):
	from nhk.api import notifications

	user = _sales_person_only()
	before = _as(user, notifications.unread_count)["unread_count"]
	one = _notification(cleanup, user)
	_notification(cleanup, user)
	_plain_log(cleanup, user)  # not counted
	assert _as(user, notifications.unread_count)["unread_count"] == before + 2

	result = _as(user, notifications.mark_read, one)
	assert result == {"unread_count": before + 1}, result
	assert frappe.db.get_value(LOG, one, "read") == 1
	row = next(r for r in _as(user, notifications.notifications)["rows"] if r["id"] == one)
	assert row["read"] is True
	# Again changes nothing.
	assert _as(user, notifications.mark_read, one) == {"unread_count": before + 1}


def test_mark_all_read_marks_only_the_callers_alerts(cleanup):
	from nhk.api import notifications

	user = _sales_person_only()
	other = _other_sales_user(user)
	_notification(cleanup, user)
	_notification(cleanup, user)
	theirs = _notification(cleanup, other)
	plain = _plain_log(cleanup, user)

	result = _as(user, notifications.mark_all_read)
	assert result["unread_count"] == 0 and result["marked"] >= 2, result
	assert _as(user, notifications.unread_count)["unread_count"] == 0
	assert frappe.db.get_value(LOG, theirs, "read") == 0, "another user's notification was marked"
	assert frappe.db.get_value(LOG, plain, "read") == 0, "a desk notification was marked"


def test_another_users_unknown_or_plain_notification_is_refused(cleanup):
	from nhk.api import notifications

	user = _sales_person_only()
	theirs = _notification(cleanup, _other_sales_user(user))
	plain = _plain_log(cleanup, user)

	for name in (theirs, plain, "no-such-notification"):
		message = _refused(lambda n: _as(user, notifications.mark_read, n), name)
		assert message == "That notification is not one of yours.", message
	assert frappe.db.get_value(LOG, theirs, "read") == 0
	assert frappe.db.get_value(LOG, plain, "read") == 0


def test_the_api_is_whitelisted_for_signed_in_users_only(cleanup):
	from nhk.api import notifications

	for fn in (notifications.notifications, notifications.unread_count, notifications.mark_read,
			notifications.mark_all_read):
		assert fn in frappe.whitelisted, fn.__name__
		assert fn not in frappe.guest_methods, fn.__name__
	for fn in (notifications.mark_read, notifications.mark_all_read):
		assert frappe.allowed_http_methods_for_whitelisted_func[fn] == ["POST"], fn.__name__


if __name__ == "__main__":
	import harness
	raise SystemExit(harness.run(sys.modules[__name__]))
