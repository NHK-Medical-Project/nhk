"""A Sales Person's private Reminders and the Tasks assigned to them (V3 ticket 11; spec: Requests and Reminders).

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_reminders.py

Needs `bench migrate` (ticket 09's Task fields, ticket 10's Task permissions for
Operations). Every Task, Sales Order and User made here is deleted afterwards,
with the assignments on them. Sales Person logins are the site's own.
"""

import sys
import uuid

import frappe
from frappe.utils import add_days, getdate, today

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from test_operations_queue import (
	_complete,
	_desk_task,
	_no_assignment_notices,
	_open_assignees,
	_operations,
	_queue,
	_refused,
	_sales_person_only,
	_take,
	_two_sales_users,
)
from test_order_form import _as, _submit
from test_requests import _raise

from nhk.api.sales_person import PRIVATE, RAISED_BY, SALES_ORDER_FIELD, TASK


def _remind(cleanup, user, subject="Call Ravi back", due_date=None, **kwargs):
	"""`add_reminder` as `user`; the Task it makes is deleted afterwards."""
	from nhk.api import sales_person

	row = _as(user, sales_person.add_reminder, "%s %s" % (subject, uuid.uuid4().hex[:6]),
		due_date or add_days(today(), 1), **kwargs)
	cleanup.add(TASK, row["name"])
	return row


def _tasks(user):
	from nhk.api import sales_person

	return _as(user, sales_person.tasks)


def _names(rows):
	return [r["name"] for r in rows]


def _set(user, name, status):
	from nhk.api import sales_person

	return _as(user, sales_person.set_task_status, name, status)


def _assign(cleanup, ops, user, subject="Call the doctor back", **fields):
	"""A Task Operations made and handed to `user`'s Sales Person."""
	from nhk.api import request_queue, sales_person

	task = _desk_task(cleanup, subject, **fields)
	with _no_assignment_notices():
		_as(ops, request_queue.assign_to_sales_person, task, sales_person.current_sales_person(user))
	return task


# --------------------------------------------------------------------------
# adding a Reminder
# --------------------------------------------------------------------------

def test_a_sales_person_adds_a_private_reminder_with_or_without_an_order(cleanup):
	from nhk.api import sales_person

	user = _sales_person_only()
	order = _submit(cleanup, user)
	due = add_days(today(), 3)
	on_order = _remind(cleanup, user, "Ask about the CPAP", due, sales_order=order)
	loose = _remind(cleanup, user, "Follow up the lead", today())

	assert on_order["status"] == "Open" and on_order["sales_order"] == order, on_order
	assert str(on_order["expected_date"]) == str(getdate(due)), on_order
	assert on_order["request_type"] is None, on_order
	assert set(on_order["actions"]) == {"in_progress", "complete"}, on_order
	assert loose["sales_order"] is None and str(loose["expected_date"]) == today(), loose

	stored = frappe.db.get_value(TASK, on_order["name"], [PRIVATE, RAISED_BY, "owner", "status"], as_dict=True)
	assert stored[PRIVATE] == 1 and stored.owner == user and stored.status == "Open", stored
	assert stored[RAISED_BY] == sales_person.current_sales_person(user), stored

	mine = _tasks(user)
	assert {on_order["name"], loose["name"]} <= set(_names(mine["reminders"])), mine["reminders"]
	assert not {on_order["name"], loose["name"]} & set(_names(mine["requests"] + mine["assigned"]))

	# The order's details show the Reminders on it, apart from its Requests.
	details = _as(user, sales_person.order, order)
	assert _names(details["reminders"]) == [on_order["name"]], details["reminders"]
	assert on_order["name"] not in _names(details["requests"])


def test_a_reminder_needs_a_subject_and_a_due_date_and_an_order_of_ones_own(cleanup):
	from nhk.api import sales_person

	theirs, user = _two_sales_users()
	someone_elses = _submit(cleanup, theirs)

	def refused(error, says, subject="Call back", due_date=None, **kwargs):
		before = frappe.db.count(TASK, {PRIVATE: 1, "owner": user})
		exc = _refused(lambda: _as(user, sales_person.add_reminder, subject,
			add_days(today(), 1) if due_date is None else due_date, **kwargs), error, says)
		assert frappe.db.count(TASK, {PRIVATE: 1, "owner": user}) == before, "a refused reminder left a Task"
		return exc

	refused(frappe.ValidationError, "subject", subject="  ")
	refused(frappe.ValidationError, "at most 140", subject="x" * 141)
	refused(frappe.ValidationError, "due date", due_date="")
	refused(frappe.ValidationError, "not a date", due_date="someday")
	refused(frappe.ValidationError, "already past", due_date=add_days(today(), -1))
	refused(frappe.PermissionError, "not one of yours", sales_order=someone_elses)

	ops = _operations(cleanup)
	_refused(lambda: _as(ops, sales_person.add_reminder, "Call back", today()), sales_person.NotASalesPerson)


# --------------------------------------------------------------------------
# a Reminder is its Sales Person's alone
# --------------------------------------------------------------------------

def test_a_reminder_is_never_seen_by_another_sales_person(cleanup):
	theirs, user = _two_sales_users()
	reminder = _remind(cleanup, user)["name"]

	other = _tasks(theirs)
	assert reminder not in _names(other["requests"] + other["reminders"] + other["assigned"])
	_refused(lambda: _set(theirs, reminder, "complete"), frappe.DoesNotExistError)
	assert frappe.db.get_value(TASK, reminder, "status") == "Open"
	# Nor in the desk, whether or not their login has a right to the Task list there.
	frappe.set_user(theirs)
	try:
		try:
			listed = frappe.get_list(TASK, pluck="name", limit=0)
		except frappe.PermissionError:
			listed = []
	finally:
		frappe.set_user("Administrator")
	assert reminder not in listed
	assert not frappe.has_permission(TASK, "read", doc=reminder, user=theirs)


def test_a_reminder_is_never_in_the_operations_queue_nor_on_the_sales_orders_tasks(cleanup):
	from nhk.api import request_queue

	user = _sales_person_only()
	ops = _operations(cleanup)
	order = _submit(cleanup, user)
	reminder = _remind(cleanup, user, sales_order=order)["name"]
	request = _raise(cleanup, user, "Call for order", sales_order=order)["name"]

	queued = _queue(ops)
	assert request in queued and reminder not in queued, list(queued)
	assert _names(_as(ops, request_queue.order_tasks, order)) == [request]
	assert _as(ops, request_queue.task_actions, reminder) == {
		"actions": [], "can_assign": False, "taken_by_name": None}
	_refused(lambda: _take(ops, reminder), frappe.DoesNotExistError)
	_refused(lambda: _complete(ops, reminder), frappe.DoesNotExistError)
	_refused(lambda: _as(ops, request_queue.assign_to_sales_person, reminder, "anyone"), frappe.DoesNotExistError)

	frappe.set_user(ops)
	try:
		assert reminder not in frappe.get_list(TASK, filters={SALES_ORDER_FIELD: order}, pluck="name")
	finally:
		frappe.set_user("Administrator")
	assert not frappe.has_permission(TASK, "read", doc=reminder, user=ops)
	assert frappe.db.get_value(TASK, reminder, "status") == "Open"


# --------------------------------------------------------------------------
# moving my Reminders
# --------------------------------------------------------------------------

def test_a_sales_person_moves_their_reminder_in_progress_complete_and_open_again(cleanup):
	user = _sales_person_only()
	name = _remind(cleanup, user)["name"]

	row = _set(user, name, "in_progress")
	assert row["status"] == "In Progress" and set(row["actions"]) == {"open", "complete"}, row
	assert frappe.db.get_value(TASK, name, "status") == "Working"

	row = _set(user, name, "complete")
	assert row["status"] == "Complete" and row["actions"] == ["open"], row
	done = frappe.db.get_value(TASK, name, ["status", "completed_by", "completed_on"], as_dict=True)
	assert done.status == "Completed" and done.completed_by == user and str(done.completed_on) == today(), done

	# The same again changes nothing; a Complete Reminder can be opened again.
	assert _set(user, name, "complete")["status"] == "Complete"
	row = _set(user, name, "open")
	assert row["status"] == "Open" and set(row["actions"]) == {"in_progress", "complete"}, row
	reopened = frappe.db.get_value(TASK, name, ["status", "completed_by", "completed_on"], as_dict=True)
	assert reopened.status == "Open" and not reopened.completed_by and not reopened.completed_on, reopened

	listed = {r["name"]: r for r in _tasks(user)["reminders"]}
	assert listed[name]["status"] == "Open", listed[name]


def test_reminders_are_listed_open_ones_first_by_due_date(cleanup):
	user = _sales_person_only()
	later = _remind(cleanup, user, "Later", add_days(today(), 5))["name"]
	sooner = _remind(cleanup, user, "Sooner", add_days(today(), 1))["name"]
	done = _remind(cleanup, user, "Done", today())["name"]
	_set(user, done, "complete")

	names = [n for n in _names(_tasks(user)["reminders"]) if n in (later, sooner, done)]
	assert names == [sooner, later, done], names


def test_the_overdue_job_leaves_reminders_as_their_sales_person_set_them(cleanup):
	from erpnext.projects.doctype.task.task import set_tasks_as_overdue

	user = _sales_person_only()
	waiting = _remind(cleanup, user)["name"]
	started = _remind(cleanup, user)["name"]
	_set(user, started, "in_progress")
	for name in (waiting, started):
		frappe.db.set_value(TASK, name, "exp_end_date", add_days(today(), -2), update_modified=False)
	frappe.db.commit()

	set_tasks_as_overdue()

	assert frappe.db.get_value(TASK, waiting, "status") == "Open"
	assert frappe.db.get_value(TASK, started, "status") == "Working"


# --------------------------------------------------------------------------
# Tasks Operations assigned to me
# --------------------------------------------------------------------------

def test_a_sales_person_moves_a_task_assigned_to_them_and_sees_it_complete(cleanup):
	user = _sales_person_only()
	ops = _operations(cleanup)
	task = _assign(cleanup, ops, user)

	listed = {r["name"]: r for r in _tasks(user)["assigned"]}
	assert set(listed[task]["actions"]) == {"in_progress", "complete"}, listed[task]

	row = _set(user, task, "in_progress")
	assert row["status"] == "In Progress" and set(row["actions"]) == {"open", "complete"}, row
	assert frappe.db.get_value(TASK, task, "status") == "Working"
	assert _open_assignees(task) == [user]

	row = _set(user, task, "complete")
	assert row["status"] == "Complete" and row["actions"] == [], row
	done = frappe.db.get_value(TASK, task, ["status", "completed_by"], as_dict=True)
	assert done.status == "Completed" and done.completed_by == user, done
	# ERPNext closes the assignment; the Task stays in their list, Complete, and cannot be moved again.
	assert _open_assignees(task) == []
	listed = {r["name"]: r for r in _tasks(user)["assigned"]}
	assert listed[task]["status"] == "Complete" and listed[task]["actions"] == [], listed[task]
	_refused(lambda: _set(user, task, "open"), frappe.ValidationError)
	assert frappe.db.get_value(TASK, task, "status") == "Completed"


def test_a_task_taken_off_a_sales_person_leaves_their_list_and_their_hands(cleanup):
	from frappe.desk.form import assign_to

	user = _sales_person_only()
	ops = _operations(cleanup)
	task = _assign(cleanup, ops, user)
	with _no_assignment_notices():
		_as(ops, assign_to.remove, TASK, task, user)

	assert task not in _names(_tasks(user)["assigned"])
	_refused(lambda: _set(user, task, "complete"), frappe.PermissionError)
	assert frappe.db.get_value(TASK, task, "status") == "Open"


def test_set_task_status_is_refused_on_anything_not_mine_to_move(cleanup):
	from frappe.desk.form import assign_to

	from nhk.api import sales_person

	theirs, user = _two_sales_users()
	ops = _operations(cleanup)
	order = _submit(cleanup, user)
	request = _raise(cleanup, user, "Call for order", sales_order=order)["name"]
	unassigned = _desk_task(cleanup, "Nobody's")
	someone_elses = _assign(cleanup, ops, theirs)
	reminder = _remind(cleanup, user)["name"]

	# My own Request is Operations' to move, not mine, even if one were ever assigned to me.
	_refused(lambda: _set(user, request, "complete"), frappe.PermissionError)
	with _no_assignment_notices():
		_as(ops, assign_to.add, {"assign_to": [user], "doctype": TASK, "name": request})
	_refused(lambda: _set(user, request, "complete"), frappe.PermissionError)
	_refused(lambda: _set(user, unassigned, "complete"), frappe.PermissionError)
	_refused(lambda: _set(user, someone_elses, "complete"), frappe.PermissionError)
	_refused(lambda: _set(user, "TASK-NOPE-0", "complete"), frappe.DoesNotExistError)
	_refused(lambda: _set(user, reminder, "pending"), frappe.ValidationError, "pending")
	_refused(lambda: _set(ops, reminder, "complete"), sales_person.NotASalesPerson)
	for name in (request, unassigned, someone_elses, reminder):
		assert frappe.db.get_value(TASK, name, "status") == "Open", name

	cancelled = _remind(cleanup, user)["name"]
	frappe.db.set_value(TASK, cancelled, "status", "Cancelled")
	_refused(lambda: _set(user, cancelled, "open"), frappe.ValidationError)


# --------------------------------------------------------------------------
# the Tasks tab
# --------------------------------------------------------------------------

def test_the_tasks_tab_holds_my_requests_my_reminders_and_tasks_assigned_to_me(cleanup):
	theirs, user = _two_sales_users()
	ops = _operations(cleanup)
	request = _raise(cleanup, user, "Urgent call")["name"]
	reminder = _remind(cleanup, user)["name"]
	assigned = _assign(cleanup, ops, user)
	their_request = _raise(cleanup, theirs, "Urgent call")["name"]
	their_reminder = _remind(cleanup, theirs)["name"]
	their_task = _assign(cleanup, ops, theirs)

	mine = _tasks(user)
	assert set(mine) == {"requests", "reminders", "assigned"}, list(mine)
	every = set(_names(mine["requests"] + mine["reminders"] + mine["assigned"]))
	assert request in _names(mine["requests"]), mine["requests"]
	assert reminder in _names(mine["reminders"]), mine["reminders"]
	assert assigned in _names(mine["assigned"]), mine["assigned"]
	assert not {their_request, their_reminder, their_task} & every
	# A Request carries no actions for its Sales Person: Operations moves it.
	row = next(r for r in mine["requests"] if r["name"] == request)
	assert row["actions"] == [] and row["request_type"] == "Urgent call", row


if __name__ == "__main__":
	import harness
	raise SystemExit(harness.run(sys.modules[__name__]))
