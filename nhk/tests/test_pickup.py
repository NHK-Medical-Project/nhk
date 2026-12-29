"""Behaviour of a technician assigning a sleep study pickup (`nhk.api.pickup`).

None of the calls here put the technician on duty: assigning a pickup works off
duty, because the delivery ends at night.

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_pickup.py
"""

import sys

import frappe
from frappe.utils import add_days, get_datetime, getdate, today

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from test_staff_api import OTHER_TECH, OTHER_USER, PILOT_TECH, PILOT_USER

OFFICE_USER = "Administrator"

ORDER_FIELDS = ("status", "pickup_date", "pickup_reason", "pickup_remark", "custom_technician_id_pickup")
ITEM_FIELDS = ("child_status", "pickup_date", "pickup_reason", "pickup_remark",
			   "technician_id_after_delivered")


def _order(cleanup, status="Active"):
	"""A real rental order with no open pickup, set to `status` for the test and
	put back afterwards."""
	return _orders(cleanup, [status])[0]


def _orders(cleanup, statuses):
	"""`_order` for each of `statuses`, a different order each."""
	found = frappe.db.sql_list("""
		select so.name from `tabSales Order` so
		where so.order_type = 'Rental' and so.docstatus = 1
		  and not exists (select 1 from `tabTechnician Visit Entry` v
						  where v.sales_order_id = so.name and v.type = 'Pickup' and v.status = 'Assigned')
		order by so.modified desc limit %s""", len(statuses))
	assert len(found) == len(statuses), found
	return [_set_status(cleanup, so, status) for so, status in zip(found, statuses)]


def _set_status(cleanup, so, status):
	for field in ORDER_FIELDS:
		cleanup.restore("Sales Order", so, field)
	for item in frappe.get_all("Sales Order Item", filters={"parent": so}, pluck="name"):
		for field in ITEM_FIELDS:
			cleanup.restore("Sales Order Item", item, field)
		# Rows to match the order: a pickup moves only the items still at the
		# patient's home, and the order picked may have them all back already.
		frappe.db.set_value("Sales Order Item", item, "child_status", status, update_modified=False)

	frappe.db.set_value("Sales Order", so, "status", status, update_modified=False)
	return so


def _delivery(cleanup, so, category="Sleep Study Level 2", status="Delivered",
			  technician=PILOT_TECH, user=PILOT_USER):
	"""A delivery the office gave out to `technician`, already in `status`."""
	frappe.set_user(OFFICE_USER)
	doc = frappe.get_doc({
		"doctype": "Technician Visit Entry",
		"technician_id": technician,
		"sales_order_id": so,
		"type": "Delivery",
		"status": status,
		"technician_category": category,
		"kilometers": 5,
		"technician_response": "Accepted",
	}).insert(ignore_permissions=True)
	cleanup.add("Technician Visit Entry", doc.name)
	for tech in (PILOT_TECH, OTHER_TECH):
		cleanup.restore_after_delete("Technician Details", tech, "total_amount_settled")
	frappe.share.add_docshare("Technician Visit Entry", doc.name, user, read=1, write=1,
							  flags={"ignore_share_permission": True})
	return doc.name


def _forget_what_it_made(cleanup, so):
	"""Register the pickup visits `assign_pickup` and `assign_pickup_for_order`
	wrote, and their comments.

	Every open pickup on `so`: `_order` picks an order with none. Filtering on
	`pickup_arranged_by` missed the ones the office assigns, which leave it blank,
	so each run of `test_assign_pickup_for_order_from_desk` left one behind.
	"""
	frappe.set_user("Administrator")
	visits = frappe.get_all("Technician Visit Entry",
							filters={"sales_order_id": so, "type": "Pickup", "status": "Assigned"}, pluck="name")
	for doctype, names in (("Sales Order", [so]), ("Technician Visit Entry", visits)):
		if names:
			for name in frappe.get_all("Comment",
									   filters={"reference_doctype": doctype, "reference_name": ("in", names),
												"content": ("like", "Pickup assigned%")}, pluck="name"):
				cleanup.add("Comment", name)
	for name in visits:
		cleanup.add("Technician Visit Entry", name)


def _assign(cleanup, so, *args, user=PILOT_USER, **kwargs):
	from nhk.api import staff

	frappe.set_user(user)
	try:
		return staff.assign_pickup(*args, **kwargs)
	finally:
		_forget_what_it_made(cleanup, so)


def _refused(cleanup, so, *args, **kwargs):
	try:
		_assign(cleanup, so, *args, **kwargs)
	except (frappe.ValidationError, frappe.PermissionError):
		return True
	return False


def _visit(name):
	return frappe.db.get_value("Technician Visit Entry", name, "*", as_dict=True)


def _shares(name):
	rows = frappe.get_all("DocShare", filters={"share_doctype": "Technician Visit Entry",
											   "share_name": name}, fields=["user", "write"])
	return {r.user: r.write for r in rows}


# --------------------------------------------------------------------------
# assigning
# --------------------------------------------------------------------------


def test_assigning_to_another_technician_readies_the_order_and_gives_them_the_job(cleanup):
	so = _order(cleanup)
	delivery = _delivery(cleanup, so)

	result = _assign(cleanup, so, delivery, OTHER_TECH)

	assert result["created"]
	pickup = _visit(result["name"])
	assert pickup.type == "Pickup" and pickup.status == "Assigned"
	assert pickup.technician_id == OTHER_TECH
	assert pickup.technician_category == "Sleep Study Level 2", "the pickup lost the study's category"
	assert pickup.technician_response == "Pending", "another technician still has to accept"
	assert pickup.pickup_arranged_by == PILOT_TECH
	assert _shares(pickup.name).get(OTHER_USER) == 1, "the pickup technician cannot see the job"

	order = frappe.db.get_value("Sales Order", so, ["status", "custom_technician_id_pickup"], as_dict=True)
	assert order.status == "Ready for Pickup"
	assert order.custom_technician_id_pickup == OTHER_TECH


def test_the_pickup_defaults_to_tomorrow_morning(cleanup):
	so = _order(cleanup)
	result = _assign(cleanup, so, _delivery(cleanup, so), OTHER_TECH)

	pickup = _visit(result["name"])
	assert pickup.slot == "Morning"
	assert getdate(pickup.scheduled_datetime) == getdate(add_days(today(), 1))


def test_the_office_owns_the_pickup_and_hears_the_answer(cleanup):
	"""`if_owner` would give the arranging technician write on someone else's job,
	and `tell_office` writes to `assigned_by`."""
	so = _order(cleanup)
	result = _assign(cleanup, so, _delivery(cleanup, so), OTHER_TECH)

	pickup = _visit(result["name"])
	assert pickup.owner == OFFICE_USER, "the technician who arranged it owns it"
	assert pickup.assigned_by == OFFICE_USER, "accept / reject would go to the technician, not the office"
	# Not checked through `has_permission`: the pilot technician also holds
	# `NHK Admin`, which writes every visit whoever owns it.
	assert PILOT_USER not in _shares(pickup.name), "the arranging technician was given a share"


def test_taking_your_own_pickup_accepts_it(cleanup):
	so = _order(cleanup)
	result = _assign(cleanup, so, _delivery(cleanup, so), PILOT_TECH)

	pickup = _visit(result["name"])
	assert pickup.technician_id == PILOT_TECH
	assert pickup.technician_response == "Accepted"
	assert pickup.technician_response_at


def test_the_assignment_is_in_the_timelines(cleanup):
	so = _order(cleanup)
	result = _assign(cleanup, so, _delivery(cleanup, so), OTHER_TECH)

	for doctype, name in (("Technician Visit Entry", result["name"]), ("Sales Order", so)):
		assert frappe.db.exists("Comment", {"reference_doctype": doctype, "reference_name": name,
											"content": ("like", "Pickup assigned%")}), \
			"%s %s has no record of who assigned the pickup" % (doctype, name)


# --------------------------------------------------------------------------
# what it refuses
# --------------------------------------------------------------------------


def test_only_a_sleep_study_delivery(cleanup):
	so = _order(cleanup)
	assert _refused(cleanup, so, _delivery(cleanup, so, category="Order"), OTHER_TECH)
	assert frappe.db.get_value("Sales Order", so, "status") == "Active"


def test_only_once_the_delivery_is_done(cleanup):
	so = _order(cleanup)
	assert _refused(cleanup, so, _delivery(cleanup, so, status="Assigned"), OTHER_TECH)


def test_only_the_technician_who_delivered(cleanup):
	so = _order(cleanup)
	delivery = _delivery(cleanup, so, technician=OTHER_TECH, user=OTHER_USER)
	assert _refused(cleanup, so, delivery, PILOT_TECH)


def test_not_once_the_order_has_moved_on(cleanup):
	so = _order(cleanup, status="Picked Up")
	assert _refused(cleanup, so, _delivery(cleanup, so), OTHER_TECH)


def test_not_a_date_in_the_past(cleanup):
	so = _order(cleanup)
	assert _refused(cleanup, so, _delivery(cleanup, so), OTHER_TECH,
					pickup_date=add_days(today(), -1))


def test_not_a_pickup_the_office_assigned(cleanup):
	so = _order(cleanup)
	delivery = _delivery(cleanup, so)
	frappe.set_user(OFFICE_USER)
	office_pickup = frappe.get_doc({
		"doctype": "Technician Visit Entry", "technician_id": OTHER_TECH, "sales_order_id": so,
		"type": "Pickup", "status": "Assigned", "technician_category": "Sleep Study Level 2",
		"kilometers": 5,
	}).insert(ignore_permissions=True)
	cleanup.add("Technician Visit Entry", office_pickup.name)

	assert _refused(cleanup, so, delivery, PILOT_TECH)
	assert _visit(office_pickup.name).technician_id == OTHER_TECH


# --------------------------------------------------------------------------
# changing it
# --------------------------------------------------------------------------


def test_it_can_be_moved_until_the_pickup_technician_accepts(cleanup):
	so = _order(cleanup)
	delivery = _delivery(cleanup, so)
	first = _assign(cleanup, so, delivery, OTHER_TECH)

	second = _assign(cleanup, so, delivery, PILOT_TECH, slot="Evening")

	assert second["name"] == first["name"], "a second pickup was created instead of moving the first"
	pickup = _visit(first["name"])
	assert pickup.technician_id == PILOT_TECH
	assert pickup.slot == "Evening"
	assert pickup.technician_response == "Accepted"
	assert pickup.assigned_by == OFFICE_USER, "the move handed the office's answers to the technician"
	assert _shares(pickup.name).get(OTHER_USER) == 0, "the previous pickup technician kept write"
	assert frappe.db.get_value("Sales Order", so, "custom_technician_id_pickup") == PILOT_TECH


def test_a_pickup_you_took_yourself_can_still_be_given_away(cleanup):
	so = _order(cleanup)
	delivery = _delivery(cleanup, so)
	_assign(cleanup, so, delivery, PILOT_TECH)

	result = _assign(cleanup, so, delivery, OTHER_TECH)
	pickup = _visit(result["name"])
	assert pickup.technician_id == OTHER_TECH
	assert pickup.technician_response == "Pending"


def test_once_accepted_it_is_the_offices_to_change(cleanup):
	from nhk.api import staff

	so = _order(cleanup)
	delivery = _delivery(cleanup, so)
	result = _assign(cleanup, so, delivery, OTHER_TECH)

	frappe.set_user(OTHER_USER)
	staff.accept_job(result["name"])

	assert _refused(cleanup, so, delivery, PILOT_TECH)
	assert _visit(result["name"]).technician_id == OTHER_TECH


# --------------------------------------------------------------------------
# what the app is told
# --------------------------------------------------------------------------


def test_pickup_state_says_when_the_app_may_assign(cleanup):
	from nhk.api import pickup

	so = _order(cleanup)
	delivery = _delivery(cleanup, so)

	frappe.set_user(PILOT_USER)
	before = pickup.pickup_state(_visit(delivery), PILOT_TECH)
	assert before["can_assign"] and not before["pickup_visit"]

	_assign(cleanup, so, delivery, OTHER_TECH)
	frappe.set_user(PILOT_USER)
	after = pickup.pickup_state(_visit(delivery), PILOT_TECH)
	assert after["can_assign"], "it should still be movable while unanswered"
	assert after["technician_id"] == OTHER_TECH and after["arranged_by_me"]


def test_pickup_state_is_none_for_other_visits(cleanup):
	from nhk.api import pickup

	so = _order(cleanup)
	frappe.set_user(PILOT_USER)
	assert pickup.pickup_state(_visit(_delivery(cleanup, so, category="Order")), PILOT_TECH) is None


def test_the_list_of_technicians_starts_with_me(cleanup):
	from nhk.api import staff

	frappe.set_user(PILOT_USER)
	rows = staff.pickup_technicians()
	assert rows[0]["technician_id"] == PILOT_TECH and rows[0]["is_me"]
	assert OTHER_TECH in {r["technician_id"] for r in rows}


def test_ready_for_pickup_unassigned_and_then_assigned(cleanup):
	from nhk.api import pickup, staff

	so = _order(cleanup)
	delivery = _delivery(cleanup, so)

	frappe.set_user(PILOT_USER)
	# 1. Leave to office / ready for pickup without assigning technician
	staff.ready_for_pickup(delivery)
	assert frappe.db.get_value("Sales Order", so, "status") == "Ready for Pickup"
	assert not frappe.db.get_value("Sales Order", so, "custom_technician_id_pickup")

	# 2. State still permits assigning later
	state = pickup.pickup_state(_visit(delivery), PILOT_TECH)
	assert state["can_assign"] and not state["pickup_visit"]

	# 3. Technician assigns it after Ready for Pickup stage
	result = _assign(cleanup, so, delivery, OTHER_TECH)
	pickup_doc = _visit(result["name"])
	assert pickup_doc.technician_id == OTHER_TECH
	assert frappe.db.get_value("Sales Order", so, "custom_technician_id_pickup") == OTHER_TECH


def test_assign_pickup_for_order_from_desk(cleanup):
	from nhk.api import pickup

	so = _order(cleanup, status="Ready for Pickup")
	delivery = _delivery(cleanup, so)
	_forget_what_it_made(cleanup, so)

	frappe.set_user(OFFICE_USER)
	try:
		result = pickup.assign_pickup_for_order(so, OTHER_TECH, slot="Afternoon")
	finally:
		_forget_what_it_made(cleanup, so)
	pickup_doc = _visit(result["name"])

	assert pickup_doc.technician_id == OTHER_TECH
	assert pickup_doc.slot == "Afternoon"
	assert not pickup_doc.pickup_arranged_by, "office assignment should leave pickup_arranged_by blank"
	assert frappe.db.get_value("Sales Order", so, "custom_technician_id_pickup") == OTHER_TECH



# --------------------------------------------------------------------------
# the office's workspace block (`nhk.api.office.sleep_study_pickups`)
# --------------------------------------------------------------------------


def _group_of(so):
	from nhk.api import office

	frappe.set_user(OFFICE_USER)
	row = next((r for r in office.sleep_study_pickups()["rows"] if r["sales_order_id"] == so), None)
	return row and row["group"]


def test_the_block_follows_a_study_from_patient_to_pickup(cleanup):
	from nhk.api import staff

	so = _order(cleanup)
	delivery = _delivery(cleanup, so)
	assert _group_of(so) is None, "a study nobody marked Ready for Pickup is on the block (V3 ticket 38)"

	frappe.set_user(PILOT_USER)
	staff.ready_for_pickup(delivery)
	assert _group_of(so) == "To Assign", "a pickup left to the office is not shown as needing a technician"

	_assign(cleanup, so, delivery, OTHER_TECH)
	assert _group_of(so) == "Assigned"


def test_a_rejected_pickup_goes_back_to_assign(cleanup):
	from nhk.api import staff

	so = _order(cleanup)
	delivery = _delivery(cleanup, so)
	result = _assign(cleanup, so, delivery, OTHER_TECH)

	frappe.set_user(OTHER_USER)
	staff.reject_job(result["name"], "Feeling unwell")
	assert _group_of(so) == "To Assign"


def test_the_block_leaves_out_other_orders(cleanup):
	"""Checked by the delivery, not the order: the order borrowed from the
	snapshot may carry a real sleep study of its own."""
	from nhk.api import office

	so = _order(cleanup)
	delivery = _delivery(cleanup, so, category="Order")
	frappe.set_user(OFFICE_USER)
	shown = {r["delivery_visit"] for r in office.sleep_study_pickups()["rows"]}
	assert delivery not in shown


def test_the_pickups_board_shows_every_category_with_its_address(cleanup):
	"""`office.pickups`, the block's board: every rental out, not only sleep studies."""
	from nhk.api import office

	so = _order(cleanup, status="Ready for Pickup")
	cleanup.restore("Sales Order", so, "permanent_address_link")
	cleanup.restore("Sales Order", so, "permanent_address")
	frappe.db.set_value("Sales Order", so, {"permanent_address_link": None,
											"permanent_address": "12 Gandhi Road\nVijayawada"}, update_modified=False)
	delivery = _delivery(cleanup, so, category="Order")
	frappe.set_user(OFFICE_USER)
	row = next((r for r in office.pickups()["rows"] if r["sales_order_id"] == so), None)
	assert row and row["delivery_visit"] == delivery
	assert row["group"] == "To Assign" and not row["is_sleep_study"]
	assert row["address"] == "12 Gandhi Road\nVijayawada"


def test_with_patient_is_every_order_to_assign_or_assigned(cleanup):
	"""V3 ticket 38: the block's With Patient card lists every order marked Ready for Pickup, assigned or not:
	each row is To Assign or Assigned, and With Patient counts them all."""
	from nhk.api import office

	so = _order(cleanup)
	_delivery(cleanup, so, category="Order")
	frappe.set_user(OFFICE_USER)
	board = office.pickups()
	rows, counts = board["rows"], board["counts"]
	assert so not in [r["sales_order_id"] for r in rows], "an Active rental is on the block"
	assert {r["group"] for r in rows} <= {"To Assign", "Assigned"}, {r["group"] for r in rows}
	for group in ("To Assign", "Assigned"):
		assert counts[group] == len([r for r in rows if r["group"] == group]), (group, counts)
	assert counts["With Patient"] == len(rows) == counts["To Assign"] + counts["Assigned"], (counts, len(rows))
	assert all(r["order_status"] == "Ready for Pickup" or r["pickup"] for r in rows)
	ready = set(frappe.get_all("Sales Order", filters={
		"docstatus": 1, "order_type": "Rental", "status": "Ready for Pickup"}, pluck="name"))
	assert ready <= {r["sales_order_id"] for r in rows}, sorted(ready - {r["sales_order_id"] for r in rows})


def test_the_block_and_the_desk_assign_are_the_offices(cleanup):
	"""OTHER_USER holds only `NHK Technician`, which has no `share`."""
	from nhk.api import office, pickup

	so = _order(cleanup)
	_delivery(cleanup, so)
	for call in (office.sleep_study_pickups, office.pickups,
				 lambda: pickup.assign_pickup_for_order(so, OTHER_TECH)):
		# Every call: `_forget_what_it_made` switches back to Administrator.
		frappe.set_user(OTHER_USER)
		try:
			call()
		except frappe.PermissionError:
			continue
		finally:
			_forget_what_it_made(cleanup, so)
		raise AssertionError("a technician got through an office-only call")


# --------------------------------------------------------------------------
# V3 ticket 40: the boards read only the orders they show, each delivery through the visits' index
# --------------------------------------------------------------------------

#: The office board's orders before V3 ticket 40: every Active and Ready for Pickup rental, each with its
#: latest delivery, read whether or not it is on a tab.
_OLD_BOARD = """select so.name as sales_order_id, so.status as order_status, d.name as delivery_visit,
		d.technician_category, coalesce(d.completed_at, d.technician_update_datetime, d.modified) as delivered_at
	from `tabSales Order` so
	{join} `tabTechnician Visit Entry` d on d.name = (
		select d2.name from `tabTechnician Visit Entry` d2
		where d2.sales_order_id = so.name and d2.type = 'Delivery' and d2.status != 'Assigned'
			{sleep}
		order by d2.creation desc limit 1)
	where so.docstatus = 1 and so.order_type = 'Rental' and so.status in %(statuses)s"""


def _old_board(sleep_studies_only=False):
	"""What the office board showed before V3 ticket 40: `_board_rows` of the old query."""
	from nhk.api import office
	from nhk.api.pickup import DELIVERED_ORDER_STATUS, READY_FOR_PICKUP, SLEEP_STUDY_PREFIX

	orders = frappe.db.sql(_OLD_BOARD.format(
		join="join" if sleep_studies_only else "left join",
		sleep="and d2.technician_category like %(prefix)s" if sleep_studies_only else ""),
		{"prefix": SLEEP_STUDY_PREFIX + "%", "statuses": (DELIVERED_ORDER_STATUS, READY_FOR_PICKUP)}, as_dict=True)
	pickups = office._open_pickups([o.sales_order_id for o in orders])
	rows = []
	for order in orders:
		pickup = pickups.get(order.sales_order_id)
		group = office.pickup_group(order.order_status, pickup)
		if group:
			rows.append((order.sales_order_id, group, order.delivery_visit, order.technician_category,
				str(order.delivered_at or ""), pickup and pickup.name))
	return sorted(rows)


def _board_rows(board):
	return sorted((r["sales_order_id"], r["group"], r["delivery_visit"], r["technician_category"],
		str(r["delivered_at"] or ""), r["pickup"] and r["pickup"]["name"]) for r in board["rows"])


def _pickup(cleanup, so, response="Accepted", technician=OTHER_TECH):
	"""An open pickup on `so` that `technician` has `response`ed: Accepted, Pending or Rejected."""
	frappe.set_user(OFFICE_USER)
	doc = frappe.get_doc({
		"doctype": "Technician Visit Entry", "technician_id": technician, "sales_order_id": so, "type": "Pickup",
		"status": "Assigned", "technician_category": "Order", "kilometers": 5,
		"technician_response": "" if response == "Pending" else response,
	}).insert(ignore_permissions=True)
	cleanup.add("Technician Visit Entry", doc.name)
	return doc.name


def _every_kind_of_rental(cleanup):
	"""One rental of each kind the boards must tell apart, with its delivery done: Active with no pickup (on no
	tab), Active with its pickup out, Ready for Pickup with none, Ready for Pickup with its pickup rejected, a
	sleep study Ready for Pickup with its pickup out, and Partially Closed with its pickup out (on the phone's
	board only). Returns them by kind."""
	kinds = ("active", "active_out", "ready", "ready_rejected", "sleep_out", "partly_out")
	statuses = ("Active", "Active", "Ready for Pickup", "Ready for Pickup", "Ready for Pickup", "Partially Closed")
	orders = dict(zip(kinds, _orders(cleanup, statuses)))
	for kind, so in orders.items():
		_delivery(cleanup, so, category="Sleep Study Level 2" if kind == "sleep_out" else "Order")
	_pickup(cleanup, orders["active_out"])
	_pickup(cleanup, orders["partly_out"])
	_pickup(cleanup, orders["ready_rejected"], response="Rejected")
	_pickup(cleanup, orders["sleep_out"], response="Pending")
	return orders


def _orders_read(fn):
	"""Call `fn`. Returns what it returned, the orders its Sales Order query read, and that query with its
	values."""
	sql, read, asked = frappe.db.sql, [], []

	def recording(query, values=(), *args, **kwargs):
		out = sql(query, values, *args, **kwargs)
		if "from `tabSales Order` so" in " ".join(str(query).split()):
			read.extend(r["sales_order_id"] if isinstance(r, dict) else r[0] for r in out)
			asked.append((query, values))
		return out

	frappe.db.sql = recording
	try:
		return fn(), read, asked[0]
	finally:
		frappe.db.sql = sql


def test_the_boards_show_the_same_rows_as_before(cleanup):
	"""V3 ticket 40: the boards read fewer orders, and show exactly what they showed: every kind of rental, and
	every real order on this site."""
	from nhk.api import office

	orders = _every_kind_of_rental(cleanup)
	frappe.set_user(OFFICE_USER)
	board, old = _board_rows(office.pickups()), _old_board()
	assert board == old, (sorted(set(old) - set(board)), sorted(set(board) - set(old)))
	shown = {row[0]: row[1] for row in board}
	assert orders["active"] not in shown and orders["partly_out"] not in shown
	assert {so: shown.get(so) for kind, so in orders.items() if kind not in ("active", "partly_out")} == {
		orders["active_out"]: "Assigned", orders["ready"]: "To Assign", orders["ready_rejected"]: "To Assign",
		orders["sleep_out"]: "Assigned"}, shown

	sleep, old = _board_rows(office.sleep_study_pickups()), _old_board(sleep_studies_only=True)
	assert sleep == old, (sorted(set(old) - set(sleep)), sorted(set(sleep) - set(old)))
	assert [row[0] for row in sleep if row[0] in orders.values()] == [orders["sleep_out"]], sleep


def test_the_boards_read_only_the_orders_they_show(cleanup):
	"""V3 ticket 40: an Active rental nobody marked Ready for Pickup, with no pickup out, is on no tab (V3 ticket
	38), so the board does not read it, nor look up its delivery. 422 of 423 such rentals on nhk-test.local
	(19 Dec)."""
	from nhk.api import office

	orders = _every_kind_of_rental(cleanup)
	frappe.set_user(OFFICE_USER)
	for call in (office.pickups, office.sleep_study_pickups):
		board, read, _query = _orders_read(call)
		assert sorted(read) == sorted(r["sales_order_id"] for r in board["rows"]), call.__name__
		assert orders["active"] not in read and orders["partly_out"] not in read, call.__name__
	assert orders["sleep_out"] in read


def test_each_delivery_is_found_through_the_visits_sales_order_index(cleanup):
	"""V3 ticket 40: the board's latest delivery per order, and its open pickups, are looked up by the visits'
	`sales_order_id` index. Without it MariaDB walked every visit by `creation` for each order: 5.8 s on
	nhk-test.local, 6 s on live."""
	from nhk.api import office

	assert frappe.get_meta("Technician Visit Entry").get_field("sales_order_id").search_index
	assert frappe.db.get_column_index("tabTechnician Visit Entry", "sales_order_id", unique=False)
	_every_kind_of_rental(cleanup)
	frappe.set_user(OFFICE_USER)
	for call in (office.pickups, office.sleep_study_pickups):
		_board, _read, (query, values) = _orders_read(call)
		plan = frappe.db.sql("explain " + query, values, as_dict=True)
		visits = [p for p in plan if p["table"] in ("d2", "p")]
		assert visits, plan
		for p in visits:
			assert p["type"] in ("ref", "eq_ref", "index_subquery", "unique_subquery"), plan
			assert p["key"] and p["key"] != "creation", plan


if __name__ == "__main__":
	import harness
	raise SystemExit(harness.run(sys.modules[__name__]))

