"""Device Check on the Item, and the Devices to Check list (`nhk.api.device_check`).

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_device_check.py

The device, orders and visits are real, made to disagree and put back afterwards.
"""

import json
import sys

import frappe

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from nhk.api import device_check
from nhk.api.order_steps import CLOSED, DEVICE_OUT
from test_order_closing import VISIT, _comments, _drop_trail, _hold, _other, _rental
from test_renewal_cancel import _spare as _rental_spare
from test_replacement import ITEM_FIELDS, _item, _refused, _row
from test_replacement_visit import _forget, _schedule

REASON = "Found on the shelf"


def _found(code):
	return device_check.check(code)["findings"]


def _fixes(code):
	return [(f.fix, f.target) for f in _found(code)]


def _fix(cleanup, code, action, target, orders=(), **kwargs):
	kwargs.setdefault("reason", REASON)
	try:
		return device_check.fix(code, action, target, **kwargs)
	finally:
		for so in orders or (code,):
			_drop_trail(cleanup, so, (code,))


def _user(having, without=()):
	"""An enabled login with role `having` and none of `without`."""
	return next(u for u in frappe.get_all("Has Role", filters={"role": having, "parenttype": "User"}, pluck="parent")
		if u not in ("Administrator", "Guest") and frappe.db.get_value("User", u, "enabled")
		and not set(frappe.get_roles(u)) & set(without))


def _open_rental(cleanup):
	"""(open order, its row, its device, a rental device nothing holds)."""
	so, row, device, _spares = _rental(cleanup)
	spare = _rental_spare(device)
	for field in ITEM_FIELDS:
		cleanup.restore("Item", spare, field)
	# An old order's stale row on it would be one more finding.
	for name in frappe.db.sql_list(
		"""select soi.name from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
		where soi.item_code = %s and so.docstatus = 1 and so.status in %s and soi.child_status in %s""",
		(spare, CLOSED, DEVICE_OUT),
	):
		cleanup.restore("Sales Order Item", name, "child_status")
		frappe.db.set_value("Sales Order Item", name, "child_status", "Renewed", update_modified=False)
	return so, row, device, spare


def _spare(cleanup):
	so, row, _device, spare = _open_rental(cleanup)
	return so, row, spare


# ---------------------------------------------------------------------------
# who, and what is shown
# ---------------------------------------------------------------------------


def test_only_the_roles_may_check_and_only_a_system_manager_fix(cleanup):
	"""Not an NHK Admin (owner, 29 Dec). A Record Fixer, who may only look: `test_faulty_records`."""
	_so, _row_name, device, _spares = _rental(cleanup)
	other = _user("NHK Admin", without=device_check.VIEWERS)
	admin = _user("System Manager")
	for user, allowed in ((other, False), (admin, True)):
		frappe.set_user(user)
		try:
			for call in (lambda: device_check.check(device),
						 lambda: device_check.fix(device, "set_available", device, REASON, 1)):
				try:
					call()
				except frappe.PermissionError:
					assert not allowed, user
				except frappe.ValidationError:
					assert allowed, user  # nothing to fix on it
				else:
					assert allowed, user
		finally:
			frappe.set_user("Administrator")


def test_a_device_that_agrees_has_nothing_to_fix(cleanup):
	so, _row_name, device, spare = _open_rental(cleanup)
	shown = device_check.check(device)
	assert shown["device"]["status"] == "Rented Out" and shown["device"]["custom_sales_order_id"] == so
	assert ("Active", "Active") in [(o.status, o.child_status) for o in shown["orders"] if o.name == so], shown
	assert not [f for f in shown["findings"] if f.sales_order == so], shown["findings"]
	assert _found(spare) == [], _found(spare)


def test_every_submitted_order_is_listed_with_its_row(cleanup):
	_so, _row_name, device, _spares = _rental(cleanup)
	listed = {o.name for o in device_check.check(device)["orders"]}
	assert listed == set(frappe.db.sql_list(
		"""select so.name from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
		where soi.item_code = %s and so.docstatus = 1""", device))


def test_an_item_that_is_no_device_is_refused_until_something_holds_it(cleanup):
	"""A replacement may reserve an Item of any type, and it gets stuck the same way."""
	item = frappe.db.get_value("Item", {"device_type": "Sales", "status": "Available", "disabled": 0}, "name")
	assert _refused(device_check.check, item) and _refused(device_check.check, "NO-SUCH-ITEM")
	cleanup.restore("Item", item, "status")
	cleanup.restore("Item", item, "custom_sales_order_id")
	_hold(item, "", "Reserved")
	device_check.check(item)
	assert item in {d.name for d in device_check._load()}


# ---------------------------------------------------------------------------
# a stuck replacement visit
# ---------------------------------------------------------------------------


def test_a_stuck_visit_is_cancelled_and_its_device_freed(cleanup):
	so, row, _device, spare = _open_rental(cleanup)
	visit = _schedule(cleanup, so, row, spare)["name"]
	shown = device_check.check(spare)
	assert [v["name"] for v in shown["visits"]] == [visit] and not shown["findings"], "a live visit is not stuck"
	assert _refused(device_check.fix, spare, "cancel_visit", visit, REASON), "cancelled a live visit"

	# Left as orders were before the clean-up: finished, the visit still open.
	frappe.db.set_value("Sales Order", so, "status", "RENEWED", update_modified=False)
	assert _fixes(spare) == [("cancel_visit", visit)], _found(spare)
	try:
		after = _fix(cleanup, spare, "cancel_visit", visit)
	finally:
		_forget(cleanup, so, visit)

	assert after["findings"] == [] and after["visits"] == []
	assert frappe.db.get_value(VISIT, visit, ["status", "charges"]) == ("Closed", 0)
	assert _item(spare).status == "Available"
	for doctype, name in (("Item", spare), ("Sales Order", so), (VISIT, visit)):
		assert REASON in _comments(doctype, name, cleanup.since), doctype


def test_a_visit_whose_old_device_was_collected_is_stuck(cleanup):
	so, row, _device, spare = _open_rental(cleanup)
	visit = _schedule(cleanup, so, row, spare)["name"]
	frappe.db.set_value("Sales Order Item", row, "child_status", "Submitted to Office", update_modified=False)
	assert _fixes(spare) == [("cancel_visit", visit)], _found(spare)


# ---------------------------------------------------------------------------
# held by a finished order, or by none
# ---------------------------------------------------------------------------


def test_a_device_on_a_finished_order_is_released_once_it_is_in_the_office(cleanup):
	so, _row_name, device = _spare(cleanup)
	finished, row = _other(cleanup, (so,), "Closed", "", "Closed")
	_hold(device, finished, "Rented Out")
	assert _fixes(device) == [("release", finished)], _found(device)

	assert _refused(_fix, cleanup, device, "release", finished), "released without the office confirming"
	assert _refused(_fix, cleanup, device, "release", finished, reason=" ", in_office=1), "no reason"
	assert _item(device).status == "Rented Out"
	_fix(cleanup, device, "release", finished, (finished,), in_office=1)

	got = _item(device)
	assert (got.status, got.custom_sales_order_id, got.customer_n) == ("Available", "", ""), got
	for doctype, name in (("Item", device), ("Sales Order", finished)):
		text = _comments(doctype, name, cleanup.since)
		assert REASON in text and "Rented Out" in text and finished in text, (doctype, text)
	assert _found(device) == []


def test_a_device_on_a_cancelled_order_is_released(cleanup):
	_so, _row_name, device = _spare(cleanup)
	cancelled = frappe.db.get_value("Sales Order", {"docstatus": 2, "order_type": "Rental"}, "name")
	_hold(device, cancelled, "Reserved")
	assert _fixes(device) == [("release", cancelled)], _found(device)
	_fix(cleanup, device, "release", cancelled, (cancelled,), in_office=1)
	assert _item(device).status == "Available"


def test_a_damaged_device_loses_only_the_old_link(cleanup):
	so, _row_name, device = _spare(cleanup)
	finished, _r = _other(cleanup, (so,), "Submitted to Office", "", "Submitted to Office")
	_hold(device, finished, "Damaged")
	assert _fixes(device) == [("release", finished)]
	_fix(cleanup, device, "release", finished, (finished,))
	got = _item(device)
	assert (got.status, got.custom_sales_order_id) == ("Damaged", ""), got


def test_a_device_held_by_nothing_is_set_available(cleanup):
	_so, _row_name, device = _spare(cleanup)
	for status in ("Reserved", "Pre Reserved", "Rented Out"):
		_hold(device, "", status)
		assert _fixes(device) == [("set_available", device)], (status, _found(device))
		assert _refused(_fix, cleanup, device, "set_available", device), "no confirmation"
		_fix(cleanup, device, "set_available", device, in_office=1)
		assert _item(device).status == "Available", status
	assert REASON in _comments("Item", device, cleanup.since)


def test_nothing_frees_a_device_an_open_order_has(cleanup):
	so, _row_name, device = _spare(cleanup)
	for order_status, row_status in (("Active", "Active"), ("Partially Closed", "Picked Up"), ("Approved", "Approved")):
		_other(cleanup, (so,), order_status, device, row_status)
		for held in ("Rented Out", "Reserved"):
			_hold(device, "", held)
			assert not [f for f in _found(device) if f.fix], (order_status, _found(device))
			assert _refused(_fix, cleanup, device, "set_available", device, in_office=1)
		assert _item(device).status == "Reserved"


# ---------------------------------------------------------------------------
# rows, and what has no button
# ---------------------------------------------------------------------------


def test_a_finished_orders_stale_row_is_cleared_and_the_device_left(cleanup):
	so, _row_name, device = _spare(cleanup)
	for status, row_status in (("RENEWED", "Renewed"), ("Submitted to Office",) * 2, ("Rental SO Completed",) * 2):
		finished, row = _other(cleanup, (so,), status, device)
		before = _item(device)
		assert _fixes(device) == [("close_row", row)], _found(device)
		_fix(cleanup, device, "close_row", row, (finished,))
		assert _row(row).child_status == row_status
		assert _item(device) == before, "the device was changed"
		assert REASON in _comments("Sales Order", finished, cleanup.since)
		assert _refused(_fix, cleanup, device, "close_row", row), "fixed twice"


def test_a_device_out_on_two_orders_has_no_button(cleanup):
	so, _row_name, device, _spares = _rental(cleanup)
	other, _r = _other(cleanup, (so,), "Active", device)
	found = _found(device)
	assert found and not [f for f in found if f.fix], found
	assert any(so in f.problem and other in f.problem for f in found), found


def test_a_device_that_reads_available_while_out_has_no_button(cleanup):
	so, _row_name, device, _spares = _rental(cleanup)
	_hold(device, so, "Available")
	found = _found(device)
	assert found and not [f for f in found if f.fix], found
	assert any("Reads Available" in f.problem and so in f.problem for f in found), found


# ---------------------------------------------------------------------------
# the daily list
# ---------------------------------------------------------------------------


def test_the_list_shows_what_each_devices_check_shows(cleanup):
	from nhk.nhk.report.devices_to_check.devices_to_check import execute

	so, _row_name, device = _spare(cleanup)
	finished, _r = _other(cleanup, (so,), "Closed", "", "Closed")
	_hold(device, finished, "Rented Out")

	columns, rows = execute()
	assert {c["fieldname"] for c in columns} == set(rows[0]), rows[0]
	mine = [r for r in rows if r["item_code"] == device]
	assert [(r["fix"], r["sales_order"]) for r in mine] == [("Release from the finished order", finished)], mine
	# Spread over the list; every device would take long.
	codes = sorted({r["item_code"] for r in rows})
	for code in codes[:: max(1, len(codes) // 10)]:
		assert [r["problem"] for r in rows if r["item_code"] == code] == [f.problem for f in _found(code)], code


def test_the_app_ships_the_report_for_its_viewers(cleanup):
	path = frappe.get_app_path("nhk", "nhk", "report", "devices_to_check", "devices_to_check.json")
	report = json.load(open(path))
	assert (report["ref_doctype"], [r["role"] for r in report["roles"]]) == ("Item", list(device_check.VIEWERS))


def test_the_item_form_loads_the_button_and_calls_real_methods(cleanup):
	assert "public/js/item.js" in frappe.get_hooks("doctype_js")["Item"]
	script = open(frappe.get_app_path("nhk", "public", "js", "item.js")).read()
	for method in ("check", "fix"):
		assert '"nhk.api.device_check.%s"' % method in script
		assert getattr(device_check, method) in frappe.whitelisted


if __name__ == "__main__":
	import harness

	raise SystemExit(harness.run(sys.modules[__name__]))
