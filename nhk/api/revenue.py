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
from frappe.utils import getdate

from nhk.nhk.report.sales_person_doctor_monthly import sales_person_doctor_monthly as report


def parse_month(month=None):
	"""(year, month number) for `YYYY-MM`, as `nhk.api.ops` and `nhk.api.payouts` take a month; this month if None."""
	if not month:
		now = getdate()
		return now.year, now.month
	if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(month)):
		frappe.throw(_("Month must look like 2026-10."))
	year, number = str(month).split("-")
	return int(year), int(number)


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
		"total_count": row["total_count"],
		"total_amount": row["total_amount"],
		"paid": row["paid"],
		"unpaid": row["unpaid"],
	}
