"""Requests a Sales Person raises for Operations (V3 ticket 09): the Request
Type list, the Task fields that make a Task a Request, and the Sales Person
API's `raise_request`, `request_types` and `tasks`.

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_requests.py

Needs `bench migrate`: the Request Type doctype, its five types (seed patch) and
the Task custom fields (fixtures). Every Task, Sales Order and Request Type made
here is deleted afterwards; the seeded "Doctor visit" is edited, deleted and put
back for a moment, so do not run this while someone raises a Doctor visit.
"""

import sys
import uuid

import frappe
from frappe.utils import add_days, getdate, today

sys.path.insert(0, __file__.rsplit("/", 1)[0])

# Importing it also captures the order form's mail, as its own tests do.
from test_order_form import _as, _sales_users, _submit

from nhk.api.sales_person import TASK

SEEDED = {
	# type: (needs a Sales Order, asks for the patient's preferred date)
	"Visit for order": (1, 0),
	"Call for order": (1, 0),
	"Urgent call": (0, 0),
	"Doctor visit": (0, 0),
	"Pickup": (1, 1),
}
NEEDS_ORDER = [t for t, (order, _date) in SEEDED.items() if order]
NO_ORDER = [t for t, (order, _date) in SEEDED.items() if not order]


def _date_if_needed(request_type):
	"""A preferred date for the seeded types that ask for one, else nothing."""
	return {"expected_date": add_days(today(), 1)} if SEEDED[request_type][1] else {}


def _raise(cleanup, user, request_type, subject="Patient asked", **kwargs):
	"""`raise_request` as `user`; the Task it makes is deleted afterwards."""
	from nhk.api import sales_person

	row = _as(user, sales_person.raise_request, request_type, subject, **kwargs)
	cleanup.add(TASK, row["name"])
	return row


def _tasks_raised_by(user):
	from nhk.api.sales_person import RAISED_BY, current_sales_person

	return frappe.db.count(TASK, {RAISED_BY: current_sales_person(user)})


def _refused(user, request_type, error=frappe.ValidationError, says=None, **kwargs):
	"""`raise_request` as `user` must fail with `error` and leave no Task."""
	from nhk.api import sales_person

	before = _tasks_raised_by(user)
	try:
		_as(user, sales_person.raise_request, request_type, kwargs.pop("subject", "Patient asked"), **kwargs)
	except error as exc:
		if says:
			assert says in str(exc), exc
		assert _tasks_raised_by(user) == before, "a refused request left a Task"
		return
	raise AssertionError("%s was raised with %s" % (request_type, kwargs))


def _operations_user():
	"""An enabled NHK Admin login that is not a Sales Person: Operations in the desk."""
	from nhk.api.sales_person import sales_person_of

	for user in frappe.get_all("Has Role", filters={"role": "NHK Admin", "parenttype": "User"},
			pluck="parent", order_by="parent"):
		if user == "Administrator" or sales_person_of(user):
			continue
		if frappe.db.get_value("User", user, "enabled"):
			return user
	raise AssertionError("no NHK Admin login on this site that is not a sales person")


# --------------------------------------------------------------------------
# the Request Type list
# --------------------------------------------------------------------------

def test_the_app_reads_the_types_from_the_server(cleanup):
	from nhk.api import sales_person

	user = _sales_users(1)[0]
	types = {t["name"]: t for t in _as(user, sales_person.request_types)}
	assert set(SEEDED) <= set(types), types
	for name, (needs_order, needs_date) in SEEDED.items():
		assert types[name] == {"name": name, "needs_sales_order": bool(needs_order),
			"needs_date": bool(needs_date)}, types[name]


def test_an_admin_adds_a_request_type_in_the_desk_and_sales_persons_can_raise_it(cleanup):
	from nhk.api import sales_person
	from nhk.api.sales_person import REQUEST_TYPE

	admin = _operations_user()
	assert frappe.has_permission(REQUEST_TYPE, "create", user=admin)
	assert frappe.has_permission(REQUEST_TYPE, "write", user=admin)

	name = "V3 Test Type " + uuid.uuid4().hex[:6]
	frappe.set_user(admin)
	try:
		frappe.get_doc({"doctype": REQUEST_TYPE, "request_type": name, "needs_sales_order": 0}).insert()
	finally:
		frappe.set_user("Administrator")
	cleanup.add(REQUEST_TYPE, name)

	user = _sales_users(1)[0]
	assert name in [t["name"] for t in _as(user, sales_person.request_types)]
	row = _raise(cleanup, user, name, "A new kind of request")
	assert row["request_type"] == name, row


#: The seed patch, as `patches.txt` names it.
SEED_PATCH = "nhk.patches.v3_0.seed_request_types"


def _migrate_steps():
	"""What `bench migrate` does that could touch Request Types. No nhk fixture holds them (syncing every
	fixture here would wait on other queued jobs, known issue 31); the seed patch runs, as a migrate runs it,
	only when the Patch Log does not have it yet."""
	import glob
	import json

	from frappe.modules.patch_handler import run_single

	from nhk.api.sales_person import REQUEST_TYPE

	fixtures = frappe.get_hooks("fixtures", app_name="nhk")
	assert REQUEST_TYPE not in [f if isinstance(f, str) else f["dt"] for f in fixtures]
	for path in glob.glob(frappe.get_app_path("nhk", "fixtures", "*.json")):
		with open(path) as f:
			assert not [d for d in json.load(f) if d.get("doctype") == REQUEST_TYPE], path
	run_single(SEED_PATCH)


def test_a_migrate_keeps_what_an_admin_changed_or_deleted_in_the_desk(cleanup):
	"""Owner, 2026-12-11: the five types are seeded once; the desk owns them afterwards."""
	from nhk.api.sales_person import REQUEST_TYPE, REQUEST_TYPE_FIELD, TASK

	name = "Doctor visit"  # no seeded Request uses it, so it can be deleted for a moment
	row = frappe.db.get_value(REQUEST_TYPE, name, ["needs_sales_order", "needs_date"], as_dict=True)
	assert row == {"needs_sales_order": 0, "needs_date": 0}, row
	try:
		edited = frappe.get_doc(REQUEST_TYPE, name)
		edited.needs_sales_order = 1
		edited.save()
		frappe.db.commit()
		_migrate_steps()
		kept = frappe.db.get_value(REQUEST_TYPE, name, "needs_sales_order")
		assert kept == 1, "a migrate undid a desk edit"

		in_use = frappe.db.get_value(TASK, {REQUEST_TYPE_FIELD: name}, "name")
		assert not in_use, "%s uses %s, so the deletion cannot be tried here" % (in_use, name)
		frappe.delete_doc(REQUEST_TYPE, name)
		frappe.db.commit()
		_migrate_steps()
		assert not frappe.db.exists(REQUEST_TYPE, name), "a migrate put back a type deleted in the desk"
	finally:
		if frappe.db.exists(REQUEST_TYPE, name):
			frappe.db.set_value(REQUEST_TYPE, name, {"needs_sales_order": 0, "needs_date": 0})
		else:
			frappe.get_doc({"doctype": REQUEST_TYPE, "request_type": name}).insert()
		frappe.db.commit()


def test_the_seed_patch_adds_only_missing_types_and_changes_none(cleanup):
	import importlib

	from nhk.api.sales_person import REQUEST_TYPE

	# A migrate ran it on this site; a new site runs it on install, where every patch is marked done unrun.
	assert frappe.db.exists("Patch Log", {"patch": SEED_PATCH}), "no migrate has run the seed patch"
	assert SEED_PATCH + ".execute" in frappe.get_hooks("after_install", app_name="nhk")
	seed = importlib.import_module(SEED_PATCH)
	assert {t: (o, d) for t, o, d in seed.TYPES} == SEEDED, seed.TYPES

	name = "Doctor visit"
	try:
		frappe.db.set_value(REQUEST_TYPE, name, "needs_date", 1)
		seed.execute()
		kept = frappe.db.get_value(REQUEST_TYPE, name, "needs_date")
		assert kept == 1, "the patch changed an existing type"
		for t in SEEDED:
			assert frappe.db.exists(REQUEST_TYPE, t), t
	finally:
		frappe.db.set_value(REQUEST_TYPE, name, "needs_date", 0)
		frappe.db.commit()

	# On a site without the types, it adds each with its flags.
	extra = "V3 Test Seed " + uuid.uuid4().hex[:6]
	seed.execute((*seed.TYPES, (extra, 1, 1)))
	cleanup.add(REQUEST_TYPE, extra)
	added = frappe.db.get_value(REQUEST_TYPE, extra, ["needs_sales_order", "needs_date"], as_dict=True)
	assert added == {"needs_sales_order": 1, "needs_date": 1}, added


# --------------------------------------------------------------------------
# raise_request: the rules
# --------------------------------------------------------------------------

def test_types_that_need_a_sales_order_are_refused_without_one(cleanup):
	user = _sales_users(1)[0]
	for request_type in NEEDS_ORDER:
		for blank in (None, "", "  "):
			_refused(user, request_type, says="needs the Sales Order", sales_order=blank,
				**_date_if_needed(request_type))


def test_a_sales_order_not_tagged_to_me_is_refused(cleanup):
	mine, theirs = _sales_users(2)
	their_order = _submit(cleanup, theirs)
	for request_type in list(SEEDED):
		_refused(mine, request_type, frappe.PermissionError, sales_order=their_order,
			**_date_if_needed(request_type))
	_refused(mine, "Urgent call", frappe.PermissionError, sales_order="SAL-ORD-NO-SUCH-ORDER")


def test_a_request_on_my_own_order_is_raised_open_and_linked_to_it(cleanup):
	user = _sales_users(1)[0]
	order = _submit(cleanup, user)
	for request_type in ("Visit for order", "Call for order"):
		row = _raise(cleanup, user, request_type, "  Call the patient back  ",
			notes="After 4 pm\nAsk for Ravi", sales_order=order)
		assert row["request_type"] == request_type and row["sales_order"] == order, row
		assert row["subject"] == "Call the patient back", row
		assert row["notes"] == "After 4 pm\nAsk for Ravi", row
		assert row["status"] == "Open", row


def test_urgent_call_and_doctor_visit_need_no_sales_order(cleanup):
	user = _sales_users(1)[0]
	for request_type in NO_ORDER:
		row = _raise(cleanup, user, request_type, "Dr Rao's patient has no order yet")
		assert row["sales_order"] is None and row["status"] == "Open", row
	# They may still be about an order.
	order = _submit(cleanup, user)
	assert _raise(cleanup, user, "Urgent call", sales_order=order)["sales_order"] == order


def test_a_pickup_needs_the_patients_preferred_date_and_it_becomes_the_expected_date(cleanup):
	from nhk.api.sales_person import RAISED_BY, REQUEST_TYPE_FIELD, SALES_ORDER_FIELD, current_sales_person

	user = _sales_users(1)[0]
	order = _submit(cleanup, user)
	for blank in (None, "", " "):
		_refused(user, "Pickup", says="preferred date", sales_order=order, expected_date=blank)
	_refused(user, "Pickup", says="already past", sales_order=order, expected_date=add_days(today(), -1))
	_refused(user, "Pickup", sales_order=order, expected_date="not a date")

	date = add_days(today(), 3)
	row = _raise(cleanup, user, "Pickup", "Pick up the concentrator", sales_order=order, expected_date=date)
	assert row["expected_date"] == getdate(date), row
	task = frappe.db.get_value(TASK, row["name"], ["exp_end_date", "status", REQUEST_TYPE_FIELD,
		SALES_ORDER_FIELD, RAISED_BY], as_dict=True)
	assert task.exp_end_date == getdate(date) and task.status == "Open", task
	assert (task[REQUEST_TYPE_FIELD], task[SALES_ORDER_FIELD], task[RAISED_BY]) == (
		"Pickup", order, current_sales_person(user)), task
	# Today is still a date the patient can ask for.
	_raise(cleanup, user, "Pickup", sales_order=order, expected_date=today())


def test_a_subject_and_a_known_type_are_required_and_long_text_is_refused(cleanup):
	from nhk.api.sales_person import MAX_NOTES, MAX_SUBJECT

	user = _sales_users(1)[0]
	_refused(user, "Urgent call", says="subject", subject="   ")
	_refused(user, "Urgent call", subject="x" * (MAX_SUBJECT + 1))
	_refused(user, "Urgent call", notes="x" * (MAX_NOTES + 1))
	_refused(user, "No Such Type", says="request type")
	_refused(user, "", says="request type")


def test_markup_in_a_request_is_kept_as_text(cleanup):
	user = _sales_users(1)[0]
	row = _raise(cleanup, user, "Urgent call", "<b>Call</b> now", notes="<script>x</script> & more\nline two")
	assert row["subject"] == "<b>Call</b> now", row
	assert row["notes"] == "<script>x</script> & more\nline two", row
	description = frappe.db.get_value(TASK, row["name"], "description")
	assert "<script>" not in description and "&lt;script&gt;" in description, description


# --------------------------------------------------------------------------
# what Operations sees in the desk
# --------------------------------------------------------------------------

def test_a_raised_request_is_a_task_operations_reads_with_its_fields(cleanup):
	from nhk.api.sales_person import (
		PRIVATE, RAISED_BY, REQUEST_TYPE_FIELD, SALES_ORDER_FIELD, current_sales_person,
	)

	user = _sales_users(1)[0]
	order = _submit(cleanup, user)
	row = _raise(cleanup, user, "Call for order", "Confirm the delivery time",
		notes="Patient is at work till 6", sales_order=order)

	task = frappe.get_doc(TASK, row["name"])
	assert task.meta.has_field(PRIVATE), "no private flag on Task"
	assert task.subject == "Confirm the delivery time" and task.status == "Open", task.as_dict()
	assert task.get(REQUEST_TYPE_FIELD) == "Call for order" and task.get(SALES_ORDER_FIELD) == order
	assert task.get(RAISED_BY) == current_sales_person(user) and not task.get(PRIVATE)
	assert task.owner == user, task.owner
	assert "Patient is at work till 6" in task.description, task.description


# --------------------------------------------------------------------------
# tasks: my Requests and their status
# --------------------------------------------------------------------------

def test_tasks_lists_only_my_requests_newest_first(cleanup):
	from nhk.api import sales_person

	mine, theirs = _sales_users(2)
	first = _raise(cleanup, mine, "Urgent call", "First")["name"]
	second = _raise(cleanup, mine, "Doctor visit", "Second")["name"]
	their = _raise(cleanup, theirs, "Urgent call", "Theirs")["name"]
	# A Task made in the desk with no Sales Person behind it is nobody's Request.
	desk = frappe.get_doc({"doctype": TASK, "subject": "Desk task " + uuid.uuid4().hex[:6]}).insert()
	cleanup.add(TASK, desk.name)

	rows = _as(mine, sales_person.tasks)["requests"]
	names = [r["name"] for r in rows]
	assert names.index(second) < names.index(first), names
	assert their not in names and desk.name not in names
	owner = sales_person.current_sales_person(mine)
	assert all(frappe.db.get_value(TASK, n, sales_person.RAISED_BY) == owner for n in names)
	assert their in [r["name"] for r in _as(theirs, sales_person.tasks)["requests"]]


def test_tasks_shows_open_in_progress_and_complete(cleanup):
	from nhk.api import sales_person

	user = _sales_users(1)[0]
	order = _submit(cleanup, user)
	shown = {}
	for status, expected in (("Open", "Open"), ("Working", "In Progress"), ("Completed", "Complete"),
			("Overdue", "Open"), ("Pending Review", "In Progress"), ("Cancelled", "Cancelled")):
		name = _raise(cleanup, user, "Call for order", "Status " + status, sales_order=order)["name"]
		frappe.db.set_value(TASK, name, "status", status, update_modified=False)
		shown[name] = (status, expected)

	rows = {r["name"]: r for r in _as(user, sales_person.tasks)["requests"]}
	for name, (status, expected) in shown.items():
		assert rows[name]["status"] == expected, (status, rows[name])
		assert rows[name]["customer_name"] == frappe.db.get_value("Sales Order", order, "customer_name")


def test_order_details_list_the_requests_raised_on_that_order(cleanup):
	from nhk.api import sales_person

	user = _sales_users(1)[0]
	order, other = _submit(cleanup, user), _submit(cleanup, user)
	on_order = _raise(cleanup, user, "Visit for order", "Visit", sales_order=order)["name"]
	_raise(cleanup, user, "Call for order", "Other order", sales_order=other)
	_raise(cleanup, user, "Urgent call", "No order")
	frappe.db.set_value(TASK, on_order, "status", "Working", update_modified=False)

	requests = _as(user, sales_person.order, order)["requests"]
	assert [(r["name"], r["status"]) for r in requests] == [(on_order, "In Progress")], requests


if __name__ == "__main__":
	import harness
	raise SystemExit(harness.run(sys.modules[__name__]))
