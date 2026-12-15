"""Operations' workspace in the desk: every order stage in one window (V3 ticket 21, the client's item 6).

The "Operations" workspace (fixture) shows one counter per stage in `STAGES`, in the client's order. A
counter opens the Operations Orders report (`nhk.nhk.report.operations_orders`) for its stage, and both
read the stage's rule here, so a counter always says how many rows its report lists. The report has the
columns Operations asked to see up front (Referral ID, Doctor Name, Hospital Name) without changing the
Sales Order list everyone else uses (owner, 2026-12-15: the site's List View Settings stay as they are).

The stages overlap: a billed order waiting for its Technician is also billed but not delivered, and every
billed order is in Total Billed Orders.
"""

from collections import namedtuple
from urllib.parse import quote

import frappe
from frappe import _
from frappe.utils import add_days, cstr, today

from nhk.api import ops
from nhk.api.renewal_cancel import CLOSED
from nhk.api.sales_order_lock import assert_operations
from nhk.api.sales_person import STAGES as SALES_PERSON_STAGES
from nhk.nhk.report.sales_person_doctor_monthly.sales_person_doctor_monthly import (
	SLEEP_STUDY_GROUP,
	SLEEP_STUDY_SERVICE_ITEM,
)

#: The report every counter opens.
REPORT = "Operations Orders"


def _sales_person_stage(key):
	return next(statuses for k, _label, statuses in SALES_PERSON_STAGES if k == key)


#: Submitted and not with the patient yet: the Sales Person's Open stage without Submitted to Office, which
#: ends a rental (`renewal_cancel.CLOSED`), and without To Bill, which ERPNext sets on a delivered order.
NOT_DELIVERED = tuple(s for s in _sales_person_stage("open") if s not in CLOSED and s != "To Bill")

#: With the patient, or the Technician's work done: the Sales Person's Active stage without RENEWED, which
#: ends the order it renewed (`renewal_cancel.CLOSED`).
ACTIVE = tuple(s for s in _sales_person_stage("active") if s not in CLOSED)

#: Finished: the Sales Person's Completed stage and every status that ends an order.
FINISHED = tuple(sorted(set(_sales_person_stage("completed")) | set(CLOSED)))

#: A rental before its delivery is given out: booked (Pending), approved, or its device picked.
RENTAL_BEFORE_DELIVERY = ("Pending", "Approved", "Rental Device Assigned")

#: Billed, and no Technician ever put on it, so it is in neither Draft Orders nor NHK Technician (the client,
#: 12 Dec): a Sales or Service order waiting for its first Technician (`ops.FIRST_TECHNICIAN_DUE`), or a rental
#: not yet given out for delivery with no delivery visit that its Technician took or has yet to answer. A
#: rental due back with nobody on its pickup had its Technician; it is under Pickups due.
_NO_TECHNICIAN = f"""({ops.FIRST_TECHNICIAN_DUE} or (so.order_type = 'Rental'
	and so.status in %(rental_before_delivery)s
	and not exists(select 1 from `tabTechnician Visit Entry` d where d.sales_order_id = so.name
		and d.type = 'Delivery' and ifnull(d.technician_response, '') != 'Rejected')))"""

#: How far back Billed, no Technician looks, by the order's transaction date (owner, 2026-12-15): the last this
#: many days, today included. Older orders still waiting are left to the other counters and the Office tab.
NO_TECHNICIAN_DAYS = 30

#: A sleep study by its items, as the revenue report counts one (`order_kinds`): an item in the sleep study
#: item group or under it, or the sleep study service item.
_SLEEP_STUDY = """exists(select 1 from `tabSales Order Item` soi
	left join `tabItem Group` ig on ig.name = soi.item_group
	where soi.parenttype = 'Sales Order' and soi.parent = so.name
		and (soi.item_code = %(sleep_study_item)s or (ig.lft >= %(sleep_lft)s and ig.lft < %(sleep_rgt)s)))"""

#: One counter: its key, label and what it holds (translated when sent; `{0}` in a hint is NO_TECHNICIAN_DAYS), its `where` on `tabSales Order` so
#: (a function when it needs today's date), and its report's sort.
Stage = namedtuple("Stage", "key label hint where sort")

#: The counters, in the client's order.
STAGES = (
	Stage("draft", "Draft Orders", "Waiting for Operations to check and bill.",
		"so.docstatus = 0", "so.creation desc"),
	Stage("not_delivered", "Billed, not delivered", "Billed; the product has not reached the patient yet.",
		"so.docstatus = 1 and so.status in %(not_delivered)s", "so.transaction_date desc"),
	Stage("no_technician", "Billed, no Technician",
		"Billed in the last {0} days and waiting for a Technician: in neither Draft Orders nor NHK Technician.",
		f"so.docstatus = 1 and so.transaction_date >= %(no_technician_since)s and {_NO_TECHNICIAN}",
		"so.transaction_date desc"),
	Stage("active", "Active", "With the patient, or the Technician's work is done.",
		"so.docstatus = 1 and so.status in %(active)s", "so.transaction_date desc"),
	Stage("pickups_due", "Pickups due", "Rentals due back this month or overdue.",
		ops.pickups_due_scope, "so.end_date asc"),
	Stage("sleep_studies", "Sleep Studies", "Billed sleep studies not finished yet.",
		f"so.docstatus = 1 and so.status not in %(finished)s and {_SLEEP_STUDY}", "so.transaction_date desc"),
	Stage("total_billed", "Total Billed Orders", "Every billed order.",
		"so.docstatus = 1", "so.transaction_date desc"),
)


def _values():
	"""The values every stage's `where` may name."""
	sleep = frappe.db.get_value("Item Group", SLEEP_STUDY_GROUP, ["lft", "rgt"], as_dict=True) or {}
	return {
		"not_delivered": NOT_DELIVERED,
		"active": ACTIVE,
		"rental_before_delivery": RENTAL_BEFORE_DELIVERY,
		"no_technician_since": add_days(today(), 1 - NO_TECHNICIAN_DAYS),
		"finished": FINISHED,
		"sleep_study_item": SLEEP_STUDY_SERVICE_ITEM,
		# No such group: no order is under it.
		"sleep_lft": sleep.get("lft", 0),
		"sleep_rgt": sleep.get("rgt", 0),
	}


def _scope(stage, values):
	"""(`where`, values) for `stage`, adding to `values` what a built `where` needs."""
	if callable(stage.where):
		where, more = stage.where()
		return where, {**values, **more}
	return stage.where, values


def _stage(key):
	"""The stage called `key`; an unknown key is refused."""
	stage = next((s for s in STAGES if s.key == key), None)
	if not stage:
		frappe.throw(_("There is no stage called {0}.").format(key))
	return stage


def route(key):
	"""Where a counter takes the desk: the report, filtered to its stage."""
	return "/app/query-report/%s?stage=%s" % (quote(REPORT), quote(key))


@frappe.whitelist()
def counters():
	"""Each stage in `STAGES`, in order: `key`, `label`, `hint`, `count` and the `route` its counter opens."""
	assert_operations()
	values = _values()
	out = []
	for stage in STAGES:
		where, stage_values = _scope(stage, values)
		count = frappe.db.sql(f"select count(*) from `tabSales Order` so where {where}", stage_values)[0][0]
		out.append({"key": stage.key, "label": _(stage.label), "hint": _(stage.hint).format(NO_TECHNICIAN_DAYS), "count": count,
			"route": route(stage.key)})
	return out


#: The report's columns: the order, then the three Operations asked to see up front.
FIELDS = ("name", "customer_name", "customer_mobile_no", "status", "order_type", "end_date", "payment_status",
	"custom_referrer", "custom_referrer_name", "custom_referrer_hospital")

#: The report's own filters: the argument, and the condition it adds.
_NARROWING = (
	("referrer", "so.custom_referrer = %(referrer)s"),
	("doctor_name", "so.custom_referrer_name like %(doctor_name)s"),
	("hospital", "so.custom_referrer_hospital = %(hospital)s"),
	("sales_order", "so.name = %(sales_order)s"),
)


@frappe.whitelist()
def orders(stage, referrer=None, doctor_name=None, hospital=None, sales_order=None):
	"""The orders in one stage, with `FIELDS`, as the stage's counter counts them; narrowed to a Referrer,
	a doctor's name (any part of it), a Hospital or one Sales Order when given."""
	assert_operations()
	stage = _stage(cstr(stage))
	where, values = _scope(stage, _values())
	given = {"referrer": referrer, "doctor_name": doctor_name, "hospital": hospital, "sales_order": sales_order}
	for field, clause in _NARROWING:
		value = cstr(given[field]).strip()
		if value:
			where += " and " + clause
			values[field] = ops.like_pattern(value) if field == "doctor_name" else value
	columns = ", ".join("so.%s" % f for f in FIELDS)
	return frappe.db.sql(
		f"select {columns} from `tabSales Order` so where {where} order by {stage.sort}, so.name desc",
		values, as_dict=True)
