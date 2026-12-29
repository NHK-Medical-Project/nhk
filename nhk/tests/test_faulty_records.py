"""Faulty Records: what each kind finds, its fix, and who may see and correct them
(`nhk.api.faulty_records`).

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_faulty_records.py

The orders, visits and devices are real, made faulty and put back afterwards. Needs no migrate:
the workspace, its block and the report are checked as shipped.
"""

import json
import re
import sys

import frappe
from frappe.utils import add_days, flt, now_datetime, today

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from nhk.api import faulty_records
from test_order_closing import VISIT, _comments, _drop_trail, _hold, _rental
from test_replacement import _item, _refused
from test_replacement_visit import _forget, _schedule

ROLE = "NHK Record Fixer"
REASON = "Checked with the office"
ORDER = "Sales Order"


def _records(kind, name):
	return [r for r in faulty_records.records(kind) if r["name"] == name]


def _one(kind, name):
	found = _records(kind, name)
	assert len(found) == 1, (kind, name, found)
	return found[0]


def _fix(record, reason=REASON, **changed):
	args = {**record, **changed}
	faulty_records.fix(args["kind"], args["name"], args["fix"], args["target"], reason, args.get("in_office", 0))


def _user(having, without=()):
	return next(u for u in frappe.get_all("Has Role", filters={"role": having, "parenttype": "User"}, pluck="parent")
		if u not in ("Administrator", "Guest") and frappe.db.get_value("User", u, "enabled")
		and not set(frappe.get_roles(u)) & set(without))


def _as(user, fn, *args):
	frappe.set_user(user)
	try:
		return fn(*args)
	finally:
		frappe.set_user("Administrator")


# ---------------------------------------------------------------------------
# who
# ---------------------------------------------------------------------------


def _give_role(cleanup, user):
	"""`user` with the role, which a site not migrated yet does not have."""
	if not frappe.db.exists("Role", ROLE):
		cleanup.add("Role", frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 1}).insert().name)
	row = frappe.get_doc({"doctype": "Has Role", "parent": user, "parenttype": "User", "parentfield": "roles",
		"role": ROLE})
	row.set_new_name()
	row.db_insert()
	cleanup.add_row("Has Role", row.name)
	frappe.clear_cache(user=user)


def test_a_record_fixer_may_look_and_only_a_system_manager_correct(cleanup):
	from nhk.api import device_check

	so, _row_name, device, _spares = _rental(cleanup)
	look = [lambda k=k: faulty_records.records(k) for k in faulty_records.KINDS]
	look += [lambda: faulty_records.records("devices", "x"), lambda: device_check.check(device)]
	correct = [lambda k=k: faulty_records.fix(k, so, "x", "x", REASON) for k in faulty_records.KINDS]
	correct += [lambda: device_check.fix(device, "set_available", device, REASON, 1)]

	def refused(user, calls):
		count = 0
		for call in calls:
			try:
				_as(user, call)
			except frappe.PermissionError:
				count += 1
			except frappe.ValidationError:
				pass  # let in, and nothing to fix
		return count

	admin = _user("NHK Admin", without=(ROLE, "System Manager"))
	assert (refused(admin, look), refused(admin, correct)) == (len(look), len(correct)), "an NHK Admin got in"
	manager = _user("System Manager")
	assert (refused(manager, look), refused(manager, correct)) == (0, 0)
	_give_role(cleanup, admin)
	try:
		assert (refused(admin, look), refused(admin, correct)) == (0, len(correct)), "a Record Fixer only looks"
	finally:
		frappe.db.delete("Has Role", {"parent": admin, "role": ROLE})
		frappe.clear_cache(user=admin)


def test_a_record_fixer_cannot_do_a_fix_that_a_system_manager_can(cleanup):
	"""A real fix, offered to both."""
	so, _row_name, _device, _spares = _rental(cleanup)
	frappe.db.set_value(ORDER, so, "item_name", "Old Device (OLD-1)", update_modified=False)
	fixer = _user("NHK Admin", without=(ROLE, "System Manager"))
	_give_role(cleanup, fixer)
	record = next(r for r in _as(fixer, faulty_records.records, "item_name") if r["name"] == so)
	try:
		try:
			_as(fixer, _fix, record)
		except frappe.PermissionError:
			pass
		else:
			raise AssertionError("a Record Fixer corrected it")
		assert frappe.db.get_value(ORDER, so, "item_name") == "Old Device (OLD-1)"
		_as(_user("System Manager"), _fix, record)
		assert frappe.db.get_value(ORDER, so, "item_name") == record["target"]
	finally:
		_drop_trail(cleanup, so)
		frappe.db.delete("Has Role", {"parent": fixer, "role": ROLE})
		frappe.clear_cache(user=fixer)


def test_the_buttons_are_only_drawn_for_a_system_manager(cleanup):
	script = _shipped("Custom HTML Block", "Faulty Records")["script"]
	item = open(frappe.get_app_path("nhk", "public", "js", "item.js")).read()
	for source in (script, item):
		assert 'const corrects = frappe.user.has_role("System Manager");' in source
	assert "${corrects ? `<td>${r.fix" in script and script.count("data-row=") == 1
	assert "f.fix && corrects ? `<button" in item and item.count("data-fix=") == 1


def test_an_unknown_kind_or_a_missing_name_is_refused(cleanup):
	assert _refused(faulty_records.records, "payments")
	for name in ("", "SAL-ORD-NO-SUCH-ORDER"):
		assert _refused(faulty_records.fix, "gst", name, "add_gst", "1", REASON), name


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------


def _finds(kind, name, *texts):
	"""Each of `texts`, in part, in another case and with other spacing, finds record `name`."""
	for text in texts:
		assert text, (kind, name, texts)
		for asked in (text, text.upper(), text.lower(), "  %s " % text.replace(" ", "  "), text[1:-1] or text):
			assert name in {r["name"] for r in faulty_records.records(kind, asked)}, (kind, name, asked)
	assert not [r for r in faulty_records.records(kind, "no such text 4711") if r["name"] == name]


def _about(so):
	"""Order `so`, its customer's name, and its first row's item code and name."""
	row = frappe.get_all("Sales Order Item", filters={"parent": so}, fields=["item_code", "item_name"],
		order_by="idx", limit=1)[0]
	return so, frappe.db.get_value(ORDER, so, "customer_name"), row.item_code, row.item_name


def test_search_finds_a_device_by_code_name_order_and_customer(cleanup):
	so, _row_name, device, _spares = _rental(cleanup)
	_hold(device, so, "Available")  # out with the patient
	_finds("devices", device, *_about(so))
	record = next(r for r in faulty_records.records("devices", device) if r["sales_order"] == so)
	assert record["customer_name"] == frappe.db.get_value(ORDER, so, "customer_name"), record


def test_search_finds_a_visit_by_either_device_its_order_and_customer(cleanup):
	so, row, _device, spares = _rental(cleanup)
	visit = _schedule(cleanup, so, row, spares[0])["name"]
	_due(visit, 9)
	_finds("visits", visit, visit, spares[0], frappe.db.get_value("Item", spares[0], "item_name"), *_about(so))


def test_search_finds_an_order_without_gst_by_all_its_items(cleanup):
	with _Untaxed(cleanup, "Sales") as order:
		_finds("gst", order.name, *_about(order.name), *(r.item_code for r in order.was.items))


def test_search_finds_an_order_by_its_old_and_new_item_name(cleanup):
	so, _row_name, _device, _spares = _rental(cleanup)
	frappe.db.set_value(ORDER, so, "item_name", "Old Device (OLD-1)", update_modified=False)
	_finds("item_name", so, "Old Device (OLD-1)", *_about(so))


def test_a_search_does_not_match_across_two_fields_and_an_empty_one_finds_all(cleanup):
	record = faulty_records._record("SAL-1", "problem", search=("Air  Apex", None, "Ravi Kumar"))
	assert faulty_records.matches(record, "air apex") and faulty_records.matches(record, "RAVI")
	assert not faulty_records.matches(record, "apex ravi") and not faulty_records.matches(record, "problem")
	for empty in (None, "", "   "):
		assert faulty_records.matches(record, empty)


# ---------------------------------------------------------------------------
# devices
# ---------------------------------------------------------------------------


def test_a_device_is_listed_and_fixed_as_in_device_check(cleanup):
	from test_device_check import _spare

	_so, _row_name, device = _spare(cleanup)
	_hold(device, "", "Reserved")
	record = _one("devices", device)
	assert (record["fix"], record["doctype"], record["asks_in_office"]) == ("set_available", "Item", True), record
	try:
		assert _refused(_fix, record), "freed without the office confirming"
		_fix(record, in_office=1)
	finally:
		_drop_trail(cleanup, device, (device,))
	assert _item(device).status == "Available" and not _records("devices", device)


# ---------------------------------------------------------------------------
# overdue replacement visits
# ---------------------------------------------------------------------------


def _due(visit, days_ago):
	frappe.db.set_value(VISIT, visit, "scheduled_datetime", "%s 09:00:00" % add_days(today(), -days_ago),
		update_modified=False)


def test_a_replacement_two_days_past_its_slot_is_listed_and_cancelled(cleanup):
	"""TEC-12-26-33717."""
	so, row, _device, spares = _rental(cleanup)
	visit = _schedule(cleanup, so, row, spares[0])["name"]
	for days, listed in ((0, 0), (1, 0), (2, 1), (9, 1)):
		_due(visit, days)
		assert len(_records("visits", visit)) == listed, days

	record = _one("visits", visit)
	assert record["sales_order"] == so and record["technician"] and spares[0] in record["problem"], record
	assert "9 days" in record["problem"], record
	try:
		assert _refused(_fix, record, reason="  "), "no reason"
		_fix(record)
		assert frappe.db.get_value(VISIT, visit, ["status", "charges"]) == ("Closed", 0)
		assert _item(spares[0]).status == "Available"
		for doctype, name in (("Item", spares[0]), (ORDER, so), (VISIT, visit)):
			assert REASON in _comments(doctype, name, cleanup.since), doctype
		assert not _records("visits", visit)
		assert _refused(_fix, record), "cancelled twice"
	finally:
		_forget(cleanup, so, visit)
		_drop_trail(cleanup, so, (spares[0],))


def test_a_finished_replacement_or_another_visit_is_not_listed(cleanup):
	so, row, _device, spares = _rental(cleanup)
	visit = _schedule(cleanup, so, row, spares[0])["name"]
	_due(visit, 9)
	for values in ({"status": "Delivered"}, {"status": "Assigned", "type": "Pickup"}):
		frappe.db.set_value(VISIT, visit, values, update_modified=False)
		assert not _records("visits", visit), values


def test_a_replacement_whose_technician_has_arrived_has_no_button(cleanup):
	so, row, _device, spares = _rental(cleanup)
	visit = _schedule(cleanup, so, row, spares[0])["name"]
	_due(visit, 9)
	record = _one("visits", visit)
	checkin = frappe.get_doc({"doctype": "Technician Check In", "kind": "Visit", "visit_entry": visit,
		"technician_id": frappe.db.get_value(VISIT, visit, "technician_id"), "checked_in_at": now_datetime()})
	checkin.set_new_name()
	checkin.db_insert()
	cleanup.add_row("Technician Check In", checkin.name)
	assert _one("visits", visit)["fix"] is None
	assert _refused(_fix, record), "cancelled under the technician"
	assert frappe.db.get_value(VISIT, visit, "status") == "Assigned"


# ---------------------------------------------------------------------------
# GST
# ---------------------------------------------------------------------------

TABLES = ("items", "taxes", "payment_schedule")
#: What the fix must bring back: ERPNext's totals, then the fork's own fields.
TOTALS = ("taxes_and_charges", "net_total", "total_taxes_and_charges", "grand_total", "rounding_adjustment", "rounded_total",
	"base_grand_total", "base_rounded_total", "in_words", "base_in_words", "total_rental_amount", "balance_amount",
	"payment_status")


class _Untaxed:
	"""A real order that has its GST, without it, as the order form left SAL-ORD-2026-16117 and 15780. The
	order as it was says what the fix must give. Put back on leaving."""

	def __init__(self, cleanup, order_type, received=False):
		name = next((n for n in frappe.db.sql_list(
			"""select so.name from `tabSales Order` so
			where so.docstatus = 1 and so.order_type = %s and so.total_taxes_and_charges > 0
			and so.taxes_and_charges = (select name from `tabSales Taxes and Charges Template` where is_default = 1 limit 1)
			and coalesce(so.per_billed, 0) = 0 and coalesce(so.is_renewed, 0) = 0
			and (coalesce(so.received_amount, 0) > 0) = %s
			and so.balance_amount = so.rounded_total - coalesce(so.received_amount, 0)
			and so.total_rental_amount = so.rounded_total + if(so.order_type = 'Rental', coalesce(so.security_deposit, 0) + 0, 0)
			and not exists (select 1 from `tabSales Invoice Item` i where i.sales_order = so.name)
			order by so.creation desc limit 30""", (order_type, int(received)))), None)
		assert name, "the snapshot has no such %s order" % order_type
		self.name, self.cleanup = name, cleanup
		self.was = frappe.get_doc(ORDER, name)
		self.since = now_datetime()

	def __enter__(self):
		w = self.was
		net = flt(w.net_total)
		frappe.db.delete("Sales Taxes and Charges", {"parent": self.name})
		frappe.db.set_value(ORDER, self.name, {
			"taxes_and_charges": None, "total_taxes_and_charges": 0, "base_total_taxes_and_charges": 0,
			"grand_total": net, "base_grand_total": net, "rounded_total": round(net), "base_rounded_total": round(net),
			"total_rental_amount": 0, "balance_amount": 0, "payment_status": "Paid", "in_words": "old",
			"base_in_words": "old"}, update_modified=False)
		frappe.db.set_value("Payment Schedule", {"parent": self.name}, "payment_amount", round(net), update_modified=False)
		frappe.db.commit()
		return self

	def __exit__(self, *exc):
		frappe.db.rollback()
		for table in TABLES[1:]:
			frappe.db.delete(self.was.meta.get_field(table).options, {"parent": self.name, "parenttype": ORDER})
			for row in self.was.get(table):
				row.db_insert()
		for row in self.was.items:
			row.db_update()
		self.was.db_update()
		for comment in frappe.get_all("Comment", filters={
			"reference_name": self.name, "creation": (">=", self.since)}, pluck="name"):
			self.cleanup.add("Comment", comment)
		frappe.db.commit()


def _taxes(doc):
	return sorted((t.account_head, flt(t.rate), flt(t.tax_amount, 2), t.docstatus) for t in doc.taxes)


def test_adding_gst_gives_the_order_it_should_have_been(cleanup):
	for order_type, received in (("Sales", False), ("Rental", False), ("Rental", True)):
		with _Untaxed(cleanup, order_type, received) as order:
			record = _one("gst", order.name)
			assert record["fix"] == "add_gst" and "no tax lines" in record["problem"], record
			assert flt(record["target"]) == flt(order.was.rounded_total), record
			frappe.db.rollback()
			assert not frappe.db.exists("Sales Taxes and Charges", {"parent": order.name}), "listing it changed it"

			_fix(record)
			now = frappe.get_doc(ORDER, order.name)
			for field in TOTALS:
				got, want = now.get(field), order.was.get(field)
				same = abs(flt(got) - flt(want)) < 0.01 if isinstance(want, float) else got == want
				assert same, (order.name, order_type, field, got, want)
			assert _taxes(now) == _taxes(order.was), (_taxes(now), _taxes(order.was))
			assert [(r.rate, r.net_amount) for r in now.items] == [(r.rate, r.net_amount) for r in order.was.items]
			assert abs(sum(p.payment_amount for p in now.payment_schedule) - flt(order.was.rounded_total)) < 0.01
			assert (now.status, now.docstatus) == (order.was.status, 1)
			text = _comments(ORDER, order.name, order.since)
			assert REASON in text and str(order.was.rounded_total) in text, text
			assert not _records("gst", order.name)
			assert _refused(_fix, record), "taxed twice"


def test_a_paid_order_becomes_partially_paid(cleanup):
	"""SAL-ORD-2026-15780: 4,000 received on 4,000; with GST 4,200, so 200 is due."""
	with _Untaxed(cleanup, "Sales") as order:
		received = round(flt(order.was.net_total))
		frappe.db.set_value(ORDER, order.name, "received_amount", received, update_modified=False)
		_fix(_one("gst", order.name))
		status, balance = frappe.db.get_value(ORDER, order.name, ["payment_status", "balance_amount"])
		assert status == "Partially Paid" and flt(balance) == flt(order.was.rounded_total) - received, (status, balance)


def test_an_invoiced_order_has_no_button(cleanup):
	with _Untaxed(cleanup, "Sales") as order:
		record = _one("gst", order.name)
		row = frappe.db.get_value("Sales Invoice Item", {"docstatus": 1}, ["name", "parent"], as_dict=True)
		cleanup.restore("Sales Invoice Item", row.name, "sales_order")
		frappe.db.set_value("Sales Invoice Item", row.name, "sales_order", order.name, update_modified=False)
		listed = _one("gst", order.name)
		assert listed["fix"] is None and row.parent in listed["problem"], listed
		assert _refused(_fix, record), "changed an invoiced order"
		assert not frappe.db.exists("Sales Taxes and Charges", {"parent": order.name})


def test_a_fix_for_another_total_is_refused(cleanup):
	"""The order changed after the list was opened."""
	with _Untaxed(cleanup, "Sales") as order:
		assert _refused(_fix, _one("gst", order.name), target="1.0")


def test_an_order_with_no_gst_item_is_not_listed(cleanup):
	name = frappe.db.sql(
		"""select so.name from `tabSales Order` so where so.docstatus = 1 and not exists (select 1 from
		`tabSales Taxes and Charges` t where t.parent = so.name) and not exists (select 1 from `tabSales Order Item` i
		where i.parent = so.name and i.item_tax_template != 'Non-GST - INR') limit 1""")[0][0]
	assert not _records("gst", name)


# ---------------------------------------------------------------------------
# Item Name
# ---------------------------------------------------------------------------


def test_a_stale_item_name_is_listed_and_rebuilt_from_the_rows(cleanup):
	so, _row_name, _device, _spares = _rental(cleanup)
	rows = frappe.get_all("Sales Order Item", filters={"parent": so}, fields=["item_name", "item_code"], order_by="idx")
	right = ", ".join("%s (%s)" % (r.item_name, r.item_code) for r in rows)
	frappe.db.set_value(ORDER, so, "item_name", right, update_modified=False)
	assert not _records("item_name", so)

	frappe.db.set_value(ORDER, so, "item_name", "Old Device (OLD-1)", update_modified=False)
	record = _one("item_name", so)
	assert "OLD-1" in record["problem"] and right in record["problem"], record
	try:
		assert _refused(_fix, record, target="Something else")
		_fix(record)
		assert frappe.db.get_value(ORDER, so, "item_name") == right
		text = _comments(ORDER, so, cleanup.since)
		assert "OLD-1" in text and REASON in text, text
	finally:
		_drop_trail(cleanup, so)
	assert not _records("item_name", so)


# ---------------------------------------------------------------------------
# the workspace and the report, as shipped
# ---------------------------------------------------------------------------


def _shipped(doctype, name):
	rows = json.load(open(frappe.get_app_path("nhk", "fixtures", frappe.scrub(doctype) + ".json")))
	return next(r for r in rows if r["name"] == name)


def test_the_role_the_workspace_and_the_reports_ship_for_it_only(cleanup):
	fixtures = {f["dt"]: f.get("filters") for f in frappe.get_hooks("fixtures", app_name="nhk")}
	fixers = {ROLE, "System Manager"}
	for doctype, name in (("Role", ROLE), ("Workspace", "Faulty Records"), ("Custom HTML Block", "Faulty Records")):
		assert name in fixtures[doctype][0][2], doctype
		shipped = _shipped(doctype, name)
		if doctype != "Role":
			assert {r["role"] for r in shipped["roles"]} == fixers, doctype
	for report in ("faulty_records", "devices_to_check"):
		path = frappe.get_app_path("nhk", "nhk", "report", report, report + ".json")
		assert {r["role"] for r in json.load(open(path))["roles"]} == fixers, report


def test_the_block_and_the_report_filter_offer_every_kind_in_order(cleanup):
	kinds = list(faulty_records.KINDS.items())
	script = _shipped("Custom HTML Block", "Faulty Records")["script"]
	assert re.findall(r'^\t\["(\w+)", __\("([^"]+)"\)', script, re.M) == kinds
	report = open(frappe.get_app_path("nhk", "nhk", "report", "faulty_records", "faulty_records.js")).read()
	assert re.findall(r'value: "(\w+)", label: __\("([^"]+)"\)', report) == kinds
	for path in re.findall(r'"(nhk\.api\.[\w.]+)"', script):
		assert frappe.get_attr(path) in frappe.whitelisted, path


def test_the_report_lists_one_kind_or_all_and_searches(cleanup):
	from nhk.nhk.report.faulty_records.faulty_records import execute

	listed = {kind: [r["name"] for r in faulty_records.records(kind)] for kind in faulty_records.KINDS}
	for kind, names in listed.items():
		columns, rows = execute({"kind": kind})
		assert [r["name"] for r in rows] == names, kind
		assert not rows or {c["fieldname"] for c in columns} <= set(rows[0]), kind
	assert [r["name"] for r in execute()[1]] == sum(listed.values(), [])

	so, _row_name, device, _spares = _rental(cleanup)
	_hold(device, so, "Available")
	frappe.db.set_value(ORDER, so, "item_name", "Old Device (OLD-1)", update_modified=False)
	rows = execute({"search": device.lower()})[1]
	assert {"Devices", "Wrong Item Name"} <= {r["kind"] for r in rows}, rows
	assert {device, so} <= {r["name"] for r in rows}, rows


if __name__ == "__main__":
	import harness

	raise SystemExit(harness.run(sys.modules[__name__]))
