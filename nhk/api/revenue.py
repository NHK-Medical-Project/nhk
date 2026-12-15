"""Revenue for a month, Sales Person by Sales Person, as the desk counts it (V3 spec: Revenue).

The Sales Person API's revenue card (V3 ticket 12) and the Office tab's revenue
for every Sales Person (ticket 14) read their figures here, and this module
reads them from the Sales Person Doctor Monthly report itself: its `execute`,
filtered as the desk filters it. The report's classification and row builder
are the one place the rules live (submitted orders by transaction date, the six
kinds, the amount without the security deposit, paid capped at the amount), so
the phone and the desk agree by construction. Nothing here re-states a rule.
No commission: the report has none.
"""

import re

import frappe
from frappe import _
from frappe.utils import flt, getdate

from nhk.api.order_form import SLEEP_STUDY
from nhk.nhk.report.sales_person_doctor_monthly import sales_person_doctor_monthly as report

#: The figures after the six kinds, in the report's column names. All but `total_count` are rupees.
TOTALS = ("total_count", "total_amount", "paid", "unpaid")


def parse_month(month=None):
	"""(year, month number) for `YYYY-MM`, as `nhk.api.ops` and `nhk.api.payouts` take a month; this month if None."""
	if not month:
		now = getdate()
		return now.year, now.month
	if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(month)):
		frappe.throw(_("Month must look like 2026-10."))
	year, number = str(month).split("-")
	return int(year), int(number)


def month_key(year, month):
	"""`YYYY-MM`, as `parse_month` reads it."""
	return "%s-%02d" % (year, month)


def sales_person_rows(year, month, sales_person=None):
	"""The report's Sales Person rows for one month, each as `figures`.

	With `sales_person`, exactly that one Sales Person's row (all zero when they
	have no orders). Without, the report's own Sales Person block: one row per
	Sales Person with orders that month, "No Sales Person" for orders naming
	none, and an "All" row (`sales_person` is the report's `ALL`) -- but, as on
	the desk, only when there is more than one row: with a single row, that row
	is the month's total itself.
	"""
	_columns, data = report.execute(frappe._dict(
		month=report.MONTHS[month - 1], year=year, role=report.SALES_PERSON, sales_person=sales_person))
	return [figures(row) for row in data if row["role_key"] == report.SALES_PERSON]


def kinds_of(names):
	"""{Sales Order: kind}: the kind the report counts each order's revenue under (`report.order_kinds`), for
	the app to label orders with (V3 ticket 18, demo bug B2: a sleep study was labelled RENTAL, its Order Type).

	A draft from the order form that asks for a sleep study is a Sleep Study before the office has picked its
	item; the report counts only submitted orders, so this never disagrees with the revenue card.
	"""
	if not names:
		return {}
	orders = frappe.db.sql(
		"""select name, order_type, previous_order_id, docstatus, custom_of_test
		from `tabSales Order` where name in %(names)s""",
		{"names": list(names)},
		as_dict=True,
	)
	kinds = report.order_kinds(orders)
	for o in orders:
		if o.docstatus == 0 and o.custom_of_test == SLEEP_STUDY and kinds[o.name] in (report.ORDER, report.RENTAL):
			kinds[o.name] = report.SLEEP_STUDY
	return kinds


def figures(row):
	"""One report row as the app shows it: the six kinds in the report's order, then the totals."""
	kinds = []
	for kind in report.KINDS:
		key = report.kind_key(kind)
		kinds.append({"kind": kind, "key": key, "count": row[f"{key}_count"], "amount": row[f"{key}_amount"]})
	return {
		"sales_person": row["person"] or None,
		"label": row["label"],
		"kinds": kinds,
		**{field: row[field] for field in TOTALS},
	}


def office_rows(year, month):
	"""Every Sales Person's `figures` for the month and the month's total, for the Office tab (V3 ticket 14).

	The rows are the report's Sales Person rows without its "All" row, highest total first, with "No Sales
	Person" last. The total is the sum of those rows, made here rather than read from the report: the
	report adds its "All" row only when it has more than one row (owner, ticket 12). The sum is rounded to
	paise, so it equals the report's own "All" row whenever there is one.
	"""
	rows = [r for r in sales_person_rows(year, month) if r["sales_person"] != report.ALL]
	rows.sort(key=lambda r: (r["sales_person"] is None, -r["total_amount"], r["label"].lower()))
	return rows, month_total(rows)


def month_total(rows):
	"""The `figures` of several rows added up, kind by kind."""
	total = {"kinds": []}
	for kind in report.KINDS:
		key = report.kind_key(kind)
		of_kind = [k for r in rows for k in r["kinds"] if k["key"] == key]
		total["kinds"].append({"kind": kind, "key": key, "count": sum(k["count"] for k in of_kind),
							   "amount": flt(sum(k["amount"] for k in of_kind), 2)})
	for field in TOTALS:
		added = sum(r[field] for r in rows)
		total[field] = added if field == "total_count" else flt(added, 2)
	return total
