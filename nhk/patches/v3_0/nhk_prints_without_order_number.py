"""The Nhk Rental Order print works on an order with no rental period yet (V3 ticket 37, owner 18 Dec).

The Rental print's agreement printed the rental period with `doc.start_date.strftime(...)`, which fails on an
order with no period yet: every order form draft. A missing date now prints empty; a date prints as before.

This patch first also took the "Sales Order ID :" / "Rental Order ID :" line out of the Nhk Sales Order and Nhk
Rental Order prints. The owner decided on 29 Dec that bills keep showing the Order ID, so it no longer does, and
the patch keeps its name only because sites that ran it know it by that. On a site that ran the first version
the line is not put back here: live has it, added back by hand on 23 Dec.

Both prints are builder formats (`format_data`) kept in the site, not in this app. Written straight to the
record (`db.set_value`), not through `save`: a format marked Standard could not be saved outside developer mode,
and in developer mode would be exported into the ERPNext fork. Run again, it finds nothing to change. The fork's
copies (`erpnext/selling/print_format/nhk_*`) are older than the site's records, so a migrate does not load
them, and they are not changed here.
"""

import json
import re

import frappe

PRINT_FORMATS = ("Nhk Sales Order", "Nhk Rental Order")

#: `{% else %}` before a rental date's strftime, which fails when the date is empty.
UNDATED = re.compile(r"\{%(-?)\s*else\s*(-?)%\}(\s*\{\{\s*doc\.(start_date|end_date)\.strftime\()")


def with_dates_guarded(blocks):
	"""`blocks` (a builder format's `format_data`) with the rental dates guarded: (new blocks, whether anything
	changed). Every other block, the Order ID's included, is returned as it was."""
	changed = False
	kept = []
	for block in blocks:
		options = block.get("options") or ""
		if block.get("fieldtype") in ("HTML", "Custom HTML"):
			fixed = UNDATED.sub(r"{%\1 elif doc.\4 \2%}\3", options)
			if fixed != options:
				changed = True
				block = {**block, "options": fixed}
		kept.append(block)
	return kept, changed


def execute():
	for name in PRINT_FORMATS:
		format_data = frappe.db.get_value("Print Format", name, "format_data")
		if not format_data:
			continue
		blocks, changed = with_dates_guarded(json.loads(format_data))
		if changed:
			frappe.db.set_value("Print Format", name, "format_data", json.dumps(blocks))
	frappe.clear_cache(doctype="Sales Order")
