"""The Sales Person's revenue card (V3 ticket 12; spec: Revenue card, Revenue).

`nhk.api.sales_person.revenue` gives the caller's month: count and amount of
Order, Rental, Sleep Study, Service, Visit and Renewal, the total, paid and
unpaid, and no commission. The figures must be the Sales Person Doctor Monthly
report's own row for the same Sales Person and month, so the tests compare the
two, and check that what a test adds moves the figures as the report counts it.

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_revenue.py

The Sales Orders are made through the public order form, then put in the month
and shape each test needs the way the desk would have left them; the clean-up
makes them drafts again and deletes them. Sales Person logins are the site's own.
"""

import inspect
import sys

import frappe
from frappe.utils import getdate

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from test_operations_queue import _operations, _refused, _sales_person_only, _two_sales_users
from test_order_form import _as, _submit

from nhk.nhk.report.sales_person_doctor_monthly import sales_person_doctor_monthly as report

#: A month in the past for the fixtures, so they do not disturb this month's figures on the phone.
YEAR, MONTH = 2025, 2
FIXTURE_MONTH = "%s-%02d" % (YEAR, MONTH)
KINDS = ("Order", "Rental", "Sleep Study", "Service", "Visit", "Renewal")
FIGURES = ("total_count", "total_amount", "paid", "unpaid")


def _revenue(user, month=None):
	from nhk.api import sales_person

	return _as(user, sales_person.revenue, month)


def _this_month():
	now = getdate()
	return now.year, now.month


def _report_rows(year, month, **filters):
	"""The desk report's Sales Person rows for a month, as the desk asks for them."""
	_columns, data = report.execute({"month": report.MONTHS[month - 1], "year": year, **filters})
	return [r for r in data if r["role_key"] == report.SALES_PERSON]


def _as_report_row(card):
	"""The card's figures under the report's column names."""
	row = {f: card[f] for f in FIGURES}
	for kind in card["kinds"]:
		row["%s_count" % kind["key"]] = kind["count"]
		row["%s_amount" % kind["key"]] = kind["amount"]
	return row


def _assert_figures_equal(card, row):
	"""Every figure on the card is the report row's, kind by kind, in the report's order."""
	mine = _as_report_row(card)
	assert mine == {k: row[k] for k in mine}, (mine, row)
	assert [k["kind"] for k in card["kinds"]] == list(KINDS), card["kinds"]


def _assert_same_as_report(card, sales_person, year=YEAR, month=MONTH):
	(row,) = _report_rows(year, month, sales_person=sales_person)
	_assert_figures_equal(card, row)


def _order(cleanup, user, kind, amount, paid=0, day=10, docstatus=1, renews=None, **fields):
	"""A Sales Order of `user`'s in the fixture month, shaped as the report sees `kind`."""
	name = _submit(cleanup, user)
	order_type = {"Order": "Sales", "Rental": "Rental"}.get(kind, "Service")
	cleanup.restore("Sales Order", name, "docstatus")
	frappe.db.set_value("Sales Order", name, {
		"docstatus": docstatus, "transaction_date": getdate("%s-%02d" % (FIXTURE_MONTH, day)),
		"order_type": order_type, "rounded_total": amount, "grand_total": amount, "advance_paid": paid,
		"previous_order_id": renews, **fields,
	}, update_modified=False)
	item = {"Sleep Study": report.SLEEP_STUDY_SERVICE_ITEM, "Visit": report.VISIT_ITEM}.get(kind)
	if item:
		frappe.db.sql("update `tabSales Order Item` set item_code = %s where parent = %s", (item, name))
	return name


def _six_kinds(cleanup, user):
	"""One order of each kind, then the figures they add up to."""
	first = _order(cleanup, user, "Order", 1000, paid=1000)
	# A Rental's security deposit is never in its amount.
	_order(cleanup, user, "Rental", 2500, paid=500, total_rental_amount=7500, security_deposit="5000")
	_order(cleanup, user, "Sleep Study", 4000, paid=4000)
	_order(cleanup, user, "Service", 1200)
	_order(cleanup, user, "Visit", 300, paid=300)
	_order(cleanup, user, "Renewal", 2000, paid=2500, renews=first)  # paid is capped at the amount
	return {
		"order": (1, 1000), "rental": (1, 2500), "sleep_study": (1, 4000), "service": (1, 1200),
		"visit": (1, 300), "renewal": (1, 2000),
		"total_count": 6, "total_amount": 11000, "paid": 1000 + 500 + 4000 + 300 + 2000, "unpaid": 2000 + 1200,
	}


# --------------------------------------------------------------------------
# the same numbers as the desk report
# --------------------------------------------------------------------------

def test_the_card_equals_the_reports_row_for_six_kinds_with_counts_amounts_total_paid_and_unpaid(cleanup):
	from nhk.api.sales_person import current_sales_person

	user = _sales_person_only()
	sales_person = current_sales_person(user)
	before = _revenue(user, FIXTURE_MONTH)
	_assert_same_as_report(before, sales_person)

	added = _six_kinds(cleanup, user)
	# Neither a draft nor a cancelled order counts, nor one of the next month.
	_order(cleanup, user, "Order", 999, docstatus=0)
	_order(cleanup, user, "Order", 999, docstatus=2)
	nxt = _order(cleanup, user, "Order", 999)
	frappe.db.set_value("Sales Order", nxt, "transaction_date", getdate("%s-%02d-01" % (YEAR, MONTH + 1)))

	after = _revenue(user, FIXTURE_MONTH)
	_assert_same_as_report(after, sales_person)
	assert after["month"] == FIXTURE_MONTH, after
	for b, a in zip(before["kinds"], after["kinds"], strict=True):
		assert (a["count"] - b["count"], a["amount"] - b["amount"]) == added[a["key"]], (a, b)
	for f in FIGURES:
		assert after[f] - before[f] == added[f], (f, before[f], after[f])
	assert not [k for k in after if "commission" in k], list(after)


def test_this_month_is_the_default_and_equals_the_report_on_the_sites_own_orders(cleanup):
	from nhk.api.sales_person import current_sales_person

	user = _sales_person_only()
	card = _revenue(user)
	year, month = _this_month()
	assert card["month"] == "%s-%02d" % (year, month), card
	_assert_same_as_report(card, current_sales_person(user), year, month)


def test_every_sales_persons_card_this_month_equals_their_report_row(cleanup):
	"""For each login that is one Sales Person: their card is their own row of the report, filtered or not."""
	from nhk.api.sales_person import sales_person_of

	year, month = _this_month()
	listed = {r["person"]: r for r in _report_rows(year, month, role=report.SALES_PERSON)}
	checked = 0
	for user in frappe.get_all("User", filters={"enabled": 1}, pluck="name"):
		sales_person = sales_person_of(user)
		if not sales_person:
			continue
		card = _revenue(user)
		_assert_same_as_report(card, sales_person, year, month)
		if sales_person in listed:
			_assert_figures_equal(card, listed[sales_person])
		checked += 1
	assert checked, "the site has no Sales Person logins"


# --------------------------------------------------------------------------
# a Sales Person sees only their own
# --------------------------------------------------------------------------

def test_a_sales_person_gets_only_their_own_figures(cleanup):
	from nhk.api import sales_person

	theirs, user = _two_sales_users()
	mine_before = _revenue(user, FIXTURE_MONTH)
	theirs_before = _revenue(theirs, FIXTURE_MONTH)

	_order(cleanup, theirs, "Order", 5000, paid=5000)

	assert _revenue(user, FIXTURE_MONTH) == mine_before
	theirs_after = _revenue(theirs, FIXTURE_MONTH)
	assert theirs_after["total_count"] == theirs_before["total_count"] + 1, (theirs_before, theirs_after)
	# There is no way to name another Sales Person: the API reads the caller's.
	assert set(inspect.signature(sales_person.revenue).parameters) == {"month"}


def test_revenue_refuses_a_caller_who_is_not_a_sales_person_and_a_bad_month(cleanup):
	from nhk.api import sales_person

	ops = _operations(cleanup)
	for caller in ("Guest", "Administrator", ops):
		_refused(lambda caller=caller: _revenue(caller), sales_person.NotASalesPerson)

	user = _sales_person_only()
	for month in ("2025-13", "2025-00", "2025-2", "May", "2025-05-01", "05-2025"):
		_refused(lambda month=month: _revenue(user, month), frappe.ValidationError, "Month must look like")


# --------------------------------------------------------------------------
# every Sales Person's month, for the Office tab (ticket 14)
# --------------------------------------------------------------------------

def test_every_sales_persons_rows_are_the_reports_sales_person_rows(cleanup):
	from nhk.api.revenue import sales_person_rows
	from nhk.api.sales_person import current_sales_person

	user = _sales_person_only()
	_six_kinds(cleanup, user)
	data = _report_rows(YEAR, MONTH, role=report.SALES_PERSON)
	rows = sales_person_rows(YEAR, MONTH)
	assert [r["sales_person"] for r in rows] == [r["person"] or None for r in data], (rows, data)
	for card, row in zip(rows, data, strict=True):
		assert card["label"] == row["label"], (card, row)
		_assert_figures_equal(card, row)
	assert current_sales_person(user) in [r["sales_person"] for r in rows]


if __name__ == "__main__":
	import harness
	raise SystemExit(harness.run(sys.modules[__name__]))
