"""Seed the five Request types a Sales Person starts with (V3 ticket 09).

Run once: by `bench migrate` on a site that already has the app, and by
`after_install` on a new one (a fresh install marks every patch done without
running it). Afterwards the desk owns the list: a type an admin changes or
deletes stays as they left it, since a migrate never runs this patch again.
Idempotent all the same: a type already there, under its name, is left exactly
as it is; only a missing one is added.
"""

import frappe

#: (name, needs a Sales Order, needs the patient's preferred date)
TYPES = (
	("Visit for order", 1, 0),
	("Call for order", 1, 0),
	("Urgent call", 0, 0),
	("Doctor visit", 0, 0),
	("Pickup", 1, 1),
)


def execute(types=TYPES):
	for name, needs_sales_order, needs_date in types:
		if frappe.db.exists("Request Type", name):
			continue
		frappe.get_doc({
			"doctype": "Request Type",
			"request_type": name,
			"needs_sales_order": needs_sales_order,
			"needs_date": needs_date,
		}).insert(ignore_permissions=True)
