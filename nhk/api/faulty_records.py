"""Faulty Records: every record the office may have to correct, why, and the safe fix.

The desk workspace of the same name (its Custom HTML Block) and the Faulty Records report
both read `records`, one `kind` at a time (`KINDS`). NHK Record Fixers and
System Managers may see them; only a System Manager may run a fix (`device_check`; owner, 29 Dec).

Each record carries `search_text`: the item codes and names, Sales Orders and customer names it is about,
which the search box on the workspace and the report's Search filter look in (`matches`).

* `devices`: a device whose status disagrees with its orders and visits. The findings and
  fixes are Device Check's (`nhk.api.device_check`).
* `visits`: a Replacement visit still open `OVERDUE_DAYS` or more after its slot, holding its
  new device Reserved. Fix: cancel it, which frees the device.
* `gst`: a submitted Sales Order with a GST item but no tax lines, so it was billed without
  GST. Orders from the order form were made that way until 28 Dec (ESS T-0008158). Fix: add
  the tax template and recompute what the order's totals feed.
* `item_name`: a submitted Sales Order whose header Item Name, which the order list shows, is
  not what its rows say. A replacement changes the row and not the header, and so does renaming
  an Item. Fix: write it again from the rows.

As in Device Check, `fix` finds the record's fault again under a lock and does only what is
offered at that moment, and the reason is kept as a comment with the old values.
"""

import json

import frappe
from frappe import _
from frappe.utils import add_days, cstr, date_diff, flt, fmt_money, format_date, today

from nhk.api import device_check
from nhk.api.device_check import assert_corrector, assert_viewer

ORDER = "Sales Order"
VISIT = "Technician Visit Entry"

#: Days after its slot's day from which an open Replacement visit is a faulty record.
OVERDUE_DAYS = 2

KINDS = {
	"devices": "Devices",
	"visits": "Overdue replacements",
	"gst": "Orders without GST",
	"item_name": "Wrong Item Name",
}


def _record(name, problem, fix=None, target=None, label=None, search=(), **more):
	"""One faulty record as the workspace and the report show it. `search`: what it can be found by."""
	return frappe._dict({"name": name, "problem": problem, "fix": fix, "target": target, "label": label,
		"asks_in_office": False, "status": None, "sales_order": None, "customer_name": None, "technician": None,
		"visit": None, "search_text": "\n".join(dict.fromkeys(_plain(s) for s in (name, *search) if s)), **more})


def _plain(text):
	"""`text` as searched: any case, any spacing."""
	return " ".join(cstr(text).lower().split())


def matches(record, search):
	"""Whether `search` is part of any one thing `record` can be found by. The workspace does the same in the
	browser, on `search_text`."""
	return _plain(search) in record["search_text"]


# ---------------------------------------------------------------------------
# finding
# ---------------------------------------------------------------------------


@frappe.whitelist()
def records(kind, search=None):
	"""The faulty records of one `kind`: each its `name`, `doctype`, the `problem` in words, and the `fix`
	offered (with its `target` and button `label`) or None. With `search`, only those it `matches`."""
	assert_viewer()
	doctype, find, _fix = _kind(kind)
	return [{**r, "kind": kind, "doctype": doctype} for r in find() if matches(r, search)]


def _devices():
	found = []
	for device in device_check._load():
		# Every order the device is tied to, and its customer.
		customers = {r.sales_order: r.customer_name for r in device.rows}
		customers.update({v.sales_order_id: v.customer_name for v in device.visits})
		customers.update({o.name: o.customer_name for o in device.linked})
		about = (device.item_name, device.customer_name, *customers, *customers.values())
		for f in device_check.findings(device):
			found.append(_record(device.name, f.problem, f.fix, f.target, f.label, about,
				asks_in_office=f.asks_in_office, status=device.status, sales_order=f.sales_order, visit=f.visit,
				customer_name=customers.get(f.sales_order)))
	return found


def _visits(name=None):
	found = []
	for v in frappe.db.sql(
		"""
		select v.name, v.new_item, v.sales_order_id, v.technician_id, v.technician_name, v.slot,
			coalesce(v.scheduled_datetime, v.creation) as due, so.customer_name, i.status as device_status,
			i.item_name as new_name, vi.item_code as old_item, old.item_name as old_name,
			(select c.name from `tabTechnician Check In` c where c.visit_entry = v.name and c.kind = 'Visit'
				and c.closed_at is null limit 1) as checkin
		from `tabTechnician Visit Entry` v
		left join `tabSales Order` so on so.name = v.sales_order_id
		left join `tabItem` i on i.name = v.new_item
		left join `tabTechnician Visit Item` vi on vi.parent = v.name and vi.parenttype = 'Technician Visit Entry'
			and vi.idx = 1
		left join `tabItem` old on old.name = vi.item_code
		where v.type = 'Replacement' and v.status = 'Assigned'
		  and date(coalesce(v.scheduled_datetime, v.creation)) <= %(due)s
		  and (%(name)s is null or v.name = %(name)s)
		order by due
		""",
		{"due": add_days(today(), -OVERDUE_DAYS), "name": name},
		as_dict=True,
	):
		problem = _("Replacement still open {0} days after its slot ({1}{2}). New device {3} is {4}.").format(
			date_diff(today(), v.due), format_date(v.due, "dd MMM yyyy"), ", " + _(v.slot) if v.slot else "",
			v.new_item or _("(none)"), v.device_status or _("not found"))
		if v.checkin:
			# Someone may be standing at the patient's door with it.
			problem += " " + _("The technician has arrived and not checked out; settle that first.")
		fix = (None,) * 3 if v.checkin else ("cancel_visit", v.name, _("Cancel Replacement"))
		about = (v.new_item, v.new_name, v.old_item, v.old_name, v.sales_order_id, v.customer_name)
		found.append(_record(v.name, problem, *fix, about, status="Assigned", sales_order=v.sales_order_id, visit=v.name,
			customer_name=v.customer_name, technician=v.technician_name or v.technician_id))
	return found


def _gst(name=None):
	lines = frappe.db.sql(
		"""
		select so.name, so.status, so.customer_name, so.currency, so.rounded_total, so.per_billed, soi.item_code,
			soi.item_tax_rate, soi.net_amount
		from `tabSales Order` so join `tabSales Order Item` soi on soi.parent = so.name and soi.parenttype = 'Sales Order'
		left join `tabSales Taxes and Charges` t on t.parent = so.name and t.parenttype = 'Sales Order'
		where so.docstatus = 1 and t.name is null and soi.net_amount > 0
		  and (%(name)s is null or so.name = %(name)s)
		order by so.creation desc, soi.idx
		""",
		{"name": name},
		as_dict=True,
	)
	orders = {}
	for line in lines:
		if any(flt(rate) for rate in json.loads(line.item_tax_rate or "{}").values()):
			orders.setdefault(line.name, (line, []))[1].append(line.item_code)

	# Every item of the order, not only the taxed ones, to be found by.
	rows = {}
	for row in frappe.get_all("Sales Order Item", filters={"parent": ("in", list(orders) or [""]),
			"parenttype": ORDER}, fields=["parent", "item_code", "item_name"]):
		rows.setdefault(row.parent, []).extend((row.item_code, row.item_name))

	found = []
	for order, items in orders.values():
		problem = _("GST item {0}, but no tax lines: the order was billed without GST.").format(", ".join(items))
		invoice = _invoice_of(order.name)
		fix = (None,) * 3
		if invoice or flt(order.per_billed):
			problem += " " + _("It is already invoiced ({0}), so accounts must correct it.").format(
				invoice or _("partly billed"))
		else:
			try:
				doc = _with_taxes(order.name)
			except Exception as exc:
				problem += " " + _("The GST cannot be added here: {0}").format(cstr(exc))
			else:
				problem += " " + _("Total {0} becomes {1}; balance to pay {2}.").format(
					_money(order.rounded_total, order), _money(doc.rounded_total, order),
					_money(doc.balance_amount, order))
				# The new total is the target: if it is another by the time it is pressed, the fix is refused.
				fix = ("add_gst", cstr(doc.rounded_total), _("Add GST"))
		about = (order.customer_name, *rows[order.name])
		found.append(_record(order.name, problem, *fix, about, status=order.status, sales_order=order.name,
			customer_name=order.customer_name))
	return found


def _item_name(name=None):
	one = " and so.name = %(name)s" if name else ""
	orders, rows = {}, {}
	for r in frappe.db.sql(
		f"""
		select so.name, so.item_name as header, so.status, so.customer_name, soi.item_name, soi.item_code
		from `tabSales Order` so join `tabSales Order Item` soi on soi.parent = so.name and soi.parenttype = 'Sales Order'
		where so.docstatus = 1 {one} order by so.creation desc, soi.idx
		""",
		{"name": name},
		as_dict=True,
	):
		orders.setdefault(r.name, r)
		# As the fork writes it (`SalesOrder.update_item_names`).
		rows.setdefault(r.name, []).append(f"{r.item_name} ({r.item_code})")
	found = [
		_record(o.name, _("The order shows {0}, but its rows say {1}.").format(
			o.header or _("no item"), ", ".join(rows[o.name])),
			"rebuild_item_name", ", ".join(rows[o.name]), _("Correct Item Name"),
			(o.customer_name, o.header, *rows[o.name]),
			status=o.status, sales_order=o.name, customer_name=o.customer_name)
		for o in orders.values() if (o.header or "") != ", ".join(rows[o.name])
	]
	# The orders still being worked on first; the rest stay newest first.
	return sorted(found, key=lambda r: r.status in device_check.CLOSED)


# ---------------------------------------------------------------------------
# GST
# ---------------------------------------------------------------------------


def _money(amount, order):
	return fmt_money(amount, currency=order.currency)


def _invoice_of(order):
	"""A Sales Invoice, draft or submitted, made from `order`."""
	return frappe.db.get_value("Sales Invoice Item", {"sales_order": order, "docstatus": ("<", 2)}, "parent")


def _with_taxes(name):
	"""Order `name` with its tax lines and every amount that follows from them, in memory only.

	The template is the order's own, else the company's default. ERPNext computes the totals, the payment
	schedule and the words; the rest are the fork's fields, which only its `validate` and payment functions
	set (`validate_and_update_payment_and_security_deposit_status`). Refused if anything but the tax would change.
	"""
	doc = frappe.get_doc(ORDER, name)
	before = [(flt(r.rate), flt(r.net_amount)) for r in doc.items]

	doc.taxes_and_charges = doc.taxes_and_charges or frappe.db.get_value(
		"Sales Taxes and Charges Template", {"is_default": 1, "disabled": 0, "company": doc.company})
	if not doc.taxes_and_charges:
		frappe.throw(_("{0} has no default Sales Taxes and Charges Template.").format(doc.company))
	doc.append_taxes_from_master()
	doc.calculate_taxes_and_totals()
	if [(flt(r.rate), flt(r.net_amount)) for r in doc.items] != before:
		frappe.throw(_("recalculating would also change the item rates"))
	if not flt(doc.total_taxes_and_charges):
		frappe.throw(_("{0} gives no tax on its items").format(doc.taxes_and_charges))
	doc.set_payment_schedule()
	doc.set_total_in_words()

	total, received = flt(doc.rounded_total or doc.grand_total), flt(doc.received_amount)
	deposit = flt(doc.security_deposit) if doc.order_type == "Rental" and not doc.is_renewed else 0
	doc.total_rental_amount = total + deposit
	doc.balance_amount = total - received
	doc.payment_status = "Paid" if total == received else "Partially Paid" if received else "UnPaid"
	return doc


# ---------------------------------------------------------------------------
# fixing
# ---------------------------------------------------------------------------


@frappe.whitelist(methods=["POST"])
def fix(kind, name, action, target, reason, in_office=0):
	"""Do the fix `records` offered for record `name`: its `action` on its `target`. Refused unless it is
	still offered now."""
	assert_corrector()
	doctype, find, run = _kind(kind)
	if kind == "devices":
		device_check.fix(name, action, target, reason, in_office)
		return

	reason = cstr(reason).strip()
	if not reason:
		frappe.throw(_("Give a reason."))
	# As in `device_check.fix`: start again, so the checks read what another user saved while this waited.
	frappe.db.commit()
	frappe.db.get_value(doctype, name, "name", for_update=True)
	record = next((r for r in find(name) if r.fix == action and cstr(r.target) == cstr(target)), None) if name else None
	if not record:
		frappe.throw(_("{0} has changed, or this fix is not safe for it. Refresh the list.").format(name))
	run(record, reason)


def _cancel_visit(record, reason):
	from nhk.api.replacement import call_off

	visit = frappe.get_doc(VISIT, record.name)
	text = call_off(visit, _("Faulty Records by {0}: replacement {1} cancelled. {2}").format(
		device_check._me(), record.name, record.problem), _("Reason: {0}").format(reason))
	if frappe.db.exists("Item", visit.new_item):
		device_check._comment(text, ("Item", visit.new_item))


#: What `_add_gst` changes on the order, kept in its comment.
GST_FIELDS = ("grand_total", "rounded_total", "total_rental_amount", "balance_amount", "payment_status")


def _add_gst(record, reason):
	old = frappe.db.get_value(ORDER, record.name, [*GST_FIELDS, "custom_razorpay_payment_url"], as_dict=True)
	doc = _with_taxes(record.name)
	# Written without `save`: the tax fields may not change after submit, and the fork's save hooks have
	# nothing to do here. The same writes as the two orders corrected by hand on 28 Dec.
	doc.modified, doc.modified_by = frappe.utils.now(), frappe.session.user
	doc.db_update()
	for row in doc.items:
		row.db_update()
	for table in ("taxes", "payment_schedule"):
		for idx, row in enumerate(doc.get(table), 1):
			row.idx, row.docstatus = idx, doc.docstatus
			if row.name and frappe.db.exists(row.doctype, row.name):
				row.db_update()
			else:
				row.set_new_name()
				row.db_insert()
	frappe.clear_document_cache(ORDER, doc.name)

	changes = ", ".join("%s %s -> %s" % (_(doc.meta.get_label(f)), old[f], doc.get(f)) for f in GST_FIELDS)
	text = _("Faulty Records by {0}: GST added with {1}. {2}. Reason: {3}").format(
		device_check._me(), doc.taxes_and_charges, changes, reason)
	device_check._comment(text, (ORDER, doc.name))
	if old.custom_razorpay_payment_url and flt(doc.balance_amount) > 0:
		frappe.msgprint(_("{0} has a payment link made for the old total. Send the patient a new one.").format(doc.name),
			indicator="orange")


def _rebuild_item_name(record, reason):
	old = frappe.db.get_value(ORDER, record.name, "item_name")
	frappe.db.set_value(ORDER, record.name, "item_name", record.target)
	device_check._comment(_("Faulty Records by {0}: Item Name changed from {1} to {2}. Reason: {3}").format(
		device_check._me(), old or _("none"), record.target, reason), (ORDER, record.name))


#: Each kind: the doctype its records are, what finds them, and what fixes one.
_KINDS = {
	"devices": ("Item", _devices, None),
	"visits": (VISIT, _visits, _cancel_visit),
	"gst": (ORDER, _gst, _add_gst),
	"item_name": (ORDER, _item_name, _rebuild_item_name),
}


def _kind(kind):
	if kind not in _KINDS:
		frappe.throw(_("There is no kind of faulty record called {0}.").format(kind))
	return _KINDS[kind]
