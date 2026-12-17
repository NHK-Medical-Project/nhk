"""Operations' workspace in the desk (V3 ticket 21): the order counters, the tasks column, and Hospital Name on
the Sales Order.

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_operations_workspace.py

Needs `bench migrate` (the Hospital Name field and the Operations Orders report). Every Sales Order, Task and
User made here is deleted afterwards. The fixture tests sync only this ticket's fixture records, as a migrate
would; run them only on a test site.
"""

import json
import os
import re
import sys

import frappe
from frappe.utils import add_days, today

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from test_operations_queue import _desk_task, _no_assignment_notices, _operations, _sales_person_only
from test_order_form import _as, _sales_users, _submit
from test_reminders import _remind
from test_requests import _raise

from nhk.api.sales_order_lock import OPERATIONS_ROLES

WORKSPACE = "Operations"
BLOCKS = ("Operations Orders", "Operations Tasks")
REPORT = "Operations Orders"
HOSPITAL = "custom_referrer_hospital"
FIXTURES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures")

#: The counters, in the order the client listed them (12 Dec demo, item 6).
STAGE_KEYS = ["draft", "not_delivered", "no_technician", "active", "pickups_due", "sleep_studies", "total_billed"]


def _shipped(doctype):
	with open(os.path.join(FIXTURES, frappe.scrub(doctype) + ".json")) as f:
		return {d["name"]: d for d in json.load(f)}


def _counters(user):
	from nhk.api import operations_desk

	return {c["key"]: c for c in _as(user, operations_desk.counters)}


def _report_rows(user, **filters):
	"""The Operations Orders report's rows, as the desk runs it for `user`."""
	from frappe.desk.query_report import run

	result = _as(user, run, REPORT, filters=filters)
	return result["result"]


def _stages_of(user, name):
	"""The counters' stages that list order `name`, read through the report narrowed to that order."""
	from nhk.api import operations_desk

	return {key for key in STAGE_KEYS
		if any(r["name"] == name for r in _as(user, operations_desk.orders, key, sales_order=name))}


def _submitted(cleanup, name, status, **values):
	"""Make the test's draft a submitted order in `status`, as the desk would have left it. The clean-up makes
	it a draft again before deleting it."""
	cleanup.restore("Sales Order", name, "docstatus")
	frappe.db.set_value("Sales Order", name, {"docstatus": 1, "status": status, **values}, update_modified=False)
	frappe.db.commit()


def _refused(user, fn, *args):
	try:
		_as(user, fn, *args)
	except frappe.PermissionError:
		return True
	return False


# --------------------------------------------------------------------------
# the workspace, shipped as fixtures
# --------------------------------------------------------------------------

def test_the_app_ships_the_operations_workspace_with_its_two_blocks(cleanup):
	fixtures = {f["dt"]: f.get("filters") for f in frappe.get_hooks("fixtures", app_name="nhk")}
	assert WORKSPACE in fixtures["Workspace"][0][2], fixtures["Workspace"]
	for block in BLOCKS:
		assert block in fixtures["Custom HTML Block"][0][2], fixtures["Custom HTML Block"]
		assert block in _shipped("Custom HTML Block"), block

	workspace = _shipped("Workspace")[WORKSPACE]
	content = json.loads(workspace["content"])
	assert [b["data"]["custom_block_name"] for b in content if b["type"] == "custom_block"] == list(BLOCKS)
	assert [r["custom_block_name"] for r in workspace["custom_blocks"]] == list(BLOCKS)
	assert sorted(r["role"] for r in workspace["roles"]) == sorted(OPERATIONS_ROLES), workspace["roles"]
	assert workspace["public"] == 1 and not workspace["is_hidden"]


def test_the_blocks_call_whitelisted_server_functions_that_exist(cleanup):
	blocks = _shipped("Custom HTML Block")
	called = set()
	for block in BLOCKS:
		called |= set(re.findall(r"""["'](nhk\.api\.[\w.]+)["']""", blocks[block]["script"]))
	assert {"nhk.api.operations_desk.counters", "nhk.api.request_queue.desk_tasks",
		"nhk.api.request_queue.take", "nhk.api.request_queue.complete"} <= called, called
	for path in called:
		fn = frappe.get_attr(path)
		assert fn in frappe.whitelisted, path


def test_a_migrate_installs_the_workspace_blocks_and_report(cleanup):
	assert frappe.db.exists("Workspace", WORKSPACE)
	for block in BLOCKS:
		assert frappe.db.exists("Custom HTML Block", block), block
	report = frappe.get_doc("Report", REPORT)
	assert (report.ref_doctype, report.report_type, report.is_standard, report.module) == (
		"Sales Order", "Script Report", "Yes", "nhk"), report.as_dict()
	assert sorted(r.role for r in report.roles) == sorted(OPERATIONS_ROLES), report.roles


# --------------------------------------------------------------------------
# the order counters
# --------------------------------------------------------------------------

def test_the_counters_come_in_the_clients_order_and_each_matches_its_report(cleanup):
	ops = _operations(cleanup)
	counters = _counters(ops)
	assert list(counters) == STAGE_KEYS, list(counters)
	for key, counter in counters.items():
		assert counter["label"] and counter["hint"], counter
		rows = _report_rows(ops, stage=key)
		assert counter["count"] == len(rows), (key, counter["count"], len(rows))
		assert counter["route"] == "/app/query-report/Operations%%20Orders?stage=%s" % key, counter["route"]


def test_the_reports_stage_filter_offers_the_counters_stages_in_order(cleanup):
	from nhk.api import operations_desk

	path = frappe.get_app_path("nhk", "nhk", "report", "operations_orders", "operations_orders.js")
	with open(path) as f:
		options = re.findall(r'value: "(\w+)", label: __\("([^"]+)"\)', f.read())
	assert options == [(s.key, s.label) for s in operations_desk.STAGES], options


def test_a_draft_counts_under_draft_orders_only(cleanup):
	ops = _operations(cleanup)
	before = _counters(ops)["draft"]["count"]
	name = _submit(cleanup, _sales_users(1)[0])

	assert _counters(ops)["draft"]["count"] == before + 1
	assert _stages_of(ops, name) == {"draft"}


def test_a_billed_sales_order_with_no_technician_is_waiting_for_one(cleanup):
	ops = _operations(cleanup)
	name = _submit(cleanup, _sales_users(1)[0])
	_submitted(cleanup, name, "Order", order_type="Sales", per_billed=0)

	assert _stages_of(ops, name) == {"not_delivered", "no_technician", "total_billed"}

	frappe.db.set_value("Sales Order", name, "status", "Technician Assigned", update_modified=False)
	assert _stages_of(ops, name) == {"not_delivered", "total_billed"}


def test_billed_no_technician_counts_only_orders_dated_in_the_last_30_days(cleanup):
	"""Owner, 2026-12-15: by the order's transaction date, the last 30 days with today included."""
	from nhk.api import operations_desk

	assert operations_desk.NO_TECHNICIAN_DAYS == 30
	ops = _operations(cleanup)
	user = _sales_users(1)[0]
	first_day, day_before = _submit(cleanup, user), _submit(cleanup, user)
	_submitted(cleanup, first_day, "Order", order_type="Sales", per_billed=0, transaction_date=add_days(today(), -29))
	_submitted(cleanup, day_before, "Order", order_type="Sales", per_billed=0, transaction_date=add_days(today(), -30))

	assert _stages_of(ops, first_day) == {"not_delivered", "no_technician", "total_billed"}
	# Older: still billed and not delivered, but not in this counter.
	assert _stages_of(ops, day_before) == {"not_delivered", "total_billed"}
	counter = _counters(ops)["no_technician"]
	assert "last 30 days" in counter["hint"], counter


def test_a_billed_rental_waits_for_a_technician_until_its_delivery_is_given_out(cleanup):
	ops = _operations(cleanup)
	name = _submit(cleanup, _sales_users(1)[0])
	for status in ("Pending", "Approved", "Rental Device Assigned"):
		_submitted(cleanup, name, status, order_type="Rental")
		assert _stages_of(ops, name) == {"not_delivered", "no_technician", "total_billed"}, status

	for status in ("Ready for Delivery", "DISPATCHED"):
		frappe.db.set_value("Sales Order", name, "status", status, update_modified=False)
		assert _stages_of(ops, name) == {"not_delivered", "total_billed"}, status


def test_a_rental_ready_for_pickup_had_its_technician(cleanup):
	ops = _operations(cleanup)
	name = _submit(cleanup, _sales_users(1)[0])
	_submitted(cleanup, name, "Ready for Pickup", order_type="Rental", end_date=add_days(today(), -1))
	assert _stages_of(ops, name) == {"active", "pickups_due", "total_billed"}


def test_a_delivered_order_waiting_to_be_billed_is_not_undelivered(cleanup):
	ops = _operations(cleanup)
	name = _submit(cleanup, _sales_users(1)[0])
	_submitted(cleanup, name, "To Bill", order_type="Sales")
	assert _stages_of(ops, name) == {"total_billed"}


def test_an_active_rental_due_back_is_active_and_a_pickup_due(cleanup):
	ops = _operations(cleanup)
	name = _submit(cleanup, _sales_users(1)[0])
	_submitted(cleanup, name, "Active", order_type="Rental", end_date=add_days(today(), -1))
	assert _stages_of(ops, name) == {"active", "pickups_due", "total_billed"}

	# Due back next year: active, not yet a pickup.
	frappe.db.set_value("Sales Order", name, "end_date", add_days(today(), 400), update_modified=False)
	assert _stages_of(ops, name) == {"active", "total_billed"}


def test_a_finished_order_counts_only_in_the_total(cleanup):
	ops = _operations(cleanup)
	name = _submit(cleanup, _sales_users(1)[0])
	# Submitted to Office and RENEWED end a rental (`nhk.api.renewal_cancel.CLOSED`).
	for status in ("Submitted to Office", "RENEWED", "Rental SO Completed", "Completed", "Closed"):
		_submitted(cleanup, name, status, order_type="Rental", end_date=add_days(today(), -1))
		assert _stages_of(ops, name) == {"total_billed"}, status


def test_a_billed_sleep_study_in_progress_counts_as_a_sleep_study(cleanup):
	from nhk.nhk.report.sales_person_doctor_monthly.sales_person_doctor_monthly import SLEEP_STUDY_SERVICE_ITEM

	ops = _operations(cleanup)
	name = _submit(cleanup, _sales_users(1)[0])
	_submitted(cleanup, name, "Active", order_type="Rental", end_date=add_days(today(), 400))
	assert "sleep_studies" not in _stages_of(ops, name)

	row = frappe.get_all("Sales Order Item", filters={"parent": name}, pluck="name", limit=1)[0]
	frappe.db.set_value("Sales Order Item", row, "item_code", SLEEP_STUDY_SERVICE_ITEM, update_modified=False)
	assert _stages_of(ops, name) == {"active", "sleep_studies", "total_billed"}

	for status in ("Submitted to Office", "Sales Completed", "SO Completed"):
		frappe.db.set_value("Sales Order", name, "status", status, update_modified=False)
		assert _stages_of(ops, name) == {"total_billed"}, status


def test_the_report_shows_referral_doctor_and_hospital_and_filters_by_them(cleanup):
	ops = _operations(cleanup)
	referrer = frappe.db.get_value("Referrer", {"hospital": ("is", "set"), "doctor_name": ("is", "set")},
		["name", "doctor_name", "hospital"], as_dict=True)
	name = _submit(cleanup, _sales_users(1)[0])
	frappe.db.set_value("Sales Order", name, {"custom_referrer": referrer.name,
		"custom_referrer_name": referrer.doctor_name, HOSPITAL: referrer.hospital}, update_modified=False)

	from frappe.desk.query_report import run

	result = _as(ops, run, REPORT, filters={"stage": "draft"})
	fields = [c["fieldname"] for c in result["columns"]]
	assert fields == ["name", "customer_name", "customer_mobile_no", "status", "order_type", "end_date",
		"payment_status", "custom_referrer", "custom_referrer_name", HOSPITAL], fields
	labels = {c["fieldname"]: c["label"] for c in result["columns"]}
	assert (labels["custom_referrer"], labels["custom_referrer_name"], labels[HOSPITAL]) == (
		"Referral ID", "Doctor Name", "Hospital Name"), labels

	for filters in ({"referrer": referrer.name}, {"doctor_name": referrer.doctor_name},
			{"hospital": referrer.hospital}):
		rows = _report_rows(ops, stage="draft", **filters)
		assert name in [r["name"] for r in rows], filters
		row = next(r for r in rows if r["name"] == name)
		assert (row["custom_referrer"], row["custom_referrer_name"], row[HOSPITAL]) == (
			referrer.name, referrer.doctor_name, referrer.hospital), row
	assert name not in [r["name"] for r in _report_rows(ops, stage="draft", hospital="No such hospital")]


def test_the_counters_and_the_report_are_for_operations_only(cleanup):
	from nhk.api import operations_desk

	sales_person = _sales_person_only()
	assert _refused(sales_person, operations_desk.counters)
	assert _refused(sales_person, operations_desk.orders, "draft")
	from frappe.desk.query_report import run

	assert _refused(sales_person, run, REPORT)
	for role in OPERATIONS_ROLES:
		assert len(_counters(_operations(cleanup, role))) == len(STAGE_KEYS), role


def test_an_unknown_stage_is_refused(cleanup):
	from nhk.api import operations_desk

	ops = _operations(cleanup)
	try:
		_as(ops, operations_desk.orders, "everything")
	except frappe.ValidationError as exc:
		assert "everything" in str(exc), exc
	else:
		raise AssertionError("an unknown stage listed orders")


# --------------------------------------------------------------------------
# the tasks column
# --------------------------------------------------------------------------

def _desk_tasks(user):
	from nhk.api import request_queue

	return _as(user, request_queue.desk_tasks)


def test_the_tasks_column_lists_requests_and_open_tasks_oldest_first_without_reminders(cleanup):
	user = _sales_users(1)[0]
	ops = _operations(cleanup)
	order = _submit(cleanup, user)
	urgent = _raise(cleanup, user, "Urgent call", "Ring the patient")["name"]
	visit = _raise(cleanup, user, "Visit for order", "Visit please", sales_order=order)["name"]
	task = _desk_task(cleanup, "Send the doctor's letter", custom_sales_order=order)
	done = _desk_task(cleanup, "Already done", status="Completed")
	reminder = _remind(cleanup, user)["name"]

	page = _desk_tasks(ops)
	rows = {r["name"]: r for r in page["rows"]}
	assert {urgent, visit, task} <= set(rows), set(rows)
	assert done not in rows and reminder not in rows
	names = [r["name"] for r in page["rows"]]
	assert names.index(urgent) < names.index(visit) < names.index(task), names
	created = [r["creation"] for r in page["rows"]]
	assert created == sorted(created)

	assert rows[urgent]["urgent"] and not rows[visit]["urgent"] and not rows[task]["urgent"]
	assert (rows[visit]["request_type"], rows[task]["request_type"]) == ("Visit for order", None)
	assert rows[urgent]["actions"] == ["take", "complete"] and rows[task]["actions"] == []
	assert rows[visit]["sales_order"] == order == rows[task]["sales_order"]
	types = {t["name"]: t["urgent"] for t in page["request_types"]}
	assert types.get("Urgent call") is True and types.get("Visit for order") is False, types


def test_the_tasks_column_shows_who_has_taken_a_request(cleanup):
	from nhk.api import request_queue

	user = _sales_users(1)[0]
	ops = _operations(cleanup)
	name = _raise(cleanup, user, "Call for order", "Call back", sales_order=_submit(cleanup, user))["name"]
	with _no_assignment_notices():
		_as(ops, request_queue.take, name)

	row = next(r for r in _desk_tasks(ops)["rows"] if r["name"] == name)
	assert (row["task_status"], row["taken_by"], row["actions"]) == ("Working", ops, ["complete"]), row


def test_the_tasks_column_is_for_operations_only(cleanup):
	from nhk.api import request_queue

	assert _refused(_sales_person_only(), request_queue.desk_tasks)


# --------------------------------------------------------------------------
# Hospital Name on the Sales Order
# --------------------------------------------------------------------------

def test_hospital_name_is_the_referrers_linked_hospital_read_only_and_a_standard_filter(cleanup):
	meta = frappe.get_meta("Sales Order")
	field = meta.get_field(HOSPITAL)
	assert (field.label, field.fieldtype, field.options, field.fetch_from) == (
		"Hospital Name", "Link", "Hospital", "custom_referrer.hospital"), field.as_dict()
	assert field.read_only and not field.hidden and field.in_standard_filter, field.as_dict()
	for fieldname in ("custom_referrer", "custom_referrer_name"):
		assert meta.get_field(fieldname).in_standard_filter, fieldname
	# Next to the doctor on the form.
	order = [f.fieldname for f in meta.fields]
	assert order.index(HOSPITAL) == order.index("custom_referrer_name") + 1, order[order.index("custom_referrer"):][:4]
	# The free-text field on the Referrer stays.
	assert frappe.get_meta("Referrer").get_field("hospital_name").fieldtype == "Data"


def test_a_draft_takes_its_hospital_name_from_its_referrer(cleanup):
	referrer = frappe.db.get_value("Referrer", {"hospital": ("is", "set")}, ["name", "hospital"], as_dict=True)
	name = _submit(cleanup, _sales_users(1)[0])
	doc = frappe.get_doc("Sales Order", name)
	doc.custom_referrer = referrer.name
	doc.set(HOSPITAL, None)
	doc.save(ignore_permissions=True)

	assert frappe.db.get_value("Sales Order", name, HOSPITAL) == referrer.hospital


def test_the_patch_fills_hospital_name_on_orders_that_have_none(cleanup):
	from nhk.patches.v3_0 import fill_order_hospital_name

	referrer = frappe.db.get_value("Referrer", {"hospital": ("is", "set")}, ["name", "hospital"], as_dict=True)
	other = frappe.db.get_value("Hospital", {"name": ("!=", referrer.hospital)})
	user = _sales_users(1)[0]
	empty, kept, none = _submit(cleanup, user), _submit(cleanup, user), _submit(cleanup, user)
	frappe.db.set_value("Sales Order", empty, {"custom_referrer": referrer.name, HOSPITAL: None},
		update_modified=False)
	# An order that recorded another hospital when it was made keeps it.
	frappe.db.set_value("Sales Order", kept, {"custom_referrer": referrer.name, HOSPITAL: other},
		update_modified=False)
	frappe.db.set_value("Sales Order", none, {"custom_referrer": None, HOSPITAL: None}, update_modified=False)
	modified = {n: frappe.db.get_value("Sales Order", n, "modified") for n in (empty, kept, none)}
	# The site's own orders the patch would fill are emptied again afterwards (the migrate already filled them).
	for site_order in frappe.db.sql("""select so.name from `tabSales Order` so join `tabReferrer` r
			on r.name = so.custom_referrer where ifnull(so.custom_referrer_hospital, '') = ''
			and ifnull(r.hospital, '') != '' and so.name not in %(mine)s""", {"mine": (empty, kept, none)},
			pluck=True):
		cleanup.restore("Sales Order", site_order, HOSPITAL)

	fill_order_hospital_name.execute()

	got = {n: frappe.db.get_value("Sales Order", n, [HOSPITAL, "modified"]) for n in (empty, kept, none)}
	assert got[empty] == (referrer.hospital, modified[empty]), got[empty]
	assert got[kept] == (other, modified[kept]), got[kept]
	assert got[none] == (None, modified[none]), got[none]
	assert "nhk.patches.v3_0.fill_order_hospital_name" in frappe.get_file_items(
		frappe.get_app_path("nhk", "patches.txt"))


if __name__ == "__main__":
	import harness

	raise SystemExit(harness.run(sys.modules[__name__]))
