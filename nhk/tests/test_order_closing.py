"""Renewing, closing or cancelling a rental leaves nothing behind (`nhk.api.order_closing`):
its rows are finished, its open replacement visits cancelled, its devices freed where safe.
And a finished order's stale row no longer holds a device (`nhk.api.order_steps`).

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_order_closing.py

The orders and devices are real and put back afterwards. Renewing is tested by the save the
fork makes on the previous order (`update_sales_order_status`), not by submitting a renewal,
which would message the patient. The real cancel runs inside a savepoint and is rolled back.
"""

import sys

import frappe

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from test_replacement import _item, _order, _row
from test_replacement_visit import _forget, _schedule

VISIT = "Technician Visit Entry"


def _rental(cleanup, status="Active", link=True):
	"""`_order`, not a renewal, its device Rented Out on it: (order, row, device, spares)."""
	so, row, device, spares = _order(cleanup, status)
	for field in ("previous_order_id", "is_renewed", "item_name", "submitted_date"):
		cleanup.restore("Sales Order", so, field)
	frappe.db.set_value("Sales Order", so, {"previous_order_id": None, "is_renewed": 0}, update_modified=False)
	_hold(device, so if link else "", "Rented Out" if status in ("Active", "Picked Up") else "Reserved")
	return so, row, device, spares


def _hold(device, so, status):
	frappe.db.set_value("Item", device, {"status": status, "custom_sales_order_id": so}, update_modified=False)


def _other(cleanup, not_these, status, device, child_status="Active"):
	"""Another one-row rental, made to be `status` with `device` on its row as `child_status`."""
	so, row, rental = frappe.db.sql(
		"""
		select so.name, soi.name, so.master_order_id from `tabSales Order` so
		join `tabSales Order Item` soi on soi.parent = so.name
		where so.docstatus = 1 and so.order_type = 'Rental' and so.status = 'Submitted to Office' and so.name not in %s
		  and (select count(*) from `tabSales Order Item` x where x.parent = so.name) = 1
		order by so.creation limit 1
		""",
		(not_these,),
	)[0]
	cleanup.restore("Sales Order", so, "status")
	for field in ("child_status", "item_code"):
		cleanup.restore("Sales Order Item", row, field)
	frappe.db.set_value("Sales Order", so, "status", status, update_modified=False)
	frappe.db.set_value("Sales Order Item", row, {"child_status": child_status, "item_code": device},
						update_modified=False)
	return so, row


def _finish(cleanup, so, status, devices=()):
	"""The save every one of the fork's buttons makes."""
	doc = frappe.get_doc("Sales Order", so)
	doc.status = status
	try:
		doc.save(ignore_permissions=True)
	finally:
		_drop_trail(cleanup, so, devices)
	return doc


def _drop_trail(cleanup, so, devices=()):
	for doctype, field in (("Version", "docname"), ("Comment", "reference_name")):
		for name in frappe.get_all(doctype, filters={field: ("in", [so, *devices]),
													 "creation": (">=", cleanup.since)}, pluck="name"):
			cleanup.add(doctype, name)


def _comments(doctype, name, since):
	return " ".join(frappe.get_all("Comment", filters={
		"reference_doctype": doctype, "reference_name": name, "creation": (">=", since)}, pluck="content"))


def _shown():
	return " ".join(str(m.get("message")) for m in frappe.get_message_log())


# ---------------------------------------------------------------------------
# a finished order holds nothing
# ---------------------------------------------------------------------------


def test_a_finished_orders_stale_row_does_not_hold_the_device(cleanup):
	"""SAL-ORD-2026-04153: Submitted to Office since June, its row Active, refused a device in stock."""
	from nhk.api.order_steps import CLOSED, device_out_elsewhere

	so, _row_name, _device, spares = _order(cleanup, "Active")
	other, _other_row = _other(cleanup, (so,), "Active", spares[0])
	for status in ("Active", "Partially Closed", "On Hold"):
		frappe.db.set_value("Sales Order", other, "status", status, update_modified=False)
		out = device_out_elsewhere(spares[0], so)
		assert out and out.name == other, (status, out)
	for status in CLOSED:
		frappe.db.set_value("Sales Order", other, "status", status, update_modified=False)
		assert device_out_elsewhere(spares[0], so) is None, status


def test_a_device_can_be_scheduled_despite_a_finished_orders_stale_row(cleanup):
	so, row, _device, spares = _order(cleanup, "Active")
	_other(cleanup, (so,), "Rental SO Completed", spares[0])
	assert _schedule(cleanup, so, row, spares[0])["name"]


# ---------------------------------------------------------------------------
# open replacement visits
# ---------------------------------------------------------------------------


def test_finishing_an_order_cancels_its_open_replacement_and_frees_the_device(cleanup):
	"""CY-003, Reserved from 2 Dec for a replacement whose order had been renewed."""
	for status in ("RENEWED", "Submitted to Office", "Rental SO Completed", "Closed"):
		so, row, device, spares = _rental(cleanup)
		visit = _schedule(cleanup, so, row, spares[0])["name"]
		assert _item(spares[0]).status == "Reserved"
		_finish(cleanup, so, status, (device, *spares))
		_forget(cleanup, so, visit)

		assert frappe.db.get_value(VISIT, visit, ["status", "charges"]) == ("Closed", 0), status
		freed = _item(spares[0])
		assert (freed.status, freed.custom_sales_order_id or "") == ("Available", ""), (status, freed)
		for doctype, name in (("Sales Order", so), (VISIT, visit)):
			assert "was cancelled because" in _comments(doctype, name, cleanup.since), (status, doctype)
		assert visit in _shown(), "whoever finished the order is told on screen"
		frappe.clear_messages()


def test_a_finished_visit_is_left_alone(cleanup):
	so, row, device, spares = _rental(cleanup)
	visit = _schedule(cleanup, so, row, spares[0])["name"]
	frappe.db.set_value(VISIT, visit, "status", "Delivered", update_modified=False)
	_finish(cleanup, so, "Submitted to Office", (device, *spares))
	assert frappe.db.get_value(VISIT, visit, "status") == "Delivered"


def test_a_reserved_device_another_order_holds_is_not_freed(cleanup):
	so, row, device, spares = _rental(cleanup)
	visit = _schedule(cleanup, so, row, spares[0])["name"]
	_other(cleanup, (so,), "Approved", spares[0], "Approved")
	_finish(cleanup, so, "RENEWED", (device, *spares))
	_forget(cleanup, so, visit)
	assert frappe.db.get_value(VISIT, visit, "status") == "Closed"
	assert _item(spares[0]).status == "Reserved"


def _alerts(cleanup, assigner):
	"""Renew an order as Administrator with a replacement `assigner` gave out: (visit, order, who was told)."""
	from nhk.api import notify

	so, row, device, spares = _rental(cleanup)
	visit = _schedule(cleanup, so, row, spares[0])["name"]
	frappe.db.set_value(VISIT, visit, "assigned_by", assigner, update_modified=False)
	frappe.db.commit()

	told, real = [], notify._office_alert
	notify._office_alert = lambda to, subject, visit, response, reason: told.append((to, subject, response))
	frappe.flags.nhk_mute_notifications = False
	try:
		_finish(cleanup, so, "RENEWED", (device, *spares))
		assert not told, "told before the commit"
		frappe.db.commit()
	finally:
		frappe.flags.nhk_mute_notifications = True
		notify._office_alert = real
		_forget(cleanup, so, visit)
	return visit, so, told


def test_only_whoever_assigned_the_visit_is_alerted(cleanup):
	"""Owner, 29 Dec: not every NHK Admin."""
	assigner = frappe.get_all("User", filters={"enabled": 1, "name": ("not in", ("Administrator", "Guest"))},
							  pluck="name", limit=1)[0]
	visit, so, told = _alerts(cleanup, assigner)
	assert [(to, response) for to, _subject, response in told] == [(assigner, "Cancelled")], told
	assert visit in told[0][1] and so in told[0][1], told


def test_whoever_finishes_the_order_is_told_on_screen_not_alerted(cleanup):
	visit, _so, told = _alerts(cleanup, "Administrator")
	assert told == [], told
	assert visit in _shown(), _shown()


# ---------------------------------------------------------------------------
# rows and devices
# ---------------------------------------------------------------------------


def test_a_returned_order_closes_its_row_and_frees_its_device(cleanup):
	for status in ("Submitted to Office", "Rental SO Completed"):
		so, row, device, spares = _rental(cleanup)
		_finish(cleanup, so, status, (device,))
		assert _row(row).child_status == status, _row(row)
		got = _item(device)
		assert (got.status, got.customer_n or "", got.custom_sales_order_id or "") == ("Available", "", ""), got


def test_a_device_out_on_another_open_order_is_not_freed(cleanup):
	so, row, device, _spares = _rental(cleanup)
	other, _r = _other(cleanup, (so,), "Partially Closed", device)
	_finish(cleanup, so, "Submitted to Office", (device,))
	assert _row(row).child_status == "Submitted to Office"
	assert _item(device).status == "Rented Out"
	assert other in _shown(), _shown()


def test_a_device_linked_to_another_order_is_not_freed(cleanup):
	"""Its row here is finished; it went out again on another order whose row was corrected by hand."""
	so, row, device, _spares = _rental(cleanup)
	other, _r = _other(cleanup, (so,), "Active", device, "Submitted to Office")
	_hold(device, other, "Rented Out")
	_finish(cleanup, so, "Submitted to Office", (device,))
	got = _item(device)
	assert (got.status, got.custom_sales_order_id) == ("Rented Out", other), got


def test_a_closed_order_frees_only_a_device_that_has_not_left(cleanup):
	so, row, device, _spares = _rental(cleanup)
	_finish(cleanup, so, "Closed", (device,))
	assert _row(row).child_status == "Closed"
	got = _item(device)
	assert (got.status, got.custom_sales_order_id) == ("Rented Out", so), "with the patient: %s" % got
	assert "Device Check" in _shown(), _shown()

	so, row, device, _spares = _rental(cleanup, "Approved", link=False)
	_finish(cleanup, so, "Closed", (device,))
	assert _row(row).child_status == "Closed"
	assert _item(device).status == "Available"


def test_renewing_frees_no_device(cleanup):
	so, row, device, _spares = _rental(cleanup)
	_finish(cleanup, so, "RENEWED", (device,))
	assert _row(row).child_status == "Renewed"
	got = _item(device)
	assert (got.status, got.custom_sales_order_id) == ("Rented Out", so), got


def test_reopening_a_closed_order_opens_its_row_again(cleanup):
	so, row, device, _spares = _rental(cleanup)
	_finish(cleanup, so, "Closed", (device,))
	_finish(cleanup, so, "Pending", (device,))
	assert _row(row).child_status == "Active", "its device is still with the patient"

	_finish(cleanup, so, "Closed", (device,))
	_hold(device, "", "Available")
	_finish(cleanup, so, "Pending", (device,))
	assert _row(row).child_status == "Pending"


def test_other_saves_and_other_order_types_change_nothing(cleanup):
	so, row, device, _spares = _rental(cleanup)
	_finish(cleanup, so, "Partially Closed", (device,))
	assert _row(row).child_status == "Active" and _item(device).status == "Rented Out"


# ---------------------------------------------------------------------------
# cancelling
# ---------------------------------------------------------------------------


def _cancelled(so, check):
	"""Really cancel `so`, run `check`, and undo it. A commit on the way would keep the
	cancel, so it is refused."""
	def no_commit(*args, **kwargs):
		raise AssertionError("the cancel committed")

	doc = frappe.get_doc("Sales Order", so)
	# The real order may have submitted payments, which would refuse the cancel.
	doc.flags.ignore_links = True
	frappe.db.savepoint("cancel_test")
	commit, frappe.db.commit = frappe.db.commit, no_commit
	try:
		doc.cancel()
		check()
	finally:
		frappe.db.commit = commit
		frappe.db.rollback(save_point="cancel_test")
	assert frappe.db.get_value("Sales Order", so, "docstatus") == 1


def test_cancelling_frees_the_device_the_replacement_and_the_row(cleanup):
	so, row, device, spares = _rental(cleanup)
	visit = _schedule(cleanup, so, row, spares[0])["name"]

	def check():
		assert _row(row).child_status == "Cancelled"
		assert _item(device).status == "Available", _item(device)
		assert _item(spares[0]).status == "Available", _item(spares[0])
		assert frappe.db.get_value(VISIT, visit, "status") == "Closed"
		assert "set to Cancelled" in _comments(VISIT, visit, cleanup.since)

	_cancelled(so, check)


def test_cancelling_frees_a_device_reserved_without_a_link(cleanup):
	"""Approve reserves the device without naming the order on it."""
	so, _row_name, device, _spares = _rental(cleanup, "Approved", link=False)
	_cancelled(so, lambda: _same(_item(device).status, "Available"))


def test_cancelling_leaves_a_device_a_partially_closed_order_has_out(cleanup):
	"""The fork's own check ignored Partially Closed orders."""
	so, _row_name, device, _spares = _rental(cleanup)
	_other(cleanup, (so,), "Partially Closed", device)
	_cancelled(so, lambda: _same(_item(device).status, "Rented Out"))


def _same(got, want):
	assert got == want, (got, want)


def test_a_copy_of_a_cancelled_order_starts_pending(cleanup):
	"""Three quarters of cancelled orders are made again, often with Duplicate, which copies the row's status."""
	doc = frappe.new_doc("Sales Order")
	for status in ("Cancelled", "Closed", "Active", "Pending"):
		doc.append("items", {"item_code": "TEST", "child_status": status})
	for method in frappe.get_hooks("doc_events")["Sales Order"]["before_insert"]:
		frappe.get_attr(method)(doc)
	assert [r.child_status for r in doc.items] == ["Pending", "Pending", "Active", "Pending"]


if __name__ == "__main__":
	import harness

	raise SystemExit(harness.run(sys.modules[__name__]))
