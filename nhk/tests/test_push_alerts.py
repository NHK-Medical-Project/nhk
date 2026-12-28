"""The four V3 push alerts (V3 ticket 15; spec: Notifications) and the Urgent check on Request Type.

* `order_from_form`: a new Sales Order from a Sales Person's form link, to that Sales Person.
* `request_completed`: a Request completed, to the Sales Person who raised it.
* `task_assigned`: a Task assigned to a Sales Person, to that Sales Person.
* `urgent_request`: a new Request of an Urgent type, to every NHK Admin with a device.

Each goes out only after the transaction commits, through the same sender as the
technician's visit alert (`nhk.api.notify`), and the harness's mute flag stops all
of them. Nobody is told about something they did themselves.

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_push_alerts.py

Nothing here reaches Firebase: `_Captured` (test_notify) replaces the sender and
collects what would have gone out. Devices registered here are test tokens on the
users' NHK User records, deleted afterwards.
"""

import contextlib
import sys
import uuid

import frappe

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from test_notify import _Captured, _register
from test_operations_queue import _desk_task, _no_assignment_notices, _operations, _sales_person_only
from test_order_form import _as, _sales_users, _submit
from test_requests import _raise
from test_staff_api import OTHER_USER, PILOT_USER

from nhk.api.sales_person import REQUEST_TYPE, TASK

#: The keys of the technician's `assigned` visit alert before V3 ticket 15. They must not change.
VISIT_KEYS = {"event", "visit_id", "task_id", "type", "title", "body", "when", "customer", "address", "map_url",
	"item", "sales_order_id"}

URGENT_PATCH = "nhk.patches.v3_0.mark_urgent_call_urgent"


def _sales_admin(exclude=()):
	"""A Sales Person login that also holds NHK Admin (on this site, most office staff are both)."""
	for user in _sales_users(9):
		if user not in exclude and "NHK Admin" in frappe.get_roles(user):
			return user
	raise AssertionError("the site needs a Sales Person login that is also an NHK Admin")


def _other_sales_user(user):
	"""Another Sales Person login than `user`."""
	return next(u for u in _sales_users(3) if u != user)


def _admins_with_devices():
	"""Every enabled NHK Admin login with at least one enabled device and not a Sales Person (exactly one enabled,
	non-group Sales Person behind its Employee; V3 ticket 35), read without the code under test."""
	admins = frappe.db.sql(
		"""select distinct hr.parent from `tabHas Role` hr join `tabUser` u on u.name = hr.parent
		where hr.parenttype = 'User' and hr.role = 'NHK Admin' and u.enabled = 1
			and (select count(*) from `tabSales Person` sp join `tabEmployee` e on e.name = sp.employee
				where e.user_id = u.name and sp.enabled = 1 and sp.is_group = 0) != 1""",
		pluck=True,
	)
	with_device = set()
	for user in admins:
		nhk_user = frappe.db.get_value("NHK User", user, "name") or frappe.db.get_value("NHK User", {"email": user})
		if nhk_user and frappe.db.exists("NHK User Device", {"parent": nhk_user, "parenttype": "NHK User",
				"parentfield": "devices", "enabled": 1}):
			with_device.add(user)
	return with_device


def _events(captured, event):
	return [s for s in captured.sent if s["data"]["event"] == event]


def _users(sent):
	return {s["user"] for s in sent}


def _check_strings(data):
	assert all(isinstance(v, str) for v in data.values()), "FCM data values must all be strings: %s" % data


@contextlib.contextmanager
def _request_type_urgent(name, urgent):
	"""Set the Urgent check on one Request Type for the test, and put it back."""
	before = frappe.db.get_value(REQUEST_TYPE, name, "urgent")
	frappe.db.set_value(REQUEST_TYPE, name, "urgent", urgent)
	frappe.db.commit()
	try:
		yield
	finally:
		frappe.db.set_value(REQUEST_TYPE, name, "urgent", before)
		frappe.db.commit()


# --------------------------------------------------------------------------
# the sender
# --------------------------------------------------------------------------

def test_the_visit_alert_keeps_its_payload(cleanup):
	"""The technician's `assigned` alert goes out exactly as before ticket 15."""
	from test_staff_api import _visit

	_register(cleanup, PILOT_USER)
	with _Captured() as captured:
		visit = _visit(cleanup, response="Pending")
		frappe.db.commit()

	sent = captured.to(PILOT_USER)
	assert sent, "the visit alert did not go out"
	for s in sent:
		assert set(s["data"]) == VISIT_KEYS, sorted(set(s["data"]) ^ VISIT_KEYS)
		assert s["data"]["event"] == "assigned" and s["data"]["visit_id"] == visit, s["data"]
		assert (s["doctype"], s["name"]) == ("Technician Visit Entry", visit), s
		_check_strings(s["data"])


def test_a_sales_person_login_can_register_their_phone(cleanup):
	"""Spec, Notifications: registration works for Sales Person logins."""
	from nhk.api import devices

	user = _sales_person_only()
	token = _register(cleanup, user)
	assert token in devices.tokens_for(user)


def test_muted_nothing_goes_out_for_any_of_the_four(cleanup):
	"""The harness's flag mutes the four new alerts as it mutes the visit alert."""
	from nhk.api import notify, request_queue

	user = _sales_person_only()
	_register(cleanup, user)
	ops = _operations(cleanup)
	sent = []
	original = notify._send_one
	notify._send_one = lambda **kwargs: sent.append(kwargs)
	assert frappe.flags.nhk_mute_notifications, "the harness should mute"
	try:
		_submit(cleanup, user)
		request = _raise(cleanup, user, "Urgent call")["name"]
		_as(ops, request_queue.complete, request)
		task = _desk_task(cleanup)
		with _no_assignment_notices():
			_as(ops, request_queue.assign_to_sales_person, task, _as(user, _sales_person_name))
		frappe.db.commit()
	finally:
		notify._send_one = original
	assert not sent, sent


def _sales_person_name():
	from nhk.api.sales_person import current_sales_person

	return current_sales_person()


# --------------------------------------------------------------------------
# order_from_form
# --------------------------------------------------------------------------

def test_a_new_order_from_the_form_link_alerts_that_sales_person_only(cleanup):
	user = _sales_person_only()
	other = _other_sales_user(user)
	mine = {_register(cleanup, user), _register(cleanup, user, platform="iOS")}
	_register(cleanup, other)

	with _Captured() as captured:
		order = _submit(cleanup, user, patient_name="Push Alert Patient")
		assert not captured.sent, "an alert went out before the order was committed"
		frappe.db.commit()

	sent = _events(captured, "order_from_form")
	assert _users(sent) == {user}, _users(sent)
	assert {s["token"] for s in sent} == mine, "not every device of the Sales Person was alerted"
	assert _users(captured.sent) == {user}, "someone else was told: %s" % _users(captured.sent)
	data = sent[0]["data"]
	assert data["sales_order_id"] == order, data
	assert "Push Alert Patient" in data["body"], data
	assert (sent[0]["doctype"], sent[0]["name"]) == ("Sales Order", order), sent[0]
	_check_strings(data)


def test_a_form_order_that_rolls_back_alerts_nobody(cleanup):
	user = _sales_person_only()
	_register(cleanup, user)
	frappe.db.commit()

	with _Captured() as captured:
		_submit(cleanup, user)
		frappe.db.rollback()
		frappe.db.commit()

	assert not captured.sent, captured.sent


# --------------------------------------------------------------------------
# request_completed
# --------------------------------------------------------------------------

def test_completing_a_request_alerts_the_sales_person_who_raised_it_only(cleanup):
	from nhk.api import request_queue

	user = _sales_person_only()
	other = _other_sales_user(user)
	mine = _register(cleanup, user)
	_register(cleanup, other)
	ops = _operations(cleanup)
	request = _raise(cleanup, user, "Doctor visit", "Doctor wants a call")["name"]
	frappe.db.commit()

	with _Captured() as captured:
		_as(ops, request_queue.take, request)
		frappe.db.commit()
		assert not captured.sent, "taking a Request alerted someone: %s" % captured.sent
		_as(ops, request_queue.complete, request)
		assert not captured.sent, "an alert went out before the completion was committed"
		frappe.db.commit()
		# Completing it again changes nothing, and tells nobody again.
		_as(ops, request_queue.complete, request)
		frappe.db.commit()

	sent = _events(captured, "request_completed")
	assert [s["token"] for s in sent] == [mine], sent
	assert _users(captured.sent) == {user}, _users(captured.sent)
	data = sent[0]["data"]
	assert data["task_name"] == request and data["request_type"] == "Doctor visit", data
	assert "Doctor wants a call" in data["body"], data
	assert (sent[0]["doctype"], sent[0]["name"]) == (TASK, request), sent[0]
	_check_strings(data)


def test_a_request_completed_in_the_desk_alerts_its_raiser_too(cleanup):
	user = _sales_person_only()
	_register(cleanup, user)
	request = _raise(cleanup, user, "Doctor visit")["name"]
	frappe.db.commit()

	with _Captured() as captured:
		doc = frappe.get_doc(TASK, request)
		doc.status = "Completed"
		doc.save(ignore_permissions=True)
		frappe.db.commit()

	assert _users(_events(captured, "request_completed")) == {user}, captured.sent


def test_completing_your_own_request_alerts_nobody(cleanup):
	"""An office Sales Person who completes their own Request already knows."""
	from nhk.api import request_queue

	user = _sales_admin()
	_register(cleanup, user)
	request = _raise(cleanup, user, "Doctor visit")["name"]
	frappe.db.commit()

	with _Captured() as captured:
		_as(user, request_queue.complete, request)
		frappe.db.commit()

	assert not _events(captured, "request_completed"), captured.sent


def test_completing_an_ordinary_task_is_not_a_request_completed(cleanup):
	user = _sales_person_only()
	_register(cleanup, user)
	task = _desk_task(cleanup)
	frappe.db.commit()

	with _Captured() as captured:
		doc = frappe.get_doc(TASK, task)
		doc.status = "Completed"
		doc.save(ignore_permissions=True)
		frappe.db.commit()

	assert not _events(captured, "request_completed"), captured.sent


# --------------------------------------------------------------------------
# task_assigned
# --------------------------------------------------------------------------

def test_a_task_assigned_to_a_sales_person_alerts_them_only(cleanup):
	from nhk.api import request_queue
	from nhk.api.sales_person import current_sales_person

	user = _sales_person_only()
	other = _other_sales_user(user)
	mine = _register(cleanup, user)
	_register(cleanup, other)
	ops = _operations(cleanup)
	task = _desk_task(cleanup, "Call the doctor back")
	frappe.db.commit()

	with _Captured() as captured, _no_assignment_notices():
		_as(ops, request_queue.assign_to_sales_person, task, current_sales_person(user))
		assert not captured.sent, "an alert went out before the assignment was committed"
		frappe.db.commit()
		# The same person again changes nothing, and tells nobody again.
		_as(ops, request_queue.assign_to_sales_person, task, current_sales_person(user))
		frappe.db.commit()

	sent = _events(captured, "task_assigned")
	assert [s["token"] for s in sent] == [mine], sent
	assert _users(captured.sent) == {user}, _users(captured.sent)
	data = sent[0]["data"]
	assert data["task_name"] == task and "Call the doctor back" in data["body"], data
	assert (sent[0]["doctype"], sent[0]["name"]) == (TASK, task), sent[0]
	_check_strings(data)


def test_assigning_a_task_to_yourself_alerts_nobody(cleanup):
	from nhk.api import request_queue
	from nhk.api.sales_person import current_sales_person

	user = _sales_admin()
	_register(cleanup, user)
	task = _desk_task(cleanup)
	frappe.db.commit()

	with _Captured() as captured, _no_assignment_notices():
		_as(user, request_queue.assign_to_sales_person, task, current_sales_person(user))
		frappe.db.commit()

	assert not _events(captured, "task_assigned"), captured.sent


# --------------------------------------------------------------------------
# urgent_request
# --------------------------------------------------------------------------

def _an_admin_with_a_test_device(cleanup, exclude=()):
	"""An enabled NHK Admin with an NHK User who is not a Sales Person, given a test device."""
	from nhk.api.sales_person import sales_person_of

	for user in frappe.get_all("Has Role", filters={"role": "NHK Admin", "parenttype": "User"},
			pluck="parent", order_by="parent"):
		if user in exclude or user == "Administrator" or sales_person_of(user):
			continue
		if not frappe.db.get_value("User", user, "enabled"):
			continue
		if frappe.db.get_value("NHK User", user, "name") or frappe.db.get_value("NHK User", {"email": user}):
			return user, _register(cleanup, user)
	raise AssertionError("the site needs an enabled NHK Admin with an NHK User")


def test_a_new_urgent_call_alerts_every_nhk_admin_with_a_device_and_nobody_else(cleanup):
	user = _sales_person_only()
	admin, token = _an_admin_with_a_test_device(cleanup)
	_register(cleanup, OTHER_USER)  # a technician with a device, not an NHK Admin
	assert "NHK Admin" not in frappe.get_roles(OTHER_USER), "fixture assumption: %s is not an NHK Admin" % OTHER_USER
	frappe.db.commit()
	expected = _admins_with_devices() - {user}
	assert admin in expected and OTHER_USER not in expected, (admin, expected)

	with _Captured() as captured:
		request = _raise(cleanup, user, "Urgent call", "Patient short of breath")["name"]
		assert not captured.sent, "an alert went out before the Request was committed"
		frappe.db.commit()

	sent = _events(captured, "urgent_request")
	assert _users(sent) == expected, (sorted(_users(sent) - expected), sorted(expected - _users(sent)))
	assert _users(captured.sent) == expected, "someone else was told"
	assert token in {s["token"] for s in sent if s["user"] == admin}
	data = next(s for s in sent if s["user"] == admin)["data"]
	assert data["task_name"] == request and data["request_type"] == "Urgent call", data
	assert "Patient short of breath" in data["body"], data
	_check_strings(data)


def test_the_sales_person_who_raised_an_urgent_call_is_not_alerted_even_as_an_admin(cleanup):
	user = _sales_admin()
	_register(cleanup, user)
	frappe.db.commit()

	with _Captured() as captured:
		_raise(cleanup, user, "Urgent call")
		frappe.db.commit()

	sent = _events(captured, "urgent_request")
	assert sent, "no admin was alerted"
	assert user not in _users(sent), "the raiser was told about their own Request"


def test_other_requests_alert_nobody_when_raised(cleanup):
	user = _sales_person_only()
	order = _submit(cleanup, user)
	frappe.db.commit()

	with _Captured() as captured:
		for kind in ("Doctor visit", "Call for order", "Visit for order"):
			_raise(cleanup, user, kind, sales_order=order)
		frappe.db.commit()

	assert not captured.sent, captured.sent


# --------------------------------------------------------------------------
# the Urgent check decides urgency everywhere
# --------------------------------------------------------------------------

def test_the_urgent_check_on_the_type_decides_urgency(cleanup):
	"""Owner, ticket 13: urgency is the Request Type's Urgent check, not its name: the Office queue's
	marking, the home card's urgent count and the alert all follow it."""
	from nhk.api import ops

	user = _sales_person_only()
	admin, _token = _an_admin_with_a_test_device(cleanup)
	assert frappe.db.get_value(REQUEST_TYPE, "Urgent call", "urgent") == 1, "run the migrate: Urgent call is not Urgent"
	assert frappe.db.get_value(REQUEST_TYPE, "Doctor visit", "urgent") == 0

	with _request_type_urgent("Doctor visit", 1), _request_type_urgent("Urgent call", 0):
		before = _as(admin, ops.home_cards)["requests"]
		with _Captured() as captured:
			doctor = _raise(cleanup, user, "Doctor visit")["name"]
			call = _raise(cleanup, user, "Urgent call")["name"]
			frappe.db.commit()
		alerted = {s["data"]["task_name"] for s in _events(captured, "urgent_request")}
		assert alerted == {doctor}, alerted

		rows = {r["name"]: r for r in _as(admin, ops.requests)}
		assert rows[doctor]["urgent"] is True and rows[call]["urgent"] is False, (rows[doctor], rows[call])
		after = _as(admin, ops.home_cards)["requests"]
		assert after["urgent"] == before["urgent"] + 1 and after["open"] == before["open"] + 2, (before, after)


def test_the_patch_marks_urgent_call_once_and_a_migrate_keeps_a_desk_edit(cleanup):
	import importlib

	from frappe.modules.patch_handler import run_single

	assert frappe.db.exists("Patch Log", {"patch": URGENT_PATCH}), "no migrate has run the Urgent patch"
	assert URGENT_PATCH + ".execute" in frappe.get_hooks("after_install", app_name="nhk"), \
		"a new site would have no Urgent type"
	with open(frappe.get_app_path("nhk", "patches.txt")) as f:
		assert URGENT_PATCH in f.read().split()
	patch = importlib.import_module(URGENT_PATCH)

	with _request_type_urgent("Urgent call", 0), _request_type_urgent("Doctor visit", 1):
		# A migrate does not run it again: the desk's edits stay.
		run_single(URGENT_PATCH)
		assert frappe.db.get_value(REQUEST_TYPE, "Urgent call", "urgent") == 0, "a migrate undid a desk edit"
		# Run by hand it marks Urgent call and changes no other type; twice is the same as once.
		patch.execute()
		patch.execute()
		assert frappe.db.get_value(REQUEST_TYPE, "Urgent call", "urgent") == 1
		assert frappe.db.get_value(REQUEST_TYPE, "Doctor visit", "urgent") == 1, "the patch changed another type"


def test_the_patch_does_nothing_without_an_urgent_call_type(cleanup):
	import importlib

	patch = importlib.import_module(URGENT_PATCH)
	missing = "V3 No Such Type " + uuid.uuid4().hex[:6]
	patch.execute(missing)
	assert not frappe.db.exists(REQUEST_TYPE, missing)


if __name__ == "__main__":
	import harness
	raise SystemExit(harness.run(sys.modules[__name__]))
