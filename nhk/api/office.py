"""The office's day of technician visits: the NHK Technician workspace block.

One call answers, for one day (today by default), every visit and where it
stands -- in the words the office already sees on the visit form and the Sales
Order's visit table:

* **Pending** -- the technician has not accepted it yet. Chase or reassign.
* **Accepted** -- on its way. Reschedule or reassign if plans change.
* **Rejected** -- the technician handed it back. Reassign it.
* **Completed** -- done that day.

A visit belongs to a day as it belongs to a month on the technician's
dashboard (`nhk.api.staff._OPEN_FOR_MONTH` / `_DONE_IN_MONTH`): an open one on
the day it is scheduled for, or was given out on if never scheduled; a
completed one on the day it was completed. So the office and the technician
count the same visits (decided 2026-09-30).

Each row carries `stage` and `next_step` from `visits._describe` -- the Sales
Order's sentences -- and the patient's payment: **Payment Status** on the order
(Pending or Paid, as the app shows it) with its Reason For Payment Pending, and
the **Mode Of Payment** of whatever the technician collected on that visit.

Gated on `share` on Technician Visit Entry, the permission that already means
"the office" (`nhk.api.assignment.reassign_visit`).
"""

import frappe
from frappe.utils import add_days, flt, getdate, today

from nhk.api.pickup import READY_FOR_PICKUP
from nhk.api.staff import _DONE_IN_MONTH, _OPEN_FOR_MONTH
from nhk.api.visits import _describe

#: The block's tabs, after Total.
GROUPS = ("Pending", "Accepted", "Rejected", "Completed")

#: Orders past these are finished; a visit still open on one is left over, not
#: work. NHK's own end states first: the device is back at the office, or the
#: rental carried on in its renewal order. 339 of the 432 open visits on
#: nhk.local (2026-09-30) sat on one of these two.
FINISHED_ORDER_STATUSES = (
	"Submitted to Office", "RENEWED", "Rental SO Completed", "SO Completed",
	"Completed", "Closed", "Cancelled",
)

_FIELDS = """name, type, status, technician_id, technician_name, technician_mobile_no,
	sales_order_id, patient_name, area, item_code, scheduled_datetime, slot, started_at,
	completed_at, technician_update_datetime, payout_month,
	ifnull(nullif(technician_response, ''), 'Pending') as technician_response,
	technician_response_at, rejection_reason, creation"""

#: Open and handed back on the day: `_OPEN_FOR_MONTH`, for the rejected ones.
_REJECTED_FOR_DAY = """status = 'Assigned'
	and technician_response = 'Rejected'
	and coalesce(scheduled_datetime, creation) >= %(start)s
	and coalesce(scheduled_datetime, creation) < %(end)s"""


@frappe.whitelist()
def technician_visits(date=None):
	"""Every visit of one day, by where it stands, with the patient's payment."""
	frappe.has_permission("Technician Visit Entry", "share", throw=True)

	day = getdate(date or today())
	window = {"start": day, "end": add_days(day, 1)}
	rows = []
	for group, where in (("open", _OPEN_FOR_MONTH), ("Rejected", _REJECTED_FOR_DAY), ("Completed", _DONE_IN_MONTH)):
		for row in frappe.db.sql(
			f"select {_FIELDS} from `tabTechnician Visit Entry` where {where}", window, as_dict=True
		):
			row["group"] = row.technician_response if group == "open" else group
			rows.append(row)

	orders = _orders({r.sales_order_id for r in rows if r.sales_order_id})
	collected = _collected([r.name for r in rows])
	shown = []
	for row in rows:
		order = orders.get(row.sales_order_id) or {}
		if row.group != "Completed" and order.get("status") in FINISHED_ORDER_STATUSES:
			continue
		row["technician_name"] = (row.technician_name or "").strip()
		row["customer_name"] = (order.get("customer_name") or "").strip()
		row["stage"], row["next_step"] = _describe(row)
		row["payment_status"] = order.get("payment_status")
		row["reason_for_payment_pending"] = order.get("reason_for_payment_pending")
		row["payments"] = collected.get(row.name, [])
		shown.append(row)

	position = {group: i for i, group in enumerate(GROUPS)}
	shown.sort(key=lambda r: (position[r["group"]], r.scheduled_datetime or r.creation, r.name))
	counts = {group: sum(1 for r in shown if r["group"] == group) for group in GROUPS}
	return {"date": str(day), "counts": {"Total": len(shown), **counts}, "rows": shown}


def _orders(names):
	"""Customer, status and the patient's Payment Status for each order.

	Pending or Paid, from `get_sales_order_details` -- the figures the job
	screen and the desk's "Enter Payment Details" use, Draft entries counted
	as paid."""
	from nhk.custom_script import get_sales_order_details

	if not names:
		return {}
	orders = {
		o.name: o for o in frappe.get_all(
			"Sales Order", filters={"name": ("in", list(names))},
			fields=["name", "status", "customer_name", "reason_for_payment_pending"],
		)
	}
	owed = ("Unpaid", "Partially Paid")
	for name, order in orders.items():
		d = get_sales_order_details(name)
		pending = d["rental_payment_status"] in owed or d["security_deposit_payment_status"] in owed
		order["payment_status"] = "Pending" if pending else "Paid"
	return orders


def _collected(visit_names):
	"""What each visit's technician collected: mode, amount, Draft or Submitted."""
	if not visit_names:
		return {}
	status = {0: "Draft", 1: "Submitted"}
	collected = {}
	for visit, mode, amount, docstatus in frappe.db.sql(
		"""select custom_technician_visit_id, mode_of_payment, paid_amount, docstatus
		from `tabPayment Entry` where custom_technician_visit_id in %(v)s and docstatus < 2
		union all
		select custom_technician_visit_entry_id, mode_of__payment, total_debit, docstatus
		from `tabJournal Entry` where custom_technician_visit_entry_id in %(v)s and docstatus < 2""",
		{"v": visit_names},
	):
		collected.setdefault(visit, []).append(
			{"mode_of_payment": mode, "amount": flt(amount), "status": status.get(docstatus, "")}
		)
	return collected


# ---------------------------------------------------------------------------
# pickups: the Technician Visits block's pickup tabs
# ---------------------------------------------------------------------------

#: The block's tabs.
#:
#: * **With Patient** -- every order on To Assign or Assigned: each order
#:   marked `Ready for Pickup`, assigned or not (V3 ticket 38, owner 18 Dec).
#:   A rental still `Active` that nobody marked Ready for Pickup is on no tab.
#: * **To Assign** -- the order is `Ready for Pickup` but nobody has the pickup:
#:   the technician left it to the office (`nhk.api.pickup.ready_for_pickup`),
#:   or the pickup technician rejected it.
#: * **Assigned** -- a technician has the pickup and has not done it yet.
#:
#: A row's `group` is its own tab, To Assign or Assigned (`pickup_group`).
PICKUP_GROUPS = ("With Patient", "To Assign", "Assigned")
WITH_PATIENT = PICKUP_GROUPS[0]

#: Whether a rental out with a patient `so` is on a tab, in SQL: `pickup_group` is not None, marked Ready for
#: Pickup or its pickup out (the open Pickup visit of `_open_pickups`); change the three together. The boards
#: ask it before looking up each order's latest delivery, so they read only the orders they show (V3 ticket
#: 40); they read every Active rental and dropped 422 of 423 on nhk-test.local (19 Dec).
ON_A_PICKUP_TAB = f"""(so.status = '{READY_FOR_PICKUP}' or so.name in (
	select p.sales_order_id from `tabTechnician Visit Entry` p
	where p.type = 'Pickup' and p.status = 'Assigned'))"""


def pickup_group(order_status, pickup):
	"""The tab of an order's own pickup -- To Assign or Assigned -- or None if
	it is on no tab: nobody marked it Ready for Pickup and no pickup is out.

	`pickup` is its open Pickup visit (`_open_pickups`), if any. Shared with the
	phone's Pickups board (`nhk.api.ops.pickups`).
	"""
	from nhk.api.pickup import READY_FOR_PICKUP

	if not pickup:
		return "To Assign" if order_status == READY_FOR_PICKUP else None
	return "To Assign" if pickup.technician_response == "Rejected" else "Assigned"


@frappe.whitelist()
def pickups():
	"""Every rental waiting for its pickup, whatever its category, by where
	its pickup stands, with the address to collect from.

	Not limited to a day, unlike `technician_visits`: the office needs to see
	every one until it is collected. Every submitted Rental order marked
	`Ready for Pickup`, and an `Active` one whose pickup is out
	(`PICKUP_GROUPS`), as the phone's Pickups board (`nhk.api.ops.pickups`);
	the category is the latest delivery's, blank on orders delivered before
	visits were recorded. Gated as `technician_visits` is.
	"""
	return _pickups()


@frappe.whitelist()
def sleep_study_pickups():
	"""`pickups`, sleep studies only: the phone's Office tab still reads this
	(`nhk.api.ops.sleep_study_pickups`)."""
	return _pickups(sleep_studies_only=True)


def _pickups(sleep_studies_only=False):
	frappe.has_permission("Technician Visit Entry", "share", throw=True)

	from nhk.api import addresses
	from nhk.api.pickup import DELIVERED_ORDER_STATUS, SLEEP_STUDY_PREFIX, pickup_reasons

	# The latest delivery on each order still out and on a tab.
	orders = frappe.db.sql(
		f"""select so.name as sales_order_id, so.status as order_status, so.customer_name,
			so.pickup_date, so.pickup_reason, so.permanent_address_link, so.permanent_address,
			so.delivery_address, d.name as delivery_visit, d.technician_category,
			d.technician_id as delivery_technician_id, d.technician_name as delivery_technician_name,
			d.area, coalesce(d.completed_at, d.technician_update_datetime, d.modified) as delivered_at
		from `tabSales Order` so
		{"join" if sleep_studies_only else "left join"} `tabTechnician Visit Entry` d on d.name = (
			select d2.name from `tabTechnician Visit Entry` d2
			where d2.sales_order_id = so.name and d2.type = 'Delivery' and d2.status != 'Assigned'
				{"and d2.technician_category like %(prefix)s" if sleep_studies_only else ""}
			order by d2.creation desc limit 1)
		where so.docstatus = 1 and so.order_type = 'Rental' and so.status in %(statuses)s
			and {ON_A_PICKUP_TAB}""",
		{"prefix": SLEEP_STUDY_PREFIX + "%", "statuses": (DELIVERED_ORDER_STATUS, READY_FOR_PICKUP)},
		as_dict=True,
	)
	pickups = _open_pickups([o.sales_order_id for o in orders])

	rows = []
	for order in orders:
		pickup = pickups.get(order.sales_order_id)
		group = pickup_group(order.order_status, pickup)
		if not group:
			continue
		order["group"] = group
		order["customer_name"] = (order.customer_name or "").strip()
		order["delivery_technician_name"] = (order.delivery_technician_name or "").strip()
		order["is_sleep_study"] = (order.technician_category or "").startswith(SLEEP_STUDY_PREFIX)
		order["address"] = addresses.text_of(order, order.area)
		for field in ("permanent_address_link", "permanent_address", "delivery_address"):
			del order[field]
		order["pickup"] = pickup
		rows.append(order)

	position = {group: i for i, group in enumerate(PICKUP_GROUPS)}
	rows.sort(key=lambda r: (position[r["group"]], str(r.delivered_at or ""), r.sales_order_id))
	counts = {group: sum(1 for r in rows if r["group"] == group) for group in PICKUP_GROUPS}
	counts[WITH_PATIENT] = len(rows)
	return {"counts": counts, "rows": rows, "pickup_reasons": pickup_reasons()}


def _open_pickups(orders):
	"""The open Pickup visit on each order, the latest if there are several.

	Shaped for `nhk.visit_dialogs`: name, technician, schedule and slot.
	"""
	if not orders:
		return {}
	found = {}
	for row in frappe.db.sql(
		"""select name, sales_order_id, technician_id, technician_name, technician_mobile_no,
			scheduled_datetime, slot, pickup_arranged_by, rejection_reason,
			ifnull(nullif(technician_response, ''), 'Pending') as technician_response
		from `tabTechnician Visit Entry`
		where sales_order_id in %(orders)s and type = 'Pickup' and status = 'Assigned'
		order by creation asc""",
		{"orders": orders}, as_dict=True,
	):
		row["technician_name"] = (row.technician_name or "").strip()
		found[row.sales_order_id] = row
	return found
