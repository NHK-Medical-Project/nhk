"""Let Operations work Tasks in the desk (V3 ticket 10): the Request queue is the Task list.

Gives each Operations role (`nhk.api.sales_order_lock.OPERATIONS_ROLES`) read,
write, create, report, print, email and share on Task, through the desk's own
Role Permission Manager mechanism (Custom DocPerm). `share` is what lets the
desk's Assign To, and `nhk.api.request_queue.assign_to_sales_person`, hand a
Task to a Sales Person, whose Website User login gets the Task shared with it.
No delete. A role missing on the site is skipped.

Run once by a migrate, and by `after_install` (a fresh install marks every patch
done without running it). It only adds: after that the desk owns these rights.
"""

import frappe
from frappe.permissions import add_permission, update_permission_property

from nhk.api.sales_order_lock import OPERATIONS_ROLES
from nhk.api.sales_person import TASK

RIGHTS = ("read", "write", "create", "report", "print", "email", "share")


def execute():
	for role in OPERATIONS_ROLES:
		if not frappe.db.exists("Role", role):
			continue
		rule = {"parent": TASK, "role": role, "permlevel": 0, "if_owner": 0}
		if not frappe.db.exists("Custom DocPerm", rule):
			add_permission(TASK, role, 0)
		for right in RIGHTS:
			update_permission_property(TASK, role, 0, right, 1, validate=False)
	frappe.clear_cache(doctype=TASK)
