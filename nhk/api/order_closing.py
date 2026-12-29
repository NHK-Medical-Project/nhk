"""What is left tidy when a rental order is renewed, closed or cancelled.

The fork changes the order's status and little else, so an order could be finished
and still hold things: rows left Active, a device still Rented Out on it, and a
Replacement visit nobody can complete any more, with its new device Reserved. CY-003
stayed Reserved that way from 2026-12-02 until it was freed by hand
(`.scratch/stale-device-rows`, `.scratch/recurring-issues/report.md` A1 to A3).

* Its rows are finished with it (`ROW_STATUS`).
* Its open Replacement visits are cancelled and their reserved devices freed; the
  office is told, because the patient may still need the replacement (owner, 29 Dec:
  cancel and tell, not carry over to the renewal).
* Its devices are freed when that is safe. A renewal has its devices with the new
  order, so renewing frees none.

Freeing on close: an order that is Submitted to Office or Rental SO Completed says its
devices are back. One that is just Closed does not, so a device its row still has with
the patient or the technician keeps its status, and the office frees it from the Item's
Device Check once it is in the office (`nhk.api.device_check`).

The Sales Order hooks run inside the save that finishes the order, so all of it is
saved together or not at all.
"""

import frappe
from frappe import _

from nhk.api import notify
from nhk.api.order_steps import CLOSED, ROW_DONE, holder_of
from nhk.api.renewal_cancel import devices_held_by, release, say_still_held

#: The status a row takes from its finished order.
ROW_STATUS = {
	"RENEWED": "Renewed",
	"Submitted to Office": "Submitted to Office",
	"Rental SO Completed": "Rental SO Completed",
	"Completed": "Closed",
	"Closed": "Closed",
	"Cancelled": "Cancelled",
}

#: Order statuses that say the devices are back at the office.
DEVICES_BACK = ("Submitted to Office", "Rental SO Completed")

#: Row statuses before the device leaves the office.
NOT_LEFT_YET = (None, "", "Pending", "Approved", "Rental Device Assigned", "Ready for Delivery")


def tidy_finished_order(doc, method=None):
	"""`on_update_after_submit` on Sales Order: the save that finished a rental."""
	before = doc.get_doc_before_save()
	if doc.order_type != "Rental" or not before or before.status == doc.status:
		return
	if doc.status not in CLOSED:
		if before.status == "Closed":
			_reopen_rows(doc)
		return

	if doc.status != "RENEWED":
		_free_devices(doc)
	_close_rows(doc)
	call_off_replacements(doc)


def tidy_cancelled_order(doc, method=None):
	"""`on_cancel` on Sales Order, after `release_devices_left_on_cancelled_order`."""
	if doc.order_type != "Rental":
		return
	_close_rows(doc)
	call_off_replacements(doc)


def copied_rows_start_again(doc, method=None):
	"""`before_insert` on Sales Order: a copy of a cancelled or closed order is a new
	order. Duplicate copies `child_status` (it is not No Copy), and a new order whose
	row says Cancelled would not count as holding its device."""
	for row in doc.get("items") or []:
		if row.get("child_status") in ("Cancelled", "Closed"):
			row.child_status = "Pending"


def _close_rows(doc):
	for row in doc.items:
		if row.child_status not in ROW_DONE:
			row.db_set("child_status", ROW_STATUS[doc.status], update_modified=False)


def _reopen_rows(doc):
	"""The desk's Re-open on a Closed order: a row is Active again if its device is
	still with this order, else the order starts from Pending as the desk sets it."""
	for row in doc.items:
		if row.child_status != "Closed":
			continue
		device = frappe.db.get_value("Item", row.item_code, ("status", "custom_sales_order_id"), as_dict=True)
		still_out = device and device.status == "Rented Out" and device.custom_sales_order_id == doc.name
		row.db_set("child_status", "Active" if still_out else "Pending", update_modified=False)


def _free_devices(doc):
	for code, row_status in devices_held_by(doc):
		holder = holder_of(code, other_than=doc.name)
		if holder:
			say_still_held(code, holder)
		elif doc.status in DEVICES_BACK or row_status in NOT_LEFT_YET:
			release(code, _("Released when {0} was set to {1}.").format(doc.name, doc.status))
		else:
			frappe.msgprint(_("{0} was {1} on {2}, so it was not set Available. When it is back in the office, an NHK Record Fixer can free it with Device Check on the Item.").format(
				code, row_status, doc.name))


def call_off_replacements(doc):
	"""Cancel the order's open Replacement visits, and alert whoever assigned each one
	(owner, 29 Dec: not every NHK Admin). Whoever finished the order is told on screen."""
	from nhk.api.replacement import REPLACEMENT, call_off

	for name in frappe.get_all(
		"Technician Visit Entry",
		filters={"sales_order_id": doc.name, "type": REPLACEMENT, "status": "Assigned"},
		pluck="name",
	):
		visit = frappe.get_doc("Technician Visit Entry", name)
		old = visit.items[0].item_code if visit.get("items") else _("the device")
		text = call_off(
			visit,
			_("Replacement {0} ({1} -> {2}, with {3}) was cancelled because {4} by {5}.").format(
				visit.name, old, visit.new_item, visit.technician_name or visit.technician_id,
				_why(doc), frappe.utils.get_fullname(frappe.session.user)),
			_("Book it again if the patient still needs it."),
		)
		frappe.msgprint(frappe.utils.escape_html(text), title=_("Replacement cancelled"), indicator="orange")
		notify.tell_office_about(visit, text, "Cancelled")


def _why(doc):
	if doc.status != "RENEWED":
		return _("{0} was set to {1}").format(doc.name, doc.status)
	renewal = frappe.db.get_value("Sales Order", {"previous_order_id": doc.name, "docstatus": 1}, "name")
	return _("{0} was renewed as {1}").format(doc.name, renewal) if renewal else _("{0} was renewed").format(doc.name)
