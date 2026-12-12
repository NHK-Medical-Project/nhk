"""The Request queue in the Office tab (V3 ticket 13): an NHK Admin sees the open
Requests on the phone, urgent calls marked, and takes and completes them under
the desk's own rules (`nhk.api.request_queue`, ticket 10).

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_office_requests.py

Needs `bench migrate` (ticket 09's Request types and Task fields, ticket 10's
Task permissions for Operations). Every Task, Sales Order and User made here is
deleted afterwards, with the assignments on them.
"""

import sys

import frappe
from frappe.utils import add_days, get_fullname, today

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from test_operations_queue import _open_assignees, _operations, _queue, _refused, _sales_person_only
from test_order_form import _as, _sales_users, _submit
from test_requests import _raise

from nhk.api.sales_person import TASK


def _office_queue(user):
	from nhk.api import ops

	return {r["name"]: r for r in _as(user, ops.requests)}


def _office_take(user, name):
	from nhk.api import ops

	return _as(user, ops.take_request, name)


def _office_complete(user, name):
	from nhk.api import ops

	return _as(user, ops.complete_request, name)


# --------------------------------------------------------------------------
# the queue
# --------------------------------------------------------------------------

def test_an_admin_sees_the_open_queue_with_urgent_calls_marked(cleanup):
	mine, theirs = _sales_users(2)
	admin = _operations(cleanup)
	urgent = _raise(cleanup, mine, "Urgent call", "Patient short of breath")["name"]
	visit = _raise(cleanup, theirs, "Doctor visit", "Dr Rao wants a demo")["name"]
	done = _raise(cleanup, mine, "Urgent call", "Already called")["name"]
	frappe.db.set_value(TASK, done, "status", "Completed")

	rows = _office_queue(admin)
	assert urgent in rows and visit in rows and done not in rows, list(rows)
	assert rows[urgent]["urgent"] is True and rows[visit]["urgent"] is False, (rows[urgent], rows[visit])
	assert rows[urgent]["subject"] == "Patient short of breath", rows[urgent]
	assert rows[urgent]["raised_by"] and rows[urgent]["status"] == "Open", rows[urgent]
	assert set(rows[urgent]["actions"]) == {"take", "complete"}, rows[urgent]
	# The desk's queue, row for row: the phone shows exactly what the Task list shows.
	assert list(rows) == list(_queue(admin)), "the Office queue differs from the desk's"


def test_only_nhk_admin_may_use_the_office_queue(cleanup):
	from nhk.api import ops
	from nhk.api.ops import NotOffice

	sales_person = _sales_person_only()
	name = _raise(cleanup, sales_person, "Urgent call")["name"]
	calls = (ops.requests, lambda: ops.take_request(name), lambda: ops.complete_request(name))

	# Operations in the desk, but not NHK Admin: the desk queue yes, the Office tab no.
	for role in ("Sales User", "Sales Manager"):
		desk_only = _operations(cleanup, role)
		assert name in _queue(desk_only), role
		for fn in calls:
			_refused(lambda: _as(desk_only, fn), NotOffice)
	for user in (sales_person, _operations(cleanup, "Projects User"), "Administrator", "Guest"):
		for fn in calls:
			_refused(lambda: _as(user, fn), NotOffice)
	assert frappe.db.get_value(TASK, name, "status") == "Open"
	assert _open_assignees(name) == []


def test_take_and_complete_accept_only_post(cleanup):
	from nhk.api import ops

	for fn in (ops.take_request, ops.complete_request):
		assert frappe.allowed_http_methods_for_whitelisted_func[fn] == ["POST"], fn
	assert "GET" in frappe.allowed_http_methods_for_whitelisted_func[ops.requests]


def test_each_row_says_whether_its_order_is_submitted(cleanup):
	"""The phone opens an order only through `ops.sales_order`, which serves submitted orders alone. A Request is
	often raised on a fresh draft from the order form, so the row says which it is."""
	from test_sales_person import _submitted

	user = _sales_users(1)[0]
	admin = _operations(cleanup)
	draft, submitted, cancelled = _submit(cleanup, user), _submit(cleanup, user), _submit(cleanup, user)
	_submitted(cleanup, submitted)
	on_draft = _raise(cleanup, user, "Call for order", sales_order=draft)["name"]
	on_submitted = _raise(cleanup, user, "Call for order", sales_order=submitted)["name"]
	on_cancelled = _raise(cleanup, user, "Call for order", sales_order=cancelled)["name"]
	no_order = _raise(cleanup, user, "Doctor visit")["name"]
	# Cancelled after the Request was raised, as the desk would leave it; the clean-up puts both fields back.
	for field in ("docstatus", "status"):
		cleanup.restore("Sales Order", cancelled, field)
	frappe.db.set_value("Sales Order", cancelled, {"docstatus": 2, "status": "Cancelled"}, update_modified=False)

	rows = _office_queue(admin)
	assert rows[on_draft]["sales_order_submitted"] is False, rows[on_draft]
	assert rows[on_submitted]["sales_order_submitted"] is True, rows[on_submitted]
	assert rows[on_submitted]["sales_order_state"] == "Submitted", rows[on_submitted]
	assert rows[on_cancelled]["sales_order_submitted"] is False, rows[on_cancelled]
	assert rows[no_order]["sales_order_submitted"] is False, rows[no_order]
	# What the phone labels an order it cannot open (not the order's status: a form draft says Pending).
	assert rows[on_draft]["sales_order_state"] == "Draft", rows[on_draft]
	assert rows[on_cancelled]["sales_order_state"] == "Cancelled", rows[on_cancelled]
	assert rows[no_order]["sales_order_state"] is None, rows[no_order]
	# Take answers with the same row.
	assert _office_take(admin, on_draft)["sales_order_submitted"] is False


# --------------------------------------------------------------------------
# take and complete, as on the desk
# --------------------------------------------------------------------------

def test_take_makes_it_working_and_the_taker_holds_it(cleanup):
	from nhk.api import sales_person

	user = _sales_users(1)[0]
	admin = _operations(cleanup)
	name = _raise(cleanup, user, "Urgent call")["name"]

	row = _office_take(admin, name)
	assert frappe.db.get_value(TASK, name, "status") == "Working"
	assert _open_assignees(name) == [admin], _open_assignees(name)
	assert row["status"] == "In Progress" and row["taken_by"] == admin, row
	assert row["taken_by_name"] == get_fullname(admin) and row["urgent"] is True, row
	assert row["actions"] == ["complete"], row
	shown = [r["status"] for r in _as(user, sales_person.tasks)["requests"] if r["name"] == name]
	assert shown == ["In Progress"], shown
	# Taking it again changes nothing.
	assert _office_take(admin, name)["taken_by"] == admin
	assert _open_assignees(name) == [admin]


def test_a_second_taker_is_refused_whether_on_the_phone_or_the_desk(cleanup):
	from nhk.api.request_queue import AlreadyTaken

	user = _sales_users(1)[0]
	first, second = _operations(cleanup), _operations(cleanup)
	on_phone = _raise(cleanup, user, "Urgent call")["name"]
	on_desk = _raise(cleanup, user, "Doctor visit")["name"]

	_office_take(first, on_phone)
	exc = _refused(lambda: _office_take(second, on_phone), AlreadyTaken)
	assert get_fullname(first) in str(exc), exc
	_refused(lambda: _office_complete(second, on_phone), AlreadyTaken)
	assert _office_queue(second)[on_phone]["actions"] == [], _office_queue(second)[on_phone]

	# Taken in the desk, refused on the phone: one queue, one owner.
	from nhk.api import request_queue

	_as(first, request_queue.take, on_desk)
	_refused(lambda: _office_take(second, on_desk), AlreadyTaken)
	_refused(lambda: _office_complete(second, on_desk), AlreadyTaken)
	for name in (on_phone, on_desk):
		assert _open_assignees(name) == [first], name
		assert frappe.db.get_value(TASK, name, "status") == "Working", name


def test_only_the_taker_completes_a_taken_request(cleanup):
	from nhk.api import sales_person

	user = _sales_users(1)[0]
	admin = _operations(cleanup)
	name = _raise(cleanup, user, "Urgent call")["name"]
	_office_take(admin, name)

	row = _office_complete(admin, name)
	task = frappe.db.get_value(TASK, name, ["status", "completed_by", "completed_on"], as_dict=True)
	assert task.status == "Completed" and task.completed_by == admin and str(task.completed_on) == today(), task
	assert row["status"] == "Complete" and row["actions"] == [], row
	assert _open_assignees(name) == []
	assert name not in _office_queue(admin) and name not in _queue(admin)
	shown = [r["status"] for r in _as(user, sales_person.tasks)["requests"] if r["name"] == name]
	assert shown == ["Complete"], shown
	# Done is done.
	_refused(lambda: _office_take(_operations(cleanup), name), frappe.ValidationError, says="Complete")


def test_an_untaken_request_can_be_completed_directly(cleanup):
	user = _sales_users(1)[0]
	admin = _operations(cleanup)
	order = _submit(cleanup, user)
	name = _raise(cleanup, user, "Pickup", sales_order=order, expected_date=add_days(today(), 2))["name"]

	row = _office_complete(admin, name)
	assert frappe.db.get_value(TASK, name, ["status", "completed_by"]) == ("Completed", admin)
	assert row["sales_order"] == order and row["urgent"] is False, row


def test_the_desk_refusals_hold_on_the_phone(cleanup):
	from test_operations_queue import _desk_task

	admin = _operations(cleanup)
	desk = _desk_task(cleanup)
	cancelled = _raise(cleanup, _sales_users(1)[0], "Urgent call")["name"]
	frappe.db.set_value(TASK, cancelled, "status", "Cancelled")

	_refused(lambda: _office_take(admin, desk), frappe.ValidationError, says="not a Request")
	_refused(lambda: _office_complete(admin, desk), frappe.ValidationError, says="not a Request")
	_refused(lambda: _office_take(admin, "TASK-NO-SUCH"), frappe.DoesNotExistError)
	_refused(lambda: _office_take(admin, cancelled), frappe.ValidationError, says="Cancelled")
	_refused(lambda: _office_complete(admin, cancelled), frappe.ValidationError, says="Cancelled")
	assert desk not in _office_queue(admin) and cancelled not in _office_queue(admin)


if __name__ == "__main__":
	import harness

	raise SystemExit(harness.run(sys.modules[__name__]))
