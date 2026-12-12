"""The fork's unchecked Sales Order actions, locked to Operations (V3 ticket 03).

`erpnext/selling/doctype/sales_order/sales_order.py` whitelists about seventy
functions (approve, ready for delivery, ready for pickup, assign technician, the
payment steps, lookups of other people's orders) that check no role: Frappe does
not check Sales Order permissions for a whitelisted function, so any login,
including a Website User such as a Sales Person, can call them at
`/api/method/<dotted path>`. V3 gives Sales Persons logins, so each of them is
replaced here through `override_whitelisted_methods` by a wrapper that refuses
anyone who is not Operations (`NHK Admin`, `Sales User` or `Sales Manager`) and
then calls the fork's function unchanged. The fork is not edited.

The override applies to HTTP calls only. Python that imports a fork function
(the staff API for technicians, `nhk.api.payment_collection`, `nhk.api.visits`)
is not affected, which is why technician flows through the app keep working.

Not wrapped here: the five undo/submit functions `nhk` already replaces
(`nhk.api.order_undo`, `nhk.api.submit_to_office`). They check Sales Order write
permission, and call `assert_operations` as well, so that a made-up order name
cannot get past the permission check on a document that does not exist. Also
left alone: the functions the fork checks itself (`EXEMPT`) and the two class
methods `create/cancel_stock_reservation_entries`, which run through
`run_doc_method` and so need read permission on the order.
"""

import functools
import inspect

import frappe
from frappe import _

FORK = "erpnext.selling.doctype.sales_order.sales_order"

#: Roles allowed to run the locked actions (spec: Identity and roles). Administrator
#: holds every role, so it passes.
OPERATIONS_ROLES = ("NHK Admin", "Sales User", "Sales Manager")

#: The fork's whitelisted functions that check no role, locked here. The hook table in
#: `hooks.py` is built from this tuple.
LOCKED = (
	# approve, sales approve, mail
	"make_approved", "make_sales_approved", "send_approval_email", "send_sales_order_email",
	# delivery, dispatch, pickup, status steps
	"make_rental_device_assign", "make_ready_for_delivery", "make_dispatch", "make_delivered",
	"make_ready_for_pickup", "make_pickedup", "make_order_completed",
	"update_status_to_ready_for_pickup", "update_status_to_picked_up", "close_rental_order",
	"on_hold", "update_status", "mark_overdue_sales_orders", "create_renewal_order",
	"item_replacement", "update_item_status",
	# technician
	"assign_technician", "assign_technician_service", "complete_technician_work",
	"complete_technician_work_service",
	# payments
	"process_payment", "create_rental_payment_entry", "process_adjustment", "return_security_deposit",
	"update_security_deposit", "submit_payment_entry", "submit_journal_entry",
	"cancel_and_delete_payment_entry", "cancel_and_delete_journal_entry",
	"validate_and_update_payment_status", "validate_and_update_payment_status_for_all",
	"validate_and_update_payment_status_for_all_rental",
	"validate_and_update_payment_and_security_deposit_status", "create_razorpay_payment_link_sales_order",
	# delivery notes and invoices
	"create_sales_invoice_and_delivery_note", "submit_delivery_note", "update_delivery_note_serial_numbers",
	"update_sales_order_with_serial_numbers",
	# other writers
	"make_work_orders", "make_inter_company_purchase_order",
	# readers of any order's data
	"get_technician_records", "get_events", "get_work_order_items", "get_sales_order_items_status",
	"get_repeated_sales_orders", "sales_order_for_html", "get_sales_orders_by_rental_group_id",
	"get_replaced_items", "get_journal_entry_records", "get_payment_entry_records", "get_sales_orders",
	"get_sales_orders_containing_item", "get_rental_order_items_status", "get_rental_order_details",
	"get_rental_orders_details_batch", "fetch_balance_amount_for_sales_order", "get_payment_link_log_data",
	"get_sales_orders_with_payment_urls", "get_payment_link_log_id", "get_delivery_note_serial_numbers",
	"check_sales_order_items",
	# lookups
	"get_default_account", "get_item_tax_template", "get_user_by_role", "get_product_type",
	"get_serial_numbers", "get_bin_data",
)

#: Whitelisted fork functions left as they are, with the reason.
EXEMPT = {
	"get_razorpay_payment_details": "guest page: the patient's payment link calls it, locking it would stop payments",
	"close_or_unclose_sales_orders": "the fork checks Sales Order write permission",
	"make_raw_material_request": "the fork checks Sales Order write permission",
	"make_material_request": "get_mapped_doc checks read permission on the order",
	"make_project": "get_mapped_doc checks read permission on the order",
	"make_delivery_note": "get_mapped_doc checks read permission on the order",
	"make_sales_invoice": "get_mapped_doc checks read permission on the order",
	"make_maintenance_schedule": "get_mapped_doc checks read permission on the order",
	"make_maintenance_visit": "get_mapped_doc checks read permission on the order",
	"make_purchase_order_for_default_supplier": "get_mapped_doc checks read permission on the order",
	"make_purchase_order": "get_mapped_doc checks read permission on the order",
	"create_pick_list": "get_mapped_doc checks read permission on the order",
}


def is_operations(user: str | None = None) -> bool:
	"""Whether `user` (the caller by default) holds one of the Operations roles."""
	return not set(frappe.get_roles(user or frappe.session.user)).isdisjoint(OPERATIONS_ROLES)


def assert_operations(user: str | None = None) -> None:
	"""Refuse anyone who holds none of the Operations roles."""
	if not is_operations(user):
		frappe.throw(_("Only Operations can do this."), frappe.PermissionError)


def _locked(name):
	"""The wrapper for fork function `name`, taking the arguments it takes."""
	import importlib

	fork = importlib.import_module(FORK)
	original = getattr(fork, name)

	# Looked up at call time, so what the fork has under the name now is what runs.
	@functools.wraps(original)
	def wrapper(*args, **kwargs):
		assert_operations()
		return getattr(fork, name)(*args, **kwargs)

	# `functools.wraps` makes `inspect.signature` report the fork's arguments, which
	# is what `frappe.call` matches the request's arguments against.
	wrapper.__signature__ = inspect.signature(original)
	methods = frappe.allowed_http_methods_for_whitelisted_func.get(original)
	return frappe.whitelist(methods=list(methods) if methods else None)(wrapper)


def __getattr__(name):
	"""The wrapper for a locked function, built the first time it is asked for.

	`hooks.py` reads `LOCKED` from this module, and hooks load before ERPNext does,
	so the fork is imported here only when a command is dispatched.
	"""
	if name in LOCKED:
		wrapper = globals()[name] = _locked(name)
		return wrapper
	raise AttributeError(name)
