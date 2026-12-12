"""The Office home's four cards and every Sales Person's revenue (V3 ticket 14; spec: Office tab additions, Revenue).

`nhk.api.ops.home_cards` gives the four counts the Office tab shows on top: the open
Requests with how many are urgent calls, the Pickups waiting for a Technician, the
draft Sales Orders waiting for Operations, and this month's revenue across every
Sales Person. Each count is the length of the list its card opens, read through the
same endpoint (`requests`, `pickups` "To Assign", `draft_orders`, `revenue`), so a
card never promises rows its list does not have.

`nhk.api.ops.revenue(month)` is every Sales Person's row of the Sales Person Doctor
Monthly report for the month, and a total the API sums from those rows itself (owner,
ticket 12): the report's own "All" row appears only when it has more than one row.

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_office_home.py

Requests, Sales Orders and logins made here are deleted afterwards.
"""

import sys

import frappe
from frappe.utils import getdate

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from test_operations_queue import _operations, _refused, _sales_person_only, _two_sales_users
from test_order_form import _as, _submit
from test_requests import _raise
from test_revenue import FIGURES, FIXTURE_MONTH, MONTH, YEAR, _assert_figures_equal, _order, _report_rows, _six_kinds

from nhk.nhk.report.sales_person_doctor_monthly import sales_person_doctor_monthly as report


def _ops(user, name, *args, **kwargs):
	from nhk.api import ops

	return _as(user, getattr(ops, name), *args, **kwargs)


def _this_month():
	now = getdate()
	return "%s-%02d" % (now.year, now.month), now.year, now.month


# --------------------------------------------------------------------------
# the four cards
# --------------------------------------------------------------------------

def test_each_card_counts_the_list_it_opens(cleanup):
	admin = _operations(cleanup)
	cards = _ops(admin, "home_cards")

	queue = _ops(admin, "requests")
	assert cards["requests"] == {"open": len(queue), "urgent": len([r for r in queue if r["urgent"]])}, cards
	assert cards["pickups_to_assign"] == _ops(admin, "pickups", group="To Assign")["counts"]["To Assign"], cards
	assert cards["pickups_to_assign"] == _ops(admin, "attention")["pickups_to_assign"], cards
	assert cards["drafts"] == len(_ops(admin, "draft_orders")["rows"]), cards
	month, _year, _number = _this_month()
	revenue = _ops(admin, "revenue")
	assert cards["revenue"] == {"month": month, **revenue["total"]}, (cards["revenue"], revenue["total"])


def test_a_new_urgent_call_a_new_request_and_a_new_draft_move_their_cards_by_one(cleanup):
	user = _sales_person_only()
	admin = _operations(cleanup)
	before = _ops(admin, "home_cards")

	_raise(cleanup, user, "Urgent call", "Patient short of breath")
	_raise(cleanup, user, "Doctor visit", "Dr Rao wants a demo")
	_submit(cleanup, user)  # the order form makes a draft Sales Order

	after = _ops(admin, "home_cards")
	assert after["requests"]["open"] == before["requests"]["open"] + 2, (before, after)
	assert after["requests"]["urgent"] == before["requests"]["urgent"] + 1, (before, after)
	assert after["drafts"] == before["drafts"] + 1, (before, after)
	assert after["pickups_to_assign"] == before["pickups_to_assign"], (before, after)


# --------------------------------------------------------------------------
# the drafts behind their card
# --------------------------------------------------------------------------

def test_draft_orders_lists_every_draft_newest_first_with_its_sales_person_and_pcc_remarks(cleanup):
	from nhk.api.sales_person import current_sales_person

	user = _sales_person_only()
	admin = _operations(cleanup)
	older = _submit(cleanup, user, patient_name="Office Home Older")
	newer = _submit(cleanup, user, patient_name="Office Home Newer")
	frappe.db.set_value("Sales Order", newer, {"custom_pcc_remarks": "Call after 6 pm",
											   "custom_possible_duplicate": 1})
	submitted = _submit(cleanup, user)
	cleanup.restore("Sales Order", submitted, "docstatus")
	frappe.db.set_value("Sales Order", submitted, "docstatus", 1)

	rows = _ops(admin, "draft_orders")["rows"]
	names = [r["name"] for r in rows]
	assert submitted not in names, "a submitted order is not a draft"
	assert names.index(newer) < names.index(older), "newest first"
	total = frappe.db.count("Sales Order", {"docstatus": 0})
	assert len(rows) == total, (len(rows), total)
	row = rows[names.index(newer)]
	assert row["patient_name"] == "Office Home Newer", row
	assert row["sales_person"] == current_sales_person(user), row
	assert row["pcc_remarks"] == "Call after 6 pm" and row["possible_duplicate"] is True, row
	assert rows[names.index(older)]["possible_duplicate"] is False, rows[names.index(older)]


# --------------------------------------------------------------------------
# revenue for every Sales Person: the desk report's numbers
# --------------------------------------------------------------------------

def _total_of(rows):
	"""The month's total from the report's own All row, or its single row."""
	everyone = [r for r in rows if r["person"] == report.ALL]
	return everyone[0] if everyone else (rows[0] if rows else None)


def test_every_sales_persons_revenue_is_their_report_row_and_the_total_is_the_reports_all_row(cleanup):
	from nhk.api.sales_person import current_sales_person

	theirs, mine = _two_sales_users()
	admin = _operations(cleanup)
	_six_kinds(cleanup, mine)
	_order(cleanup, theirs, "Order", 50000, paid=20000)
	_order(cleanup, mine, "Order", 700, sales_person=None)  # an order naming no Sales Person

	result = _ops(admin, "revenue", FIXTURE_MONTH)
	assert result["month"] == FIXTURE_MONTH, result
	data = _report_rows(YEAR, MONTH, role=report.SALES_PERSON)
	by_person = {r["person"] or None: r for r in data if r["person"] != report.ALL}
	assert {r["sales_person"] for r in result["rows"]} == set(by_person), (result["rows"], list(by_person))
	for row in result["rows"]:
		_assert_figures_equal(row, by_person[row["sales_person"]])
	# Three rows or more, so the report has its All row: the API's own sum equals it.
	_assert_figures_equal(result["total"], _total_of(data))

	people = [r["sales_person"] for r in result["rows"]]
	assert current_sales_person(theirs) in people and current_sales_person(mine) in people, people
	# Highest total first, the orders naming nobody last.
	assert people[-1] is None and result["rows"][-1]["label"] == "No Sales Person", result["rows"][-1]
	named = [r["total_amount"] for r in result["rows"][:-1]]
	assert named == sorted(named, reverse=True), named


def test_with_one_sales_person_the_total_is_that_row(cleanup):
	from nhk.api.sales_person import current_sales_person

	user = _sales_person_only()
	admin = _operations(cleanup)
	empty = "2001-01"
	assert _report_rows(2001, 1, role=report.SALES_PERSON) == [], "2001-01 needs to have no orders"
	frappe.db.set_value("Sales Order", _order(cleanup, user, "Order", 1500, paid=500),
						"transaction_date", getdate("2001-01-15"))

	result = _ops(admin, "revenue", empty)
	(row,) = result["rows"]
	assert row["sales_person"] == current_sales_person(user), row
	(only,) = _report_rows(2001, 1, role=report.SALES_PERSON)  # the desk shows no All row here
	_assert_figures_equal(row, only)
	_assert_figures_equal(result["total"], only)


def test_a_month_with_no_orders_has_no_rows_and_a_zero_total(cleanup):
	admin = _operations(cleanup)
	result = _ops(admin, "revenue", "2000-03")
	assert result["rows"] == [], result
	assert all(result["total"][f] == 0 for f in FIGURES), result["total"]
	assert [k["count"] for k in result["total"]["kinds"]] == [0] * 6, result["total"]


def test_this_month_is_the_default_and_equals_the_report(cleanup):
	admin = _operations(cleanup)
	month, year, number = _this_month()
	result = _ops(admin, "revenue")
	assert result["month"] == month, result
	data = _report_rows(year, number, role=report.SALES_PERSON)
	assert len(result["rows"]) == len([r for r in data if r["person"] != report.ALL]), (result, data)
	if data:
		_assert_figures_equal(result["total"], _total_of(data))


# --------------------------------------------------------------------------
# NHK Admin only
# --------------------------------------------------------------------------

def test_only_nhk_admin_reads_the_cards_drafts_and_revenue(cleanup):
	from nhk.api.ops import NotOffice

	calls = ("home_cards", "draft_orders", "revenue")
	refused = [_sales_person_only(), "Administrator", "Guest"]
	refused += [_operations(cleanup, role) for role in ("Sales User", "Sales Manager", "Projects User")]
	for user in refused:
		for name in calls:
			_refused(lambda user=user, name=name: _ops(user, name), NotOffice)


def test_a_bad_month_is_refused(cleanup):
	admin = _operations(cleanup)
	for month in ("2025-13", "2025-2", "May", "2025-05-01"):
		_refused(lambda month=month: _ops(admin, "revenue", month), frappe.ValidationError, "Month must look like")


if __name__ == "__main__":
	import harness
	raise SystemExit(harness.run(sys.modules[__name__]))
