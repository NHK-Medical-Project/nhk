"""The Nhk Sales Order and Nhk Rental Order prints show the Order ID (owner, 29 Dec; V3 ticket 37 had taken it
out), and the patch that lets the Rental print a draft with no period leaves it there
(`nhk.patches.v3_0.nhk_prints_without_order_number`).

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_nhk_prints.py

Renders HTML only, so it needs no wkhtmltopdf. Tests of the installed Rental print need the patch run on the
site (migrate). The only record a test makes is a form draft, deleted afterwards.
"""

import json
import os
import re
import sys

import frappe

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from nhk.patches.v3_0 import nhk_prints_without_order_number as patch

SALES, RENTAL = "Nhk Sales Order", "Nhk Rental Order"


def _shown(name, print_format):
	"""The print of Sales Order `name` as it is printed, without its HTML comments (which print nothing)."""
	from frappe.www.printview import get_html_and_style

	html = get_html_and_style("Sales Order", name, print_format=print_format, no_letterhead=1)["html"]
	return re.sub(r"<!--.*?-->", "", html, flags=re.S)


def _submitted(order_type):
	"""A recent submitted order of `order_type`, with a patient and a total; a Rental one with its period."""
	period = "and so.start_date is not null and so.end_date is not null" if order_type == "Rental" else ""
	rows = frappe.db.sql(
		f"""select so.name, so.customer_name, so.total from `tabSales Order` so
		where so.docstatus = 1 and so.order_type = %s and coalesce(so.customer_name, '') != '' and so.total > 0
			{period}
		order by so.creation desc limit 1""",
		order_type,
		as_dict=True,
	)
	assert rows, "the snapshot needs a recent submitted %s order with a total" % order_type
	return rows[0]


def _blocks(print_format):
	return json.loads(frappe.db.get_value("Print Format", print_format, "format_data"))


def test_both_prints_show_the_order_id_the_patient_and_the_amounts(cleanup):
	for print_format, order_type in ((SALES, "Sales"), (RENTAL, "Rental")):
		order = _submitted(order_type)
		shown = _shown(order.name, print_format)
		assert "Order ID" in shown and order.name in shown, print_format
		assert order.customer_name in shown and "Grand Total" in shown, print_format
		assert frappe.utils.fmt_money(order.total) in shown, (print_format, "the order's Total")


def test_the_patch_keeps_the_order_id_on_the_sites_prints(cleanup):
	"""On the site's own formats, whether or not the patch has run here."""
	for print_format in (SALES, RENTAL):
		blocks = _blocks(print_format)
		after, _changed = patch.with_dates_guarded(blocks)
		assert "Order ID" in json.dumps(after), print_format
		assert len(after) == len(blocks), print_format


def test_the_rental_print_prints_a_form_draft_with_no_rental_period(cleanup):
	"""Before, the agreement's dates failed on a draft, and the office's copy fell back to the Standard print."""
	from test_order_form import _sales_users, _submit

	name = _submit(cleanup, _sales_users(1)[0], patient_name="Print Draft Test")
	# A draft starts today (the field's default) and has no end until the office sets the period.
	assert frappe.db.get_value("Sales Order", name, "end_date") is None
	shown = _shown(name, RENTAL)
	assert name in shown, "the Order ID"
	assert "Print Draft Test" in shown, "the patient"
	assert "DETAILS OF THE RENT EQUIPMENT" in shown, "the agreement's equipment table"


def test_the_rental_dates_still_print_when_the_order_has_them(cleanup):
	order = _submitted("Rental")
	start, end = frappe.db.get_value("Sales Order", order.name, ["start_date", "end_date"])
	shown = _shown(order.name, RENTAL)
	assert start.strftime("%d %b %Y") in shown and end.strftime("%d %b %Y") in shown, (start, end)


def test_the_patch_keeps_the_order_id_on_the_erpnext_fork_copies_and_runs_once(cleanup):
	for folder in ("nhk_sales_order", "nhk_rental_order"):
		path = frappe.get_app_path("erpnext", "selling", "print_format", folder, folder + ".json")
		if not os.path.exists(path):
			continue
		blocks = json.loads(json.load(open(path))["format_data"])
		after, _changed = patch.with_dates_guarded(blocks)
		assert "Order ID" in json.dumps(after), folder
		assert patch.with_dates_guarded(after) == (after, False), folder


def test_the_patch_leaves_a_block_with_only_the_order_id_alone(cleanup):
	line = "<p><strong>Sales Order ID :</strong> <span>{{ doc.name }}</span></p>\n"
	blocks = [{"fieldtype": "HTML", "options": line}, {"fieldname": "customer_name", "label": "Patient Name"}]
	assert patch.with_dates_guarded(blocks) == (blocks, False)


def test_the_patch_turns_a_failing_date_into_a_guarded_one(cleanup):
	options = (
		"{% if doc.start_date is string %}x{% else %}\n"
		"  {{ doc.start_date.strftime('%d %b %Y') }}\n{% endif %}"
	)
	(after,), changed = patch.with_dates_guarded([{"fieldtype": "HTML", "options": options}])
	assert changed and "{% elif doc.start_date %}\n  {{ doc.start_date.strftime(" in after["options"], after
	rendered = frappe.render_template(after["options"], {"doc": frappe._dict(start_date=None)})
	assert rendered.strip() == "", rendered
	assert patch.with_dates_guarded([after]) == ([after], False)


def test_running_the_patch_again_on_the_site_changes_nothing(cleanup):
	before = {pf: frappe.db.get_value("Print Format", pf, ["format_data", "modified"]) for pf in (SALES, RENTAL)}
	# Not run by this test on a site the migrate has not patched: that is the migrate's job.
	for pf in (SALES, RENTAL):
		assert not patch.with_dates_guarded(_blocks(pf))[1], "%s is not patched: migrate first" % pf
	patch.execute()
	after = {pf: frappe.db.get_value("Print Format", pf, ["format_data", "modified"]) for pf in (SALES, RENTAL)}
	assert after == before


if __name__ == "__main__":
	import harness

	raise SystemExit(harness.run(sys.modules[__name__]))
