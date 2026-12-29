"""Device Check: where a device really is, what disagrees, and the safe fixes.

A device's Item, its order rows, the orders and the visits each keep their own status.
When they disagreed, only a developer could put it right. The Device Check button on the
Item (`nhk/public/js/item.js`) shows an NHK Record Fixer all of them and what is wrong, and
offers a System Manager a fix only where the records themselves show it is safe (owner, 29 Dec). The
Devices to Check report lists the same findings for every device.

`findings` decides both what is wrong and which fix may be offered, and `fix` does only
what `findings` offers at that moment, so a fix can never run on a device that moved on
while the dialog was open. Nothing is offered when an open order has the device out: only
someone who has found the device can settle that.

The fixes (`FIXES`), each with a reason, kept as a comment on the Item and on the order or
visit it touched, with the old values:

* `cancel_visit`: a Replacement visit that can no longer be completed; frees its device.
* `release`: a device still linked to a finished order.
* `close_row`: a finished order's row that still says the device is out. The device is
  not touched.
* `set_available`: a device held by no order at all.

Setting a device Available asks the user to confirm it is in the office.
"""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import cint, cstr, escape_html, get_fullname

from nhk.api.order_closing import ROW_STATUS
from nhk.api.order_steps import CLOSED, DEVICE_OUT, ROW_DONE
from nhk.api.renewal_cancel import HELD, linked_orders

#: Who may correct a faulty record: System Manager only (owner, 29 Dec).
CORRECTOR = "System Manager"
#: Who may see faulty records and why: the role the owner grants for it, and System Manager.
VIEWERS = ("NHK Record Fixer", CORRECTOR)
VISIT = "Technician Visit Entry"

#: Rows whose device is with the patient or on its way back: its Item is Rented Out.
WITH_PATIENT = ("Active", "Ready for Pickup", "Picked Up")

#: Each fix: its button.
FIXES = {
	"cancel_visit": "Cancel the replacement visit",
	"release": "Release from the finished order",
	"close_row": "Clear the old order row",
	"set_available": "Set Available",
}


def assert_viewer():
	if set(VIEWERS).isdisjoint(frappe.get_roles()):
		frappe.throw(_("Only an NHK Record Fixer or a System Manager can see faulty records."), frappe.PermissionError)


def assert_corrector():
	if CORRECTOR not in frappe.get_roles():
		frappe.throw(_("Only a System Manager can correct faulty records."), frappe.PermissionError)


# ---------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------


#: What counts as a device here: a rental device, or any other Item that is held like one.
#: A replacement may reserve an Item of any type (`replacement.available_devices`).
_IS_DEVICE = """(i.device_type = 'Rental' or i.status in %(held)s or i.name in (
	select v.new_item from `tabTechnician Visit Entry` v where v.type = 'Replacement' and v.status = 'Assigned'))"""


def _load(item_code=None):
	"""The devices (or only `item_code`), each with what `findings` reads: the
	device's fields, `rows` (submitted order rows that are open or still say it is out),
	`visits` (open Replacement visits bringing it) and `linked` (the orders it names)."""
	one = " and i.name = %(item)s" if item_code else " and i.disabled = 0"
	devices = frappe.db.sql(
		f"""
		select i.name, i.item_name, i.status, i.customer_n, i.customer_name, i.custom_sales_order_id
		from `tabItem` i where {_IS_DEVICE} {one} order by i.name
		""",
		{"item": item_code, "held": HELD},
		as_dict=True,
	)
	rows, visits = defaultdict(list), defaultdict(list)
	for row in frappe.db.sql(
		f"""
		select soi.item_code, soi.name as row_name, soi.child_status, so.name as sales_order, so.status,
			so.customer_name, so.order_type, coalesce(nullif(so.master_order_id, ''), so.name) as rental
		from `tabSales Order` so join `tabSales Order Item` soi on soi.parent = so.name
		join `tabItem` i on i.name = soi.item_code
		where so.docstatus = 1 and {_IS_DEVICE} {one}
		  and (so.status not in %(closed)s or soi.child_status in %(out)s)
		order by so.creation desc
		""",
		{"item": item_code, "held": HELD, "closed": CLOSED, "out": DEVICE_OUT},
		as_dict=True,
	):
		rows[row.item_code].append(row)
	for visit in frappe.db.sql(
		"""
		select v.name, v.new_item, v.sales_order_id, v.technician_name, v.scheduled_datetime,
			so.docstatus, so.status, so.customer_name, vi.item_code as old_item,
			soi.child_status, soi.item_code as row_item
		from `tabTechnician Visit Entry` v
		left join `tabSales Order` so on so.name = v.sales_order_id
		left join `tabTechnician Visit Item` vi on vi.parent = v.name and vi.parenttype = 'Technician Visit Entry'
			and vi.idx = 1
		left join `tabSales Order Item` soi on soi.name = vi.sales_order_item and soi.parent = so.name
		where v.type = 'Replacement' and v.status = 'Assigned' and coalesce(v.new_item, '') != ''
		  and (%(item)s is null or v.new_item = %(item)s)
		order by v.creation desc
		""",
		{"item": item_code},
		as_dict=True,
	):
		visits[visit.new_item].append(visit)

	names = {o for d in devices for o in linked_orders(d.custom_sales_order_id)}
	orders = {o.name: o for o in frappe.get_all(
		"Sales Order", filters={"name": ("in", list(names) or [""])},
		fields=["name", "status", "docstatus", "customer_name"])}
	for device in devices:
		device.rows = rows[device.name]
		device.visits = visits[device.name]
		device.linked = [orders[o] for o in linked_orders(device.custom_sales_order_id) if o in orders]
	return devices


def _is_finished(order):
	return order.docstatus == 2 or order.status in CLOSED


def _why_stuck(visit, device):
	"""Why Replacement `visit` can no longer be completed (`replacement.complete_scheduled`
	would refuse it), or None."""
	if not visit.docstatus:
		return _("its order {0} is not a submitted order").format(visit.sales_order_id or _("(none)"))
	if visit.docstatus == 2 or visit.status in CLOSED:
		return _("{0} is {1}").format(
			visit.sales_order_id, _("Cancelled") if visit.docstatus == 2 else visit.status)
	if visit.child_status != "Active" or visit.row_item != visit.old_item:
		return _("{0} is no longer with the patient on {1}").format(
			visit.old_item or _("the old device"), visit.sales_order_id)
	if device.status != "Reserved" or device.custom_sales_order_id != visit.sales_order_id:
		return _("{0} is {1}, not reserved for {2}").format(device.name, device.status, visit.sales_order_id)
	return None


def findings(device):
	"""What disagrees about `device` (one of `_load`'s): a list of `problem` (a sentence),
	the `sales_order` or `visit` it is about, and the `fix` offered with its `target`, or
	None where someone has to find the device first."""
	found = []

	def add(problem, sales_order=None, visit=None, fix=None, target=None):
		found.append(frappe._dict(problem=problem, sales_order=sales_order, visit=visit, fix=fix, target=target,
			label=_(FIXES[fix]) if fix else None, asks_in_office=fix in ("release", "set_available") and device.status in HELD))

	stuck, live = [], []
	for visit in device.visits:
		visit.stuck = _why_stuck(visit, device)
		(stuck if visit.stuck else live).append(visit)
	for visit in stuck:
		add(_("Replacement visit {0} is open but can no longer be completed: {1}.").format(visit.name, visit.stuck),
			visit.sales_order_id, visit.name, "cancel_visit", visit.name)

	open_rows = [r for r in device.rows if r.status not in CLOSED and (
		r.child_status in DEVICE_OUT or (r.order_type == "Rental" and r.child_status not in ROW_DONE))]
	for row in device.rows:
		if row.status in CLOSED:
			add(_("{0} is {1}, but its row still says the device is {2}.").format(
				row.sales_order, row.status, row.child_status), row.sales_order, None, "close_row", row.row_name)

	out = [r for r in open_rows if r.child_status in DEVICE_OUT]
	if len({r.rental for r in out}) > 1:
		add(_("Out on more than one open order: {0}. Find the device, then correct the wrong order.").format(
			", ".join("%s (%s, %s)" % (r.sales_order, r.customer_name, r.child_status) for r in out)),
			out[0].sales_order)
	elif out:
		row = out[0]
		where = "%s (%s, %s)" % (row.sales_order, row.customer_name, row.child_status)
		if device.status not in HELD or (row.child_status in WITH_PATIENT and device.status != "Rented Out"):
			add(_("Reads {0}, but it is out on {1}. Check with the patient, then correct the device or the order.").format(
				device.status, where), row.sales_order)
		elif device.linked and row.child_status in WITH_PATIENT and row.sales_order not in [
				o.name for o in device.linked]:
			add(_("Linked to {0}, but it is out on {1}. Check which one has it.").format(
				device.custom_sales_order_id, where), row.sales_order)
	if out and live:
		add(_("Reserved for replacement {0} on {1} while it is out on {2}. Find the device first.").format(
			live[0].name, live[0].sales_order_id, out[0].sales_order), live[0].sales_order_id, live[0].name)

	# Held by nothing that is still open. A stuck visit's own fix frees it.
	if not open_rows and not device.visits:
		finished = next((o for o in device.linked if _is_finished(o)), None)
		still_open = any(not _is_finished(o) for o in device.linked)
		if finished and not still_open:
			status = _("Cancelled") if finished.docstatus == 2 else finished.status
			add(_("{0} on {1}, which is {2}. No open order has it.").format(device.status, finished.name, status),
				finished.name, None, "release", finished.name)
		elif device.status in HELD:
			add(_("{0}, but no open order or visit has it.").format(device.status),
				device.linked[0].name if device.linked else None, None, "set_available", device.name)
	return found


@frappe.whitelist()
def check(item_code):
	"""Everything the Device Check dialog shows for one device: `device`, every submitted
	order that lists it (`orders`), the open visits that reserve it (`visits`) and what is
	wrong with the fixes offered (`findings`)."""
	assert_viewer()
	device = _device(item_code)
	found = findings(device)
	return {
		"device": {k: device[k] for k in ("name", "item_name", "status", "customer_name", "custom_sales_order_id")},
		"orders": frappe.db.sql(
			"""
			select so.name, so.customer_name, so.status, soi.child_status, so.start_date, so.end_date
			from `tabSales Order Item` soi join `tabSales Order` so on so.name = soi.parent
			where soi.item_code = %s and so.docstatus = 1
			order by so.status in %s, so.creation desc
			""",
			(device.name, CLOSED),
			as_dict=True,
		),
		"visits": [{
			"name": v.name, "sales_order": v.sales_order_id, "customer_name": v.customer_name,
			"technician_name": v.technician_name, "scheduled_datetime": v.scheduled_datetime,
			"old_item": v.old_item, "stuck": v.stuck,
		} for v in device.visits],
		"findings": found,
	}


def _device(item_code):
	found = _load(cstr(item_code)) if item_code else None
	if not found:
		frappe.throw(_("{0} is not a rental device, and nothing has it reserved or rented out.").format(item_code))
	return found[0]


def devices_to_check():
	"""Every finding on every device that is not disabled, for the report."""
	return [
		{"item_code": device.name, "item_name": device.item_name, "status": device.status, "problem": f.problem,
			"sales_order": f.sales_order, "visit": f.visit, "fix": f.label or _("Find the device first")}
		for device in _load() for f in findings(device)
	]


# ---------------------------------------------------------------------------
# fixing
# ---------------------------------------------------------------------------


@frappe.whitelist(methods=["POST"])
def fix(item_code, action, target, reason, in_office=0):
	"""Do one fix `check` offered: `action` (a key of `FIXES`) on its `target`. Refused
	unless it is still offered now. Returns the device checked again."""
	assert_corrector()
	reason = cstr(reason).strip()
	if not reason:
		frappe.throw(_("Give a reason."))

	# The request has read the database already; start again, so that after waiting for
	# the lock the checks below read what the other user saved.
	frappe.db.commit()
	frappe.db.sql("select name from `tabItem` where name = %s for update", item_code)
	device = _device(item_code)
	offered = next((f for f in findings(device) if f.fix == action and f.target == target), None)
	if not offered:
		frappe.throw(_("{0} has changed, or this fix is not safe for it. Run Device Check again.").format(item_code))
	if offered.asks_in_office and not cint(in_office):
		frappe.throw(_("Confirm that {0} is in the office.").format(item_code))

	_ACTIONS[action](device, offered, reason)
	return check(item_code)


def _cancel_visit(device, offered, reason):
	from nhk.api.replacement import call_off

	text = call_off(
		frappe.get_doc(VISIT, offered.target),
		_("Device Check by {0}: replacement {1} cancelled, because {2}.").format(
			_me(), offered.target, next(v.stuck for v in device.visits if v.name == offered.target)),
		_("Reason: {0}").format(reason),
	)
	_comment(text, ("Item", device.name))


def _free(device, offered, reason):
	"""`release` and `set_available`: the device leaves its order. One that is not held
	(Damaged, say) keeps its status and loses only the old link."""
	status = "Available" if device.status in HELD else device.status
	frappe.db.set_value("Item", device.name, {
		"status": status, "customer_n": "", "customer_name": "", "custom_sales_order_id": ""})
	done = _("set Available, confirmed in the office") if status != device.status else _("released from its old order")
	text = _("Device Check by {0}: {1} {2}. It was {3}, customer {4}, order {5}. Reason: {6}").format(
		_me(), device.name, done, device.status, device.customer_name or device.customer_n or _("none"),
		device.custom_sales_order_id or _("none"), reason)
	_comment(text, ("Item", device.name), *(("Sales Order", o.name) for o in device.linked))


def _close_row(device, offered, reason):
	row = next(r for r in device.rows if r.row_name == offered.target)
	status = ROW_STATUS[row.status]
	frappe.db.set_value("Sales Order Item", row.row_name, "child_status", status, update_modified=False)
	text = _("Device Check by {0}: the row of {1} on {2} set from {3} to {4}. The device was not changed. Reason: {5}").format(
		_me(), device.name, row.sales_order, row.child_status, status, reason)
	_comment(text, ("Item", device.name), ("Sales Order", row.sales_order))


_ACTIONS = {"cancel_visit": _cancel_visit, "release": _free, "set_available": _free, "close_row": _close_row}


def _me():
	return get_fullname(frappe.session.user)


def _comment(text, *records):
	for doctype, name in records:
		frappe.get_doc(doctype, name).add_comment("Comment", escape_html(text))
