"""Faulty Records: one kind of record to correct, and why (`nhk.api.faulty_records`).

The same rows as the Faulty Records workspace, to filter, sort and export. They are
corrected on the workspace.
"""

from frappe import _

from nhk.api import faulty_records


def execute(filters=None):
	kind = (filters or {}).get("kind") or next(iter(faulty_records.KINDS))
	return columns(), [{**r, "label": r["label"] or _("No button: check it first")} for r in faulty_records.records(kind)]


def columns():
	return [
		{"fieldname": "doctype", "label": _("Type"), "fieldtype": "Data", "hidden": 1},
		{"fieldname": "name", "label": _("Record"), "fieldtype": "Dynamic Link", "options": "doctype", "width": 180},
		{"fieldname": "status", "label": _("Status"), "fieldtype": "Data", "width": 130},
		{"fieldname": "problem", "label": _("What is wrong"), "fieldtype": "Data", "width": 520},
		{"fieldname": "label", "label": _("Fix"), "fieldtype": "Data", "width": 190},
		{"fieldname": "sales_order", "label": _("Sales Order"), "fieldtype": "Link", "options": "Sales Order", "width": 170},
		{"fieldname": "customer_name", "label": _("Customer Name"), "fieldtype": "Data", "width": 160},
		{"fieldname": "technician", "label": _("Technician"), "fieldtype": "Data", "width": 140},
	]
