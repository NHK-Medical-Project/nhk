"""Faulty Records: the records to correct, of one kind or all, and why (`nhk.api.faulty_records`).

The same rows as the Faulty Records workspace, to filter, sort and export. A System
Manager corrects them on the workspace.
"""

from frappe import _

from nhk.api import faulty_records


def execute(filters=None):
	filters = filters or {}
	kinds = [filters["kind"]] if filters.get("kind") else faulty_records.KINDS
	return columns(), [
		{**r, "kind": _(faulty_records.KINDS[kind]), "label": r["label"] or _("No fix here: check it first")}
		for kind in kinds for r in faulty_records.records(kind, filters.get("search"))
	]


def columns():
	return [
		{"fieldname": "doctype", "label": _("Type"), "fieldtype": "Data", "hidden": 1},
		{"fieldname": "kind", "label": _("Kind"), "fieldtype": "Data", "width": 150},
		{"fieldname": "name", "label": _("Record"), "fieldtype": "Dynamic Link", "options": "doctype", "width": 180},
		{"fieldname": "status", "label": _("Status"), "fieldtype": "Data", "width": 130},
		{"fieldname": "problem", "label": _("What is wrong"), "fieldtype": "Data", "width": 520},
		{"fieldname": "label", "label": _("Fix"), "fieldtype": "Data", "width": 190},
		{"fieldname": "sales_order", "label": _("Sales Order"), "fieldtype": "Link", "options": "Sales Order", "width": 170},
		{"fieldname": "customer_name", "label": _("Customer Name"), "fieldtype": "Data", "width": 160},
		{"fieldname": "technician", "label": _("Technician"), "fieldtype": "Data", "width": 140},
	]
