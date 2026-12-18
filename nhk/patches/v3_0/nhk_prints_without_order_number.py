"""The Nhk Sales Order and Nhk Rental Order prints show no order number (V3 ticket 37, owner 18 Dec).

Both prints are builder formats (`format_data`) kept in the site, not in this app. Each had one Custom HTML
block printing "Sales Order ID :" or "Rental Order ID :" with `{{ doc.name }}`, the only place either print
shows the order number. That line goes, and the block with it when nothing else is left in it. The order
number is still used where nobody reads it: a payment QR left in an HTML comment of the totals block
(`tn={{ doc.name }}`), which prints nothing, is kept as it is.

The Rental print's agreement also printed the rental period with `doc.start_date.strftime(...)`, which fails
on an order with no period yet: every order form draft. The office's copy of such a draft
(`nhk.api.order_form`) then fell back to Frappe's Standard print, which heads every page with the order
number. A missing date now prints empty; a date prints as before.

Written straight to the record (`db.set_value`), not through `save`: a format marked Standard could not be
saved outside developer mode, and in developer mode would be exported into the ERPNext fork. Run again, it
finds nothing to change. The fork's copies (`erpnext/selling/print_format/nhk_*`) are older than the site's
records, so a migrate does not load them, and they are not changed here.
"""

import json
import re

import frappe

PRINT_FORMATS = ("Nhk Sales Order", "Nhk Rental Order")

#: The line that prints the order number: a label "... Order ID :" and `{{ doc.name }}`.
ORDER_ID = re.compile(r"[^\n]*Order ID\s*:[^\n]*?\{\{\s*doc\.name\s*\}\}[^\n]*\n?")
#: `{% else %}` before a rental date's strftime, which fails when the date is empty.
UNDATED = re.compile(r"\{%(-?)\s*else\s*(-?)%\}(\s*\{\{\s*doc\.(start_date|end_date)\.strftime\()")


def without_order_number(blocks):
	"""`blocks` (a builder format's `format_data`) without the order number line, and with the rental dates
	guarded: (new blocks, whether anything changed). Every other block is returned as it was."""
	changed = False
	kept = []
	for block in blocks:
		options = block.get("options") or ""
		if block.get("fieldtype") in ("HTML", "Custom HTML"):
			fixed = UNDATED.sub(r"{%\1 elif doc.\4 \2%}\3", ORDER_ID.sub("", options))
			if fixed != options:
				changed = True
				if not fixed.strip():
					continue
				block = {**block, "options": fixed}
		kept.append(block)
	return kept, changed


def execute():
	for name in PRINT_FORMATS:
		format_data = frappe.db.get_value("Print Format", name, "format_data")
		if not format_data:
			continue
		blocks, changed = without_order_number(json.loads(format_data))
		if changed:
			frappe.db.set_value("Print Format", name, "format_data", json.dumps(blocks))
	frappe.clear_cache(doctype="Sales Order")
