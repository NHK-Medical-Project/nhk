"""An index on Sales Order (`docstatus`, `creation`), for the Draft Orders page (V3 ticket 40).

The page's block asks for every draft Sales Order newest first (`frappe.db.get_list`, `docstatus = 0`, by
`creation`). With no index on `docstatus`, MariaDB walked every Sales Order newest first through the `creation`
index to find the drafts: 82,513 pages for 16 drafts on nhk-test.local, which live's small buffer pool must read
from disk. With this index it reads the drafts alone, already newest first: 93 pages.

`docstatus` is not a field of the form, so no Property Setter can index it, and Frappe's schema sync never drops an
index it did not make. Run by `bench migrate`, and by `after_install` on a fresh site; running it again changes
nothing.
"""

import frappe

INDEX = "docstatus_creation_index"


def execute():
	frappe.db.add_index("Sales Order", ["docstatus", "creation"], index_name=INDEX)
