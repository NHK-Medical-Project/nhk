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
from urllib.parse import parse_qsl, urlsplit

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
	"""Every counter, counted now: the tests change orders, so they never read a cached count."""
	from nhk.api import operations_desk

	return {c["key"]: c for c in _as(user, operations_desk.counters, refresh=1)}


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


def test_the_technician_planner_shortcut_comes_first_under_the_heading(cleanup):
	"""V3 ticket 40 (the owner, 19 Dec: "it is important, we don't want it at the bottom"): the Technician Planner
	shortcut is the first thing under the Operations heading, above the counters, wide enough to read on a laptop.
	Draft Orders, NHK Technician and Devices to Check stay under Also. A migrate installs it so."""
	def blocks(content):
		return [(b["type"], b["data"].get("shortcut_name") or b["data"].get("custom_block_name")
			or re.sub(r"<[^>]+>", "", b["data"].get("text", ""))) for b in json.loads(content)]

	shipped = _shipped("Workspace")[WORKSPACE]
	assert blocks(shipped["content"]) == [
		("header", "Operations"), ("shortcut", "Technician Planner"),
		("custom_block", "Operations Orders"), ("custom_block", "Operations Tasks"),
		("header", "Also"), ("shortcut", "Draft Orders"), ("shortcut", "NHK Technician"),
		("shortcut", "Devices to Check"),
	], blocks(shipped["content"])
	planner = json.loads(shipped["content"])[1]
	assert planner["data"]["col"] >= 4, planner
	assert [s["label"] for s in sorted(shipped["shortcuts"], key=lambda s: s["idx"])] == [
		"Technician Planner", "Draft Orders", "NHK Technician", "Devices to Check"], shipped["shortcuts"]

	installed = frappe.get_doc("Workspace", WORKSPACE)
	assert blocks(installed.content) == blocks(shipped["content"]), "run bench migrate"


def test_the_blocks_call_whitelisted_server_functions_that_exist(cleanup):
	blocks = _shipped("Custom HTML Block")
	called = set()
	for block in BLOCKS:
		called |= set(re.findall(r"""["'](nhk\.api\.[\w.]+)["']""", blocks[block]["script"]))
	assert {"nhk.api.operations_desk.counters", "nhk.api.operations_desk.date_range", "nhk.api.request_queue.desk_tasks",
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
		stage_filter = f.read().split('fieldname: "stage"', 1)[1].split("fieldname:", 1)[0]
	options = re.findall(r'value: "(\w+)", label: __\("([^"]+)"\)', stage_filter)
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
# the order-date filter (V3 ticket 36)
# --------------------------------------------------------------------------

def _dated_counters(user, **dates):
	from nhk.api import operations_desk

	return {c["key"]: c for c in _as(user, operations_desk.counters, refresh=1, **dates)}


def _dated_stages_of(user, name, from_date=None, to_date=None):
	from nhk.api import operations_desk

	return {key for key in STAGE_KEYS if any(r["name"] == name for r in _as(
		user, operations_desk.orders, key, sales_order=name, from_date=from_date, to_date=to_date))}


def test_with_no_dates_every_counter_is_as_before(cleanup):
	"""No range, or an empty one, is ticket 21's counters exactly; every order ever made is the same numbers
	except Billed, no Technician, which then counts every order, not only the last 30 days'."""
	ops = _operations(cleanup)
	before = {k: c["count"] for k, c in _counters(ops).items()}
	for empty in ({"date_range": ""}, {"date_range": "", "from_date": "", "to_date": ""}, {"date_range": None}):
		counters = _dated_counters(ops, **empty)
		assert {k: c["count"] for k, c in counters.items()} == before, empty
		for key, counter in counters.items():
			assert counter["route"] == "/app/query-report/Operations%%20Orders?stage=%s" % key, counter["route"]
	assert "last 30 days" in _counters(ops)["no_technician"]["hint"]

	ever = {k: c["count"] for k, c in _dated_counters(ops, from_date="1900-01-01", to_date="2999-12-31").items()}
	assert {k: v for k, v in ever.items() if k != "no_technician"} == {
		k: v for k, v in before.items() if k != "no_technician"}, (ever, before)
	assert ever["no_technician"] >= before["no_technician"]


def test_a_date_range_narrows_every_counter_to_orders_dated_in_it(cleanup):
	ops = _operations(cleanup)
	user = _sales_users(1)[0]
	draft, billed = _submit(cleanup, user), _submit(cleanup, user)
	day = add_days(today(), -3)
	frappe.db.set_value("Sales Order", draft, "transaction_date", day, update_modified=False)
	_submitted(cleanup, billed, "Order", order_type="Sales", per_billed=0, transaction_date=day)

	assert _dated_stages_of(ops, draft, day, day) == {"draft"}
	assert _dated_stages_of(ops, billed, day, day) == {"not_delivered", "no_technician", "total_billed"}
	# Inclusive at both ends; either end may be left open.
	assert _dated_stages_of(ops, billed, day, None) == _dated_stages_of(ops, billed, None, day) == {
		"not_delivered", "no_technician", "total_billed"}
	for start, end in ((add_days(day, 1), today()), (add_days(day, -10), add_days(day, -1)), (add_days(day, 1), None),
			(None, add_days(day, -1))):
		assert _dated_stages_of(ops, draft, start, end) == set(), (start, end)
		assert _dated_stages_of(ops, billed, start, end) == set(), (start, end)

	one_day = _dated_counters(ops, from_date=day, to_date=day)
	assert one_day["draft"]["count"] >= 1 and one_day["total_billed"]["count"] >= 1
	assert one_day["total_billed"]["count"] == frappe.db.count("Sales Order", {"docstatus": 1, "transaction_date": day})
	assert one_day["draft"]["count"] == frappe.db.count("Sales Order", {"docstatus": 0, "transaction_date": day})


def test_with_a_range_each_counter_matches_its_report_and_opens_it_with_the_same_dates(cleanup):
	from nhk.api import operations_desk

	ops = _operations(cleanup)
	for asked in ({"date_range": "this_month"}, {"date_range": "last_90_days"},
			{"date_range": "custom", "from_date": add_days(today(), -45), "to_date": add_days(today(), -5)},
			{"from_date": add_days(today(), -400)}):
		dates = _as(ops, operations_desk.date_range, **asked)
		counters = _dated_counters(ops, **asked)
		assert list(counters) == STAGE_KEYS
		for key, counter in counters.items():
			route = "/app/query-report/Operations%%20Orders?stage=%s&date_range=%s" % (key, dates["date_range"])
			for field in ("from_date", "to_date"):
				if dates[field]:
					route += "&%s=%s" % (field, dates[field])
			assert counter["route"] == route, (counter["route"], route)
			# The report run with the filters the counter's link carries.
			linked = dict(parse_qsl(urlsplit(counter["route"]).query))
			rows = _report_rows(ops, **linked)
			assert counter["count"] == len(rows), (asked, key, counter["count"], len(rows))


def test_with_a_range_billed_no_technician_counts_the_range_not_the_last_30_days(cleanup):
	ops = _operations(cleanup)
	name = _submit(cleanup, _sales_users(1)[0])
	old = add_days(today(), -40)
	_submitted(cleanup, name, "Order", order_type="Sales", per_billed=0, transaction_date=old)

	assert "no_technician" not in _stages_of(ops, name)
	assert "no_technician" in _dated_stages_of(ops, name, add_days(old, -1), today())
	assert "no_technician" not in _dated_stages_of(ops, name, add_days(today(), -29), today())
	assert "no_technician" in _dated_stages_of(ops, name, None, old)
	counter = _dated_counters(ops, date_range="last_90_days")["no_technician"]
	assert "last 30 days" not in counter["hint"] and "chosen dates" in counter["hint"], counter


def test_with_a_range_pickups_due_are_still_due_back_this_month_or_overdue(cleanup):
	ops = _operations(cleanup)
	name = _submit(cleanup, _sales_users(1)[0])
	ordered = add_days(today(), -200)
	_submitted(cleanup, name, "Active", order_type="Rental", end_date=add_days(today(), -1), transaction_date=ordered)

	assert "pickups_due" in _dated_stages_of(ops, name, ordered, ordered)
	assert "pickups_due" not in _dated_stages_of(ops, name, add_days(ordered, 1), today())
	# Due back next year: not a pickup, whatever the range.
	frappe.db.set_value("Sales Order", name, "end_date", add_days(today(), 400), update_modified=False)
	assert "pickups_due" not in _dated_stages_of(ops, name, ordered, ordered)


def test_the_quick_ranges_are_frappes_with_last_n_days_ending_today(cleanup):
	from frappe.utils import (get_first_day, get_first_day_of_week, get_last_day, get_last_day_of_week,
		get_quarter_ending, get_quarter_start, get_year_ending, get_year_start, getdate)

	from nhk.api import operations_desk

	ops = _operations(cleanup)
	now = getdate(today())
	last_month = getdate(add_days(get_first_day(now), -1))
	last_quarter = getdate(add_days(get_quarter_start(now), -1))
	expected = {
		"today": (now, now),
		"yesterday": (add_days(now, -1),) * 2,
		"this_week": (get_first_day_of_week(now), get_last_day_of_week(now)),
		"last_week": (get_first_day_of_week(add_days(now, -7)), get_last_day_of_week(add_days(now, -7))),
		"this_month": (get_first_day(now), get_last_day(now)),
		"last_month": (get_first_day(last_month), last_month),
		"this_quarter": (get_quarter_start(now), get_quarter_ending(now)),
		"last_quarter": (get_quarter_start(last_quarter), last_quarter),
		"this_year": (get_year_start(now), get_year_ending(now)),
		"last_year": (get_year_start(add_days(get_year_start(now), -1)), add_days(get_year_start(now), -1)),
		"last_7_days": (add_days(now, -6), now),
		"last_30_days": (add_days(now, -29), now),
		"last_90_days": (add_days(now, -89), now),
	}
	assert [k for k, _label in operations_desk.RANGES] == list(expected)
	for key, (start, end) in expected.items():
		got = _as(ops, operations_desk.date_range, key)
		assert (got["date_range"], got["from_date"], got["to_date"]) == (
			key, str(getdate(start)), str(getdate(end))), (key, got)
		# A quick range is its own dates, whatever From and To say.
		assert _as(ops, operations_desk.date_range, key, "2001-01-01", "2001-01-02")["from_date"] == got["from_date"]


def test_the_range_is_shown_in_words(cleanup):
	from frappe.utils import getdate

	from nhk.api import operations_desk

	ops = _operations(cleanup)
	label = lambda *a: _as(ops, operations_desk.date_range, *a)["label"]  # noqa: E731
	now = getdate(today())
	day = lambda d: "%d %s" % (getdate(d).day, getdate(d).strftime("%b"))  # noqa: E731
	assert label() == label("") == "Order date: All dates"
	assert label("today") == "Order date: Today (%s)" % day(now)
	week = _as(ops, operations_desk.date_range, "this_week")
	assert label("this_week") == "Order date: This Week (%s - %s)" % (day(week["from_date"]), day(week["to_date"]))
	assert label("custom", "2025-12-01", "2026-01-10") == "Order date: 1 Dec 2025 - 10 Jan 2026"
	start = "%d-12-01" % now.year
	assert label("custom", start, start) == "Order date: 1 Dec"
	assert label(None, start, None) == "Order date: from 1 Dec"
	assert label("custom", None, start) == "Order date: up to 1 Dec"
	assert _as(ops, operations_desk.date_range, None, start)["date_range"] == "custom"
	# Another year is named.
	year = now.year - 1
	assert label("last_year") == "Order date: Last Year (1 Jan %d - 31 Dec %d)" % (year, year)
	assert label("custom", "%d-12-25" % year, "%d-01-05" % now.year) == "Order date: 25 Dec %d - 5 Jan %d" % (
		year, now.year)


def test_a_wrong_range_or_date_is_refused(cleanup):
	from nhk.api import operations_desk

	ops = _operations(cleanup)
	for fn in (operations_desk.counters, operations_desk.date_range):
		for args in (("forever",), ("custom", "18-12-2026"), ("custom", "October-01"), ("custom", "2026-02-30"),
				("custom", None, "soon"), ("custom", "2026-12-10", "2026-12-01")):
			try:
				_as(ops, fn, *args)
			except frappe.ValidationError:
				pass
			else:
				raise AssertionError("%s accepted %s" % (fn.__name__, args))
	for dates in ({"from_date": "2026-12-10", "to_date": "2026-12-01"}, {"from_date": "soon"},
			{"to_date": "October-01"}):
		try:
			_as(ops, operations_desk.orders, "draft", **dates)
		except frappe.ValidationError:
			pass
		else:
			raise AssertionError("orders accepted %s" % dates)
	assert _refused(_sales_person_only(), operations_desk.date_range, "today")


def test_the_reports_date_filters_offer_the_quick_ranges_in_order(cleanup):
	from nhk.api import operations_desk

	path = frappe.get_app_path("nhk", "nhk", "report", "operations_orders", "operations_orders.js")
	with open(path) as f:
		script = f.read()
	ranges = re.findall(r'value: "(\w*)", label: __\("([^"]+)"\)', script.split("const RANGES = [", 1)[1]
		.split("];", 1)[0])
	assert "options: RANGES," in script.split('fieldname: "date_range"', 1)[1].split("fieldname:", 1)[0]
	assert ranges == [("", "All dates"), *operations_desk.RANGES, ("custom", "Custom")], ranges
	for field in ("from_date", "to_date"):
		assert 'fieldname: "%s"' % field in script, field


def test_the_block_offers_the_quick_ranges_and_remembers_the_choice(cleanup):
	from nhk.api import operations_desk

	block = _shipped("Custom HTML Block")["Operations Orders"]
	ranges = re.findall(r'\["(\w*)", __\("([^"]+)"\)\]', block["script"])
	assert ranges == [("", "All dates"), *operations_desk.RANGES, ("custom", "Custom")], ranges
	assert "nhk.api.operations_desk.date_range" in block["script"]
	assert "localStorage" in block["script"]


# --------------------------------------------------------------------------
# loading fast (V3 ticket 39)
# --------------------------------------------------------------------------

#: Ticket 21's Sleep Studies rule as it was, to prove the new one finds the same orders.
_OLD_SLEEP_STUDY = """select so.name from `tabSales Order` so
	where so.docstatus = 1 and so.status not in %(finished)s
	and exists(select 1 from `tabSales Order Item` soi
		left join `tabItem Group` ig on ig.name = soi.item_group
		where soi.parenttype = 'Sales Order' and soi.parent = so.name
			and (soi.item_code = %(sleep_study_item)s
				or (ig.lft >= %(sleep_lft)s and ig.lft < %(sleep_rgt)s)))"""


def _old_sleep_studies():
	from nhk.api import operations_desk
	from nhk.nhk.report.sales_person_doctor_monthly.sales_person_doctor_monthly import (
		SLEEP_STUDY_GROUP,
		SLEEP_STUDY_SERVICE_ITEM,
	)

	sleep = frappe.db.get_value("Item Group", SLEEP_STUDY_GROUP, ["lft", "rgt"], as_dict=True)
	assert sleep, "this site has no Item Group %s" % SLEEP_STUDY_GROUP
	return set(frappe.db.sql_list(_OLD_SLEEP_STUDY, {"finished": operations_desk.FINISHED,
		"sleep_study_item": SLEEP_STUDY_SERVICE_ITEM, "sleep_lft": sleep.lft, "sleep_rgt": sleep.rgt}))


def _sleep_studies(user):
	from nhk.api import operations_desk

	return {r["name"] for r in _as(user, operations_desk.orders, "sleep_studies")}


def test_sleep_studies_are_the_same_orders_as_ticket_21s_rule(cleanup):
	"""By the service item, by the sleep study item group, or neither; and every real order on this site."""
	from nhk.nhk.report.sales_person_doctor_monthly.sales_person_doctor_monthly import (
		SLEEP_STUDY_GROUP,
		SLEEP_STUDY_SERVICE_ITEM,
	)

	ops = _operations(cleanup)
	user = _sales_users(1)[0]
	by_item, by_group, neither = (_submit(cleanup, user) for _ in range(3))
	for name in (by_item, by_group, neither):
		_submitted(cleanup, name, "Active", order_type="Rental", end_date=add_days(today(), 400))
	rows = {name: frappe.get_all("Sales Order Item", filters={"parent": name}, pluck="name", limit=1)[0]
		for name in (by_item, by_group, neither)}
	frappe.db.set_value("Sales Order Item", rows[by_item], "item_code", SLEEP_STUDY_SERVICE_ITEM,
		update_modified=False)
	frappe.db.set_value("Sales Order Item", rows[by_group], "item_group", SLEEP_STUDY_GROUP,
		update_modified=False)
	frappe.db.set_value("Sales Order Item", rows[neither], "item_group", "No Such Item Group",
		update_modified=False)

	old, new = _old_sleep_studies(), _sleep_studies(ops)
	assert {by_item, by_group} <= new and neither not in new, new & {by_item, by_group, neither}
	assert new == old, (sorted(old - new), sorted(new - old))
	assert _counters(ops)["sleep_studies"]["count"] == len(old)


def test_the_sleep_study_groups_are_the_group_and_every_group_under_it(cleanup):
	from frappe.utils.nestedset import get_descendants_of

	from nhk.api import operations_desk
	from nhk.nhk.report.sales_person_doctor_monthly.sales_person_doctor_monthly import SLEEP_STUDY_GROUP

	under = {SLEEP_STUDY_GROUP, *get_descendants_of("Item Group", SLEEP_STUDY_GROUP)}
	assert set(operations_desk.sleep_study_groups()) == under


def test_sleep_studies_gather_the_order_lines_once_not_per_order(cleanup):
	"""MariaDB's plan for the Sleep Studies count: the sleep study lines are gathered once, not looked up
	order by order through the lines' `parent` index (about 7 times the pages with every date)."""
	from nhk.api import operations_desk

	where, values = operations_desk._scope(operations_desk._stage("sleep_studies"), operations_desk._values(),
		operations_desk.order_dates())
	plan = frappe.db.sql("explain select count(*) from `tabSales Order` so where " + where, values,
		as_dict=True)
	lines = [p for p in plan if p["table"] == "soi"]
	assert lines, plan
	for line in lines:
		assert line["key"] != "parent", plan
		assert line["select_type"] not in ("PRIMARY", "DEPENDENT SUBQUERY"), plan


def test_one_counter_can_be_asked_alone(cleanup):
	from nhk.api import operations_desk

	ops = _operations(cleanup)
	every = _counters(ops)
	for key in STAGE_KEYS:
		alone = _as(ops, operations_desk.counters, stage=key, refresh=1)
		assert alone == [every[key]], (key, alone)
	try:
		_as(ops, operations_desk.counters, stage="everything")
	except frappe.ValidationError as exc:
		assert "everything" in str(exc), exc
	else:
		raise AssertionError("an unknown stage was counted")


def test_the_cards_come_with_the_dates_before_any_count(cleanup):
	"""`date_range` names the cards (label, hint, link), so the block shows them while the counts load."""
	from nhk.api import operations_desk

	ops = _operations(cleanup)
	for asked in ({}, {"date_range": "this_week"}, {"from_date": add_days(today(), -45), "to_date": today()}):
		cards = _as(ops, operations_desk.date_range, **asked)["stages"]
		counters = _dated_counters(ops, **asked)
		assert [c["key"] for c in cards] == STAGE_KEYS
		for card in cards:
			assert "count" not in card, card
			assert card == {k: v for k, v in counters[card["key"]].items() if k != "count"}, (card, asked)


def test_counts_are_kept_for_60_seconds_and_refresh_counts_again(cleanup):
	from nhk.api import operations_desk

	assert operations_desk.CACHE_SECONDS == 60
	ops = _operations(cleanup)
	day = add_days(today(), -2)
	counted = _counters(ops)["draft"]["count"]
	dated = _dated_counters(ops, from_date=day, to_date=day)["draft"]["count"]
	name = _submit(cleanup, _sales_users(1)[0])
	frappe.db.set_value("Sales Order", name, "transaction_date", day, update_modified=False)

	# Kept, by stage and by dates: the new draft is not counted yet.
	assert _as(ops, operations_desk.counters, stage="draft")[0]["count"] == counted
	assert _as(ops, operations_desk.counters, stage="draft", from_date=day, to_date=day)[0]["count"] == dated
	assert _as(ops, operations_desk.counters, stage="draft", date_range="custom", from_date=day,
		to_date=day)[0]["count"] == dated
	# Refresh counts again, and keeps the new count.
	assert _as(ops, operations_desk.counters, stage="draft", refresh=1)[0]["count"] == counted + 1
	assert _as(ops, operations_desk.counters, stage="draft")[0]["count"] == counted + 1
	assert _as(ops, operations_desk.counters, from_date=day, to_date=day, refresh=1)[0]["count"] == dated + 1

	key = operations_desk._cache_key(operations_desk._stage("draft"), operations_desk.order_dates())
	ttl = frappe.cache.ttl(frappe.cache.make_key(key))
	assert 0 < ttl <= 60, ttl


def test_the_block_shows_the_cards_first_and_counts_each_on_its_own(cleanup):
	block = _shipped("Custom HTML Block")["Operations Orders"]["script"]
	# One call per counter, each filling its own card; Refresh asks for fresh counts.
	assert "nhk.api.operations_desk.counters" in block and "args: { ...args, stage, refresh" in block, block
	assert "refresh" in block
	assert ".stages" in block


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
