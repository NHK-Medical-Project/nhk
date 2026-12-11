"""A rental order's Ready for Delivery and DISPATCHED steps are refused once the
order has moved past the status they are taken from, and a device cannot be put
on one order while another still has it out (`nhk.api.order_steps`).

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_order_steps.py

The orders are real; each test sets one to the status it needs and puts it back.
"""

import sys

import frappe

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from test_staff_api import PILOT_TECH

from nhk.api.order_steps import (
	DeviceOnAnotherOrder,
	OrderMovedOn,
	refuse_out_of_order_step,
	refuse_taking_a_device_from_an_open_order,
	start_renewal_active,
)

ORDER_FIELDS = ("status", "dispatch_date", "custom_technician_id_before_delivered")
ITEM_FIELDS = ("child_status", "dispatch_date", "technician_id_before_deliverd")


def _order(cleanup, status):
	"""A real rental order, set to `status` for the test and put back afterwards.

	The oldest one, so it is never the order someone is clicking through on the
	desk right now.
	"""
	so = frappe.db.get_value("Sales Order", {"order_type": "Rental", "docstatus": 1}, "name",
							 order_by="creation asc")
	for field in ORDER_FIELDS:
		cleanup.restore("Sales Order", so, field)
	for item in frappe.get_all("Sales Order Item", filters={"parent": so}, pluck="name"):
		for field in ITEM_FIELDS:
			cleanup.restore("Sales Order Item", item, field)
		frappe.db.set_value("Sales Order Item", item, "child_status", status, update_modified=False)
	frappe.db.set_value("Sales Order", so, "status", status, update_modified=False)
	# `make_ready_for_delivery` opens its own transaction and rolls it back on
	# failure; the fixture must already be in place when it does.
	frappe.db.commit()
	return so


def _state(so):
	return (
		frappe.db.get_value("Sales Order", so, "status"),
		sorted(frappe.get_all("Sales Order Item", filters={"parent": so}, pluck="child_status")),
		frappe.db.count("Technician Visit Entry", {"sales_order_id": so}),
	)


def _refused(cleanup, fn, so, *args):
	"""Run a step that must be refused. If it goes through anyway, the visit it
	made is deleted with the test's other records."""
	visits = set(frappe.get_all("Technician Visit Entry", filters={"sales_order_id": so}, pluck="name"))
	try:
		fn(so, *args)
	except frappe.ValidationError as exc:
		# The fork logs the text as an Error Log title; too long, and the
		# logging fails instead of the step.
		assert not isinstance(exc, frappe.CharacterLengthExceededError), exc
		return exc
	finally:
		frappe.db.rollback()
		for visit in frappe.get_all("Technician Visit Entry", filters={"sales_order_id": so}, pluck="name"):
			if visit not in visits:
				technician = frappe.db.get_value("Technician Visit Entry", visit, "technician_id")
				cleanup.restore_after_delete("Technician Details", technician, "total_amount_settled")
				cleanup.add("Technician Visit Entry", visit)
	raise AssertionError("%s went through" % fn.__name__)


def _check(status, before):
	"""The guard alone, on an order moving from `before` to `status`."""
	doc = frappe.new_doc("Sales Order")
	doc.name, doc.status = "SAL-ORD-TEST", status
	doc._doc_before_save = frappe._dict(status=before)
	refuse_out_of_order_step(doc)


def test_ready_for_delivery_on_an_active_order_is_refused(cleanup):
	"""SAL-ORD-2026-11683: the technician prompt was answered after the order was
	delivered. It must leave the order Active and make no second visit."""
	from erpnext.selling.doctype.sales_order.sales_order import make_ready_for_delivery

	so = _order(cleanup, "Active")
	before = _state(so)

	exc = _refused(cleanup, make_ready_for_delivery, so, "Test", "9000000000", PILOT_TECH, "Order")

	assert "already Active" in str(exc), exc
	assert _state(so) == before, "%s -> %s" % (before, _state(so))


def test_ready_for_delivery_after_submitted_to_office_is_refused(cleanup):
	from erpnext.selling.doctype.sales_order.sales_order import make_ready_for_delivery

	so = _order(cleanup, "Submitted to Office")
	before = _state(so)

	exc = _refused(cleanup, make_ready_for_delivery, so, "Test", "9000000000", PILOT_TECH, "Order")

	assert "already Submitted to Office" in str(exc), exc
	assert _state(so) == before, "%s -> %s" % (before, _state(so))


def test_dispatch_on_an_active_order_is_refused(cleanup):
	"""`make_dispatch` replaces the reason with a generic message; the order still
	must not move."""
	from erpnext.selling.doctype.sales_order.sales_order import make_dispatch

	so = _order(cleanup, "Active")
	before = _state(so)

	_refused(cleanup, make_dispatch, so, frappe.utils.today())

	assert _state(so) == before, "%s -> %s" % (before, _state(so))


def test_each_step_from_the_status_before_it_goes_through(cleanup):
	_check("Ready for Delivery", "Approved")
	_check("DISPATCHED", "Ready for Delivery")


def test_each_step_from_anywhere_else_is_refused(cleanup):
	for status, before in (
		("Ready for Delivery", "Active"),
		("Ready for Delivery", "DISPATCHED"),
		("Ready for Delivery", "Submitted to Office"),
		("DISPATCHED", "Active"),
		("DISPATCHED", "Approved"),
	):
		try:
			_check(status, before)
		except OrderMovedOn:
			continue
		raise AssertionError("%s -> %s went through" % (before, status))


def test_no_pickup_on_a_renewed_order(cleanup):
	"""SAL-ORD-2026-10665: a pickup visit left open on the renewed order was
	closed after the device came back on the renewal."""
	from erpnext.selling.doctype.sales_order.sales_order import make_pickedup

	so = _order(cleanup, "RENEWED")
	before = _state(so)

	_refused(cleanup, make_pickedup, so, frappe.utils.now())

	assert _state(so) == before, "%s -> %s" % (before, _state(so))
	for status, before_status in (("Picked Up", "RENEWED"), ("Ready for Pickup", "RENEWED"),
								  ("Ready for Pickup", "Submitted to Office"), ("Picked Up", "Cancelled")):
		try:
			_check(status, before_status)
		except OrderMovedOn:
			continue
		raise AssertionError("%s -> %s went through" % (before_status, status))


def test_the_pickup_steps_still_go_through(cleanup):
	"""The normal pickup, a per-item pickup that finishes from Active, the
	pickup undo buttons, and a part-returned order."""
	for status, before in (
		("Ready for Pickup", "Active"),
		("Picked Up", "Ready for Pickup"),
		("Picked Up", "Active"),
		("Picked Up", "Submitted to Office"),
		("Ready for Pickup", "Picked Up"),
		("Active", "Ready for Pickup"),
		("Picked Up", "Partially Closed"),
		("Submitted to Office", "Picked Up"),
	):
		_check(status, before)


def test_other_saves_are_left_alone(cleanup):
	"""A save that keeps the status, and every status this does not govern."""
	_check("DISPATCHED", "DISPATCHED")
	_check("Active", "DISPATCHED")
	_check("Ready for Pickup", "Active")
	_check("Approved", "Pending")


# ---------------------------------------------------------------------------
# a device belongs to one open order at a time
# ---------------------------------------------------------------------------

DEVICE_FIELDS = ("status", "customer_n", "customer_name", "custom_sales_order_id")


def _device_out():
	"""A device that is out on a real order: (item_code, order, master_order_id)."""
	return frappe.db.sql(
		"""
		select soi.item_code, so.name, so.master_order_id from `tabSales Order Item` soi
		join `tabSales Order` so on so.name = soi.parent
		join `tabItem` i on i.name = soi.item_code and i.custom_sales_order_id = so.name
		where so.docstatus = 1 and so.order_type = 'Rental' and soi.child_status = 'Active'
		  and so.master_order_id != so.name and coalesce(so.master_order_id, '') != ''
		order by so.creation limit 1
		""",
	)[0]


def _closed_order(not_master):
	"""The oldest one-row rental order already Submitted to Office, in another rental."""
	return frappe.db.sql(
		"""
		select so.name, soi.name from `tabSales Order` so join `tabSales Order Item` soi on soi.parent = so.name
		where so.docstatus = 1 and so.order_type = 'Rental' and so.status = 'Submitted to Office'
		  and so.master_order_id != %s
		  and (select count(*) from `tabSales Order Item` x where x.parent = so.name) = 1
		order by so.creation limit 1
		""",
		not_master,
	)[0]


def _move(item_code, before, after):
	"""The guard alone, on the device moving from order `before` to `after`."""
	doc = frappe.get_doc("Item", item_code)
	doc._doc_before_save = frappe._dict(custom_sales_order_id=before)
	doc.custom_sales_order_id = after
	refuse_taking_a_device_from_an_open_order(doc)


def test_back_to_pickup_cannot_take_a_device_from_another_patient(cleanup):
	"""SAL-ORD-2026-11693: "Back To Pickup" on an order returned three days
	earlier put its device back on it while it was out with the next patient.

	The fork's own method, not the desk's wrapper: whatever path saves the
	device, its `validate` must still refuse."""
	from erpnext.selling.doctype.sales_order.sales_order import update_status_to_pickup

	device, holder, master = _device_out()
	so, row = _closed_order(master)
	for field in DEVICE_FIELDS:
		cleanup.restore("Item", device, field)
	for field in ("status", "submitted_date"):
		cleanup.restore("Sales Order", so, field)
	for field in ("child_status", "submitted_date"):
		cleanup.restore("Sales Order Item", row, field)
	before = (frappe.db.get_value("Item", device, DEVICE_FIELDS), frappe.db.get_value("Sales Order", so, "status"))

	try:
		went_through = update_status_to_pickup(device, so, row)
	finally:
		frappe.db.rollback()

	after = (frappe.db.get_value("Item", device, DEVICE_FIELDS), frappe.db.get_value("Sales Order", so, "status"))
	assert not went_through and after == before, "%s -> %s" % (before, after)
	shown = " ".join(str(m.get("message")) for m in frappe.get_message_log())
	assert holder in shown, "the refusal does not say which order has the device: %r" % shown


def test_a_device_out_on_an_order_cannot_be_put_on_another_rental(cleanup):
	device, holder, master = _device_out()
	so, _row = _closed_order(master)

	try:
		_move(device, holder, so)
	except DeviceOnAnotherOrder as exc:
		assert holder in str(exc), exc
		return
	raise AssertionError("%s moved from %s to %s" % (device, holder, so))


def test_a_renewal_takes_the_device_within_its_rental(cleanup):
	"""The renewal and its cancellation move the device between orders that
	share a master order."""
	device, holder, master = _device_out()

	_move(device, holder, master)
	_move(device, master, holder)


def test_a_device_whose_order_is_closed_moves_freely(cleanup):
	device, holder, master = _device_out()
	so, _row = _closed_order(master)

	_move(device, so, holder)
	_move(device, None, so)
	_move(device, holder, "")


# ---------------------------------------------------------------------------
# the undo buttons, refused while the device is out elsewhere (`nhk.api.order_undo`)
# ---------------------------------------------------------------------------

UNDO = {
	"erpnext.selling.doctype.sales_order.sales_order.update_status_to_pickup": "nhk.api.order_undo.back_to_pickup",
	"erpnext.selling.doctype.sales_order.sales_order.update_status_back_to_ready_for_pickup":
		"nhk.api.order_undo.back_to_ready_for_pickup",
	"erpnext.selling.doctype.sales_order.sales_order.update_status_to_active": "nhk.api.order_undo.back_to_active",
}


def _undo_order(cleanup, status, device=None):
	"""A one-row rental order set to `status`, its row put back afterwards.

	With `device`, the row is made to carry that device. Without, the order is
	one whose device is out nowhere else, so the undo has nothing to refuse.
	"""
	from nhk.api.order_steps import device_out_elsewhere

	for so, row, item in frappe.db.sql(
		"""
		select so.name, soi.name, soi.item_code from `tabSales Order` so
		join `tabSales Order Item` soi on soi.parent = so.name
		where so.docstatus = 1 and so.order_type = 'Rental' and so.status = 'Submitted to Office'
		  and (select count(*) from `tabSales Order Item` x where x.parent = so.name) = 1
		order by so.creation limit 50
		""",
	):
		if device and device_out_elsewhere(device, so) or not device and not device_out_elsewhere(item, so):
			break
	else:
		raise AssertionError("the snapshot has no order to undo on")

	for field in ("status", "pickup_date", "submitted_date"):
		cleanup.restore("Sales Order", so, field)
	for field in ("child_status", "item_code", "pickup_date", "submitted_date"):
		cleanup.restore("Sales Order Item", row, field)
	frappe.db.set_value("Sales Order", so, "status", status, update_modified=False)
	frappe.db.set_value("Sales Order Item", row, {"child_status": status, "item_code": device or item},
						update_modified=False)
	frappe.db.commit()
	return so, row, device or item


def test_the_desk_reaches_the_undo_through_nhk(cleanup):
	"""The Client Script calls the fork's method names; each must land on the
	nhk wrapper."""
	overrides = frappe.get_hooks("override_whitelisted_methods")
	for core, wrapper in UNDO.items():
		assert overrides.get(core) == [wrapper], (core, overrides.get(core))


def test_every_undo_is_refused_while_the_device_is_out_on_another_order(cleanup):
	from nhk.api import order_undo

	device, holder, _master = _device_out()
	for undo, status in ((order_undo.back_to_pickup, "Submitted to Office"),
						 (order_undo.back_to_ready_for_pickup, "Picked Up"),
						 (order_undo.back_to_active, "Ready for Pickup")):
		so, row, _item = _undo_order(cleanup, status, device=device)
		before = (_state(so), frappe.db.get_value("Item", device, DEVICE_FIELDS))
		try:
			undo(device, so, row)
		except DeviceOnAnotherOrder:
			pass
		else:
			raise AssertionError("%s went through on %s while %s is out on %s" % (undo.__name__, so, device, holder))
		finally:
			frappe.db.rollback()
		after = (_state(so), frappe.db.get_value("Item", device, DEVICE_FIELDS))
		assert after == before, "%s: %s -> %s" % (undo.__name__, before, after)


def test_an_undo_goes_through_when_the_device_is_out_nowhere_else(cleanup):
	"""No reason asked, nothing else in the way: the button works as it did."""
	from nhk.api.order_undo import back_to_ready_for_pickup

	so, row, item = _undo_order(cleanup, "Picked Up")
	try:
		assert back_to_ready_for_pickup(item, so, row)
		frappe.db.commit()
	finally:
		frappe.db.rollback()

	assert frappe.db.get_value("Sales Order Item", row, "child_status") == "Ready for Pickup"
	assert frappe.db.get_value("Sales Order", so, "status") == "Ready for Pickup"


# ---------------------------------------------------------------------------
# a renewal is Active when it is submitted (.scratch/renewal-submits-active)
# ---------------------------------------------------------------------------

def _draft(status="Pending", rows=("Pending",), previous="SAL-ORD-TEST", order_type="Rental"):
	"""A draft as Duplicate or a hand-made order leaves it: the field defaults."""
	doc = frappe.new_doc("Sales Order")
	doc.update({"order_type": order_type, "previous_order_id": previous, "status": status})
	for child_status in rows:
		doc.append("items", {"item_code": "TEST", "child_status": child_status})
	return doc


def _statuses(doc):
	return doc.status, [row.child_status for row in doc.items]


def test_a_pending_renewal_is_submitted_active(cleanup):
	"""SAL-ORD-2026-15043, submitted Pending on 2026-12-08."""
	doc = _draft(rows=("Pending", "", None))
	start_renewal_active(doc)
	assert _statuses(doc) == ("Active", ["Active", "Active", "Active"]), _statuses(doc)


def test_a_renewal_in_any_status_before_delivery_is_submitted_active(cleanup):
	for status in ("Draft", "Pending", "Approved", "Rental Device Assigned", "Ready for Delivery", "DISPATCHED", ""):
		doc = _draft(status=status, rows=(status,))
		start_renewal_active(doc)
		assert _statuses(doc) == ("Active", ["Active"]), (status, _statuses(doc))


def test_a_hand_made_renewal_is_marked_renewed(cleanup):
	"""Without `is_renewed` the fork's on_submit leaves the devices on the previous order."""
	doc = _draft()
	doc.is_renewed = 0
	start_renewal_active(doc)
	assert doc.is_renewed == 1, doc.is_renewed


def test_a_renewal_made_by_renew_is_unchanged(cleanup):
	"""`create_renewal_order` already sets Active; a row past delivery is not reset."""
	doc = _draft(status="Active", rows=("Active", "Picked Up"))
	start_renewal_active(doc)
	assert _statuses(doc) == ("Active", ["Active", "Picked Up"]), _statuses(doc)


def test_a_new_rental_order_stays_pending(cleanup):
	doc = _draft(previous=None)
	start_renewal_active(doc)
	assert _statuses(doc) == ("Pending", ["Pending"]), _statuses(doc)
	assert not doc.is_renewed, doc.is_renewed


def test_an_order_that_is_not_a_rental_is_left_alone(cleanup):
	doc = _draft(order_type="Sales")
	start_renewal_active(doc)
	assert _statuses(doc) == ("Pending", ["Pending"]), _statuses(doc)


def test_the_device_check_runs_before_the_renewal_is_made_active(cleanup):
	"""A refused renewal stops at the device check, before its status is touched."""
	hooks = frappe.get_hooks("doc_events")["Sales Order"]["before_submit"]
	check = "nhk.api.order_steps.refuse_renewing_a_device_not_out"
	start = "nhk.api.order_steps.start_renewal_active"
	assert start in hooks and hooks.index(check) < hooks.index(start), hooks

if __name__ == "__main__":
	import harness

	raise SystemExit(harness.run(sys.modules[__name__]))
