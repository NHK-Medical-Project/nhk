"""The Technician Planner map (V3 ticket 34, prototype): `nhk.api.planner`.

Run with the server test runner (evidence/03): it imports this module and calls `harness.run`.

Real orders are borrowed and put back (`cleanup.restore`); every visit, cache row and comment a test makes
is deleted afterwards. Nominatim is never reached: `planner._call_nominatim` is replaced in every test that
locates anything.
"""

import json
import os
import re
import sys
from contextlib import contextmanager

import frappe
from frappe.utils import add_days, getdate, today

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from test_ops import _as, office_only, technician_only

ASSIGNEE = "NHK-TEC-002"  # test_staff_api.PILOT_TECH
OTHER = "NHK-TEC-003"  # test_staff_api.OTHER_TECH
APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIDE = {"date_from": "2000-01-01", "date_to": "2100-01-01"}


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _jobs(**kwargs):
	from nhk.api import planner

	return _as(office_only(), planner.jobs, **{**WIDE, **kwargs})["jobs"]


def _job(job_id, **kwargs):
	return next((j for j in _jobs(**kwargs) if j["id"] == job_id), None)


def _order_fields(cleanup, so):
	"""Snapshot what the assign paths write on an order and its rows."""
	for field in ("status", "modified", "custom_technician_id_before_delivered", "custom_technician_id_pickup",
				  "pickup_date", "pickup_reason", "pickup_remark"):
		cleanup.restore("Sales Order", so, field)
	for item in frappe.get_all("Sales Order Item", filters={"parent": so}, pluck="name"):
		for field in ("child_status", "technician_id_before_deliverd", "technician_id_after_delivered",
					  "pickup_date", "pickup_reason", "pickup_remark"):
			cleanup.restore("Sales Order Item", item, field)


def _forget_what_assigning_made(cleanup, so, since):
	"""Register the visits, comments and versions an assignment made on `so` after `since`."""
	frappe.set_user("Administrator")
	visits = frappe.get_all("Technician Visit Entry", filters={"sales_order_id": so, "creation": (">=", since)},
							pluck="name")
	for name in visits:
		cleanup.add("Technician Visit Entry", name)
		for tech in (ASSIGNEE, OTHER):
			cleanup.restore_after_delete("Technician Details", tech, "total_amount_settled")
	# Comments and versions on any of the order's visits: reassigning writes them on a visit made before `since`.
	every_visit = frappe.get_all("Technician Visit Entry", filters={"sales_order_id": so}, pluck="name")
	for doctype, names in (("Sales Order", [so]), ("Technician Visit Entry", every_visit)):
		if not names:
			continue
		for name in frappe.get_all("Comment", filters={"reference_doctype": doctype, "reference_name": ("in", names),
													   "creation": (">=", since)}, pluck="name"):
			cleanup.add("Comment", name)
		for name in frappe.get_all("Version", filters={"ref_doctype": doctype, "docname": ("in", names),
													   "creation": (">=", since)}, pluck="name"):
			cleanup.add("Version", name)
	return visits


def _waiting_first_technician(order_type):
	"""A real submitted order that waits for its first technician, as the desk offers Assign Technician."""
	from nhk.api import ops

	for name in frappe.get_all(
		"Sales Order", filters={"docstatus": 1, "order_type": order_type, "status": "Order"},
		order_by="transaction_date desc", pluck="name", limit=50,
	):
		order = frappe.get_doc("Sales Order", name)
		order.has_undelivered_item = ops._has_undelivered_item(name)
		if not ops._why_not_assign_technician(order) and not frappe.db.exists(
				"Technician Visit Entry", {"sales_order_id": name, "status": "Assigned"}) and not _has_visit_gps(order):
			return name
	raise AssertionError("no %s order waiting for a technician on this site" % order_type)


def _has_visit_gps(order):
	"""Whether a technician's GPS from an earlier visit would place this patient (it comes before every other
	source), so the tests about the other sources use orders without one."""
	return bool(frappe.db.sql("""select 1 from `tabTechnician Visit Entry` v
		left join `tabSales Order` so on so.name = v.sales_order_id
		where (v.sales_order_id = %(so)s or v.patient_id = %(c)s or so.customer = %(c)s)
			and (ifnull(v.start_latitude, 0) != 0 or ifnull(v.complete_latitude, 0) != 0) limit 1""",
		{"so": order.name, "c": order.customer}))


def _approved_rental(cleanup):
	"""A real rental with no visit at all, set Approved for the test and put back afterwards."""
	so = frappe.db.sql("""select so.name from `tabSales Order` so where so.docstatus = 1 and so.order_type = 'Rental'
		and ifnull(so.custom_referrer, '') != ''
		and not exists(select 1 from `tabTechnician Visit Entry` v where v.sales_order_id = so.name)
		order by so.transaction_date desc limit 1""")[0][0]
	_order_fields(cleanup, so)
	frappe.db.set_value("Sales Order", so, "status", "Approved", update_modified=False)
	return so


def _ready_for_pickup(cleanup, category="Order"):
	"""A real rental with a Referrer and no open pickup, set Ready for Pickup for the test and delivered at
	`category`. Not `test_pickup._order`: the order it picks has no Referrer, which a save now needs (known
	issue 53). With `category` None, one that has no Delivery visit at all, and none is made."""
	from test_pickup import _delivery

	no_first = """and not exists(select 1 from `tabTechnician Visit Entry` d
			where d.sales_order_id = so.name and d.type = 'Delivery')""" if category is None else ""
	so = frappe.db.sql(f"""select so.name from `tabSales Order` so where so.order_type = 'Rental' and so.docstatus = 1
		and ifnull(so.custom_referrer, '') != '' and not exists(select 1 from `tabTechnician Visit Entry` v
			where v.sales_order_id = so.name and v.status = 'Assigned') {no_first}
		order by so.modified desc limit 1""")[0][0]
	_order_fields(cleanup, so)
	cleanup.restore("Sales Order", so, "end_date")
	frappe.db.set_value("Sales Order", so, "status", "Ready for Pickup", update_modified=False)
	for item in frappe.get_all("Sales Order Item", filters={"parent": so}, pluck="name"):
		frappe.db.set_value("Sales Order Item", item, "child_status", "Active", update_modified=False)
	if category is not None:
		_delivery(cleanup, so, category=category)
	return so


def _running_order():
	from test_office import _order

	return _order()


def _visit(cleanup, response="Pending", type_="Delivery", sales_order=None):
	from test_staff_api import _visit as visit

	so = sales_order or _running_order()
	_order_fields(cleanup, so)
	return visit(cleanup, response=response, type_=type_, sales_order=so)


def _customer_of(so):
	return frappe.db.get_value("Sales Order", so, "customer")


def _place_customer(cleanup, customer, lat=None, lng=None, permanent_address=None, pincode=None, city=None):
	for field in ("custom_google_map_latitude", "custom_google_map_longitude", "custom_latitude",
				  "custom_longitude", "deli_latitude", "deli_longitude", "permanent_address", "delivery_address",
				  "pincode", "city", "deli_pincode", "deli_city"):
		cleanup.restore("Customer", customer, field)
	frappe.db.set_value("Customer", customer, {
		"custom_google_map_latitude": lat, "custom_google_map_longitude": lng,
		"custom_latitude": None, "custom_longitude": None, "deli_latitude": None, "deli_longitude": None,
		"permanent_address": permanent_address, "delivery_address": None,
		"pincode": pincode, "city": city, "deli_pincode": None, "deli_city": None,
	}, update_modified=False)


def _clear_order_address(cleanup, so, address=None):
	"""The order's address is `address` alone (the planner reads the order's, as `addresses.for_order` does)."""
	for field in ("permanent_address", "permanent_address_link", "delivery_address"):
		cleanup.restore("Sales Order", so, field)
	frappe.db.set_value("Sales Order", so, {"permanent_address": address, "permanent_address_link": None,
											"delivery_address": None}, update_modified=False)


def _forget_cache(cleanup, queries):
	"""Register the cache rows for `queries` (and drop any already there, so the test starts clean)."""
	from nhk.api import planner

	for query in queries:
		key = planner.cache_key(query)
		if frappe.db.exists(planner.CACHE_DOCTYPE, key):
			frappe.delete_doc(planner.CACHE_DOCTYPE, key, force=True, ignore_permissions=True)
		cleanup.add(planner.CACHE_DOCTYPE, key)


@contextmanager
def _fake_nominatim(answers):
	"""Replace the functions that reach the network. `answers` maps a query text to (lat, lng) or None, and a
	Maps link to the URL it leads to.

	Yields the list of queries and links asked, in order; sleeping is recorded, not done."""
	from nhk.api import planner

	asked, slept = [], []
	call, sleep, follow = planner._call_nominatim, planner._sleep, planner._follow_link

	def fake_follow(url):
		asked.append(url)
		return answers.get(url)

	def fake(params):
		query = params.get("q") or params.get("postalcode") or params.get("city")
		asked.append(query)
		found = answers.get(query)
		return [{"lat": str(found[0]), "lon": str(found[1]), "display_name": query}] if found else []

	planner._call_nominatim, planner._sleep, planner._follow_link = fake, slept.append, fake_follow
	try:
		yield asked, slept
	finally:
		planner._call_nominatim, planner._sleep, planner._follow_link = call, sleep, follow


# --------------------------------------------------------------------------
# which jobs wait for a technician
# --------------------------------------------------------------------------

def test_a_sales_order_waiting_for_its_first_technician_is_a_waiting_technician_visit(cleanup):
	so = _waiting_first_technician("Sales")
	job = _job("order:" + so)
	assert job, "the waiting Sales order is not on the map"
	assert (job["kind"], job["state"], job["assign_by"], job["assignable"]) == (
		"Technician visit", "waiting", "first_technician", True), job
	assert job["sales_order"] == so and job["customer"] == _customer_of(so)
	start, ordered = frappe.db.get_value("Sales Order", so, ["start_date", "transaction_date"])
	assert job["date"] == str(start or ordered), job
	assert not job["technician_id"]


def test_a_service_order_waiting_for_its_first_technician_is_a_service_job(cleanup):
	so = _waiting_first_technician("Service")
	job = _job("order:" + so)
	assert job and (job["kind"], job["state"], job["assign_by"]) == ("Service", "waiting", "first_technician"), job


def test_an_approved_rental_with_no_visit_waits_for_its_technician_visit(cleanup):
	so = _approved_rental(cleanup)
	job = _job("order:" + so)
	assert job and (job["kind"], job["state"], job["assign_by"]) == ("Technician visit", "waiting", "delivery"), job


def test_a_rental_ready_for_pickup_with_nobody_on_it_is_a_waiting_pickup(cleanup):
	so = _ready_for_pickup(cleanup)
	job = _job("pickup:" + so)
	assert job and (job["kind"], job["state"], job["assign_by"]) == ("Pickup", "waiting", "pickup"), job
	pickup_date, end_date, ordered = frappe.db.get_value("Sales Order", so, ["pickup_date", "end_date", "transaction_date"])
	assert job["date"] == str(getdate(pickup_date or end_date or ordered)), job


def test_an_assigned_visit_not_done_is_shown_muted_with_its_technician(cleanup):
	visit = _visit(cleanup, response="Accepted", type_="Pickup")
	job = _job("visit:" + visit)
	assert job, "the open visit is not on the map"
	assert (job["kind"], job["state"], job["assign_by"], job["assignable"]) == (
		"Pickup", "assigned", "reassign", True), job
	assert job["technician_id"] == ASSIGNEE and job["technician_name"], job
	assert job["technician_response"] == "Accepted"


def test_a_visit_someone_has_arrived_at_cannot_be_moved_from_the_map(cleanup):
	visit = _visit(cleanup, response="Accepted")
	frappe.db.set_value("Technician Visit Entry", visit, "started_at", frappe.utils.now_datetime())
	job = _job("visit:" + visit)
	assert job and job["state"] == "assigned" and job["started"] and not job["assignable"], job


def test_a_rejected_visit_waits_for_a_technician_again(cleanup):
	visit = _visit(cleanup, response="Rejected", type_="Technician Assignment For Service")
	job = _job("visit:" + visit)
	assert job and (job["kind"], job["state"], job["assign_by"], job["assignable"]) == (
		"Service", "rejected", "reassign", True), job


def test_jobs_on_finished_orders_are_not_shown(cleanup):
	from test_office import _order

	visit = _visit(cleanup, response="Pending", sales_order=_order(finished=True))
	assert not _job("visit:" + visit)


def test_no_job_says_delivery(cleanup):
	"""Owner's rule (16 Dec): NHK never says "Delivery" on screen; it says "Technician visit"."""
	_visit(cleanup, response="Pending", type_="Delivery")
	for job in _jobs():
		for field in ("kind", "state", "stage"):
			assert "deliver" not in str(job[field]).lower(), job


def test_the_date_kind_and_area_filters(cleanup):
	so = _waiting_first_technician("Sales")
	start, ordered = frappe.db.get_value("Sales Order", so, ["start_date", "transaction_date"])
	day = str(start or ordered)  # the date a new technician visit goes by (owner, 18 Dec)
	customer = _customer_of(so)
	_place_customer(cleanup, customer)
	_clear_order_address(cleanup, so, "12 Test Lane, Koramangala, Bangalore 560034")

	assert _job("order:" + so, date_from=day, date_to=day)
	assert not _job("order:" + so, date_from=str(add_days(day, 1)), date_to=str(add_days(day, 9)))
	assert _job("order:" + so, kinds=json.dumps(["Technician visit"]))
	assert not _job("order:" + so, kinds=json.dumps(["Pickup", "Service"]))
	assert _job("order:" + so, area="koramangala")
	assert not _job("order:" + so, area="Whitefield-not-there")


def test_the_default_window_is_the_last_30_days_to_30_days_ahead(cleanup):
	from nhk.api import planner

	answer = _as(office_only(), planner.jobs)
	assert (answer["date_from"], answer["date_to"]) == (str(add_days(today(), -30)), str(add_days(today(), 30)))


# --------------------------------------------------------------------------
# where a patient is
# --------------------------------------------------------------------------

def test_saved_customer_coordinates_place_the_pin_exactly(cleanup):
	so = _waiting_first_technician("Sales")
	_place_customer(cleanup, _customer_of(so), lat="12.9716", lng="77.5946")
	job = _job("order:" + so)
	assert (job["lat"], job["lng"], job["precision"], job["approximate"]) == (12.9716, 77.5946, "exact", False), job


def test_saved_coordinates_typed_the_wrong_way_round_are_read_the_right_way_round(cleanup):
	"""A real patient on nhk-test.local has latitude 77.80, longitude 12.75: the pin landed in the Arctic."""
	so = _waiting_first_technician("Sales")
	_place_customer(cleanup, _customer_of(so), lat="77.8003616", lng="12.7472495")
	job = _job("order:" + so)
	assert (job["lat"], job["lng"], job["precision"]) == (12.7472495, 77.8003616, "exact"), job


def test_saved_coordinates_outside_india_are_not_used(cleanup):
	so = _waiting_first_technician("Sales")
	_clear_order_address(cleanup, so)
	_place_customer(cleanup, _customer_of(so), lat="51.5072", lng="-0.1276", permanent_address="")
	job = _job("order:" + so)
	assert job["lat"] is None and job["precision"] is None, job


def test_an_address_not_looked_up_yet_has_no_location_and_the_list_never_calls_nominatim(cleanup):
	so = _waiting_first_technician("Sales")
	address = "77 Never Looked Up Road, Testpura, Bangalore 560999"
	_place_customer(cleanup, _customer_of(so))
	_clear_order_address(cleanup, so, address)
	from nhk.api import planner

	_forget_cache(cleanup, [c.query for c in planner.candidates({"address": address})])
	with _fake_nominatim({}) as (asked, _slept):
		job = _job("order:" + so)
	assert asked == [], asked
	assert job["lat"] is None and job["precision"] is None and job["address"] == address, job


def test_candidates_go_address_then_locality_then_pin_code_then_city(cleanup):
	from nhk.api import planner

	found = planner.candidates({"address": "Sy no 1, 1st cross 2nd main\nBehind Shiva temple\nYemalur Bangalore 560037"})
	assert [(c.precision, c.query) for c in found] == [
		("address", "Sy no 1, 1st cross 2nd main, Behind Shiva temple, Yemalur Bangalore 560037"),
		("area", "Behind Shiva temple, Yemalur Bangalore"),
		("area", "Yemalur Bangalore"),
		("pincode", "560037"),
		("city", "Bengaluru"),
	], found
	# A Maps link is not an address; a PIN code and city on the Customer win over guessing from the text.
	found = planner.candidates({"address": "https://maps.app.goo.gl/abc Flat 4, Indiranagar",
								"pincode": "560038", "city": "Bangalore"})
	assert [(c.precision, c.query) for c in found] == [
		("address", "Flat 4, Indiranagar"), ("area", "Indiranagar"), ("pincode", "560038"), ("city", "Bangalore"),
	], found
	assert planner.candidates({"address": ""}) == []


def test_locate_falls_back_to_the_pin_code_and_marks_the_pin_approximate(cleanup):
	from nhk.api import planner

	so = _waiting_first_technician("Sales")
	address = "Flat 9, Unknown Apartments, 560034"
	_place_customer(cleanup, _customer_of(so))
	_clear_order_address(cleanup, so, address)
	_forget_cache(cleanup, [c.query for c in planner.candidates({"address": address})])

	with _fake_nominatim({"560034": (12.9352, 77.6245)}) as (asked, _slept):
		summary = planner.locate([_job("order:" + so)])
	assert asked == ["Flat 9, Unknown Apartments, 560034", "Unknown Apartments", "560034"], asked
	assert summary["located"] == 1 and summary["lookups"] == 3, summary
	job = _job("order:" + so)
	assert (job["lat"], job["lng"], job["precision"], job["approximate"]) == (12.9352, 77.6245, "pincode", True), job


def test_an_address_is_never_looked_up_twice_even_when_it_was_not_found(cleanup):
	from nhk.api import planner

	so = _waiting_first_technician("Sales")
	address = "Nowhere House, 560001"
	_place_customer(cleanup, _customer_of(so))
	_clear_order_address(cleanup, so, address)
	_forget_cache(cleanup, [c.query for c in planner.candidates({"address": address})])

	with _fake_nominatim({"Bengaluru": (12.97, 77.59)}) as (asked, _slept):
		planner.locate([_job("order:" + so)])
		first = list(asked)
		planner.locate([_job("order:" + so)])
	assert first == ["Nowhere House, 560001", "560001"], first
	assert asked == first, "the second run asked Nominatim again: %s" % asked[len(first):]
	row = frappe.get_doc(planner.CACHE_DOCTYPE, planner.cache_key(address))
	assert not row.found and row.query == address


def test_locate_waits_a_second_between_requests(cleanup):
	from nhk.api import planner

	so = _waiting_first_technician("Sales")
	address = "Slow Street, Slowpura, 560002"
	_place_customer(cleanup, _customer_of(so))
	_clear_order_address(cleanup, so, address)
	_forget_cache(cleanup, [c.query for c in planner.candidates({"address": address})])

	with _fake_nominatim({}) as (asked, slept):
		planner.locate([_job("order:" + so)])
	assert len(asked) >= 2
	assert len(slept) >= len(asked) - 1 and all(s >= planner.SECONDS_BETWEEN_REQUESTS for s in slept), slept
	assert planner.SECONDS_BETWEEN_REQUESTS >= 1


def test_locate_stops_at_its_cap(cleanup):
	from nhk.api import planner

	so = _waiting_first_technician("Sales")
	address = "Capped Road, Cappura, Bangalore 560003"
	_place_customer(cleanup, _customer_of(so))
	_clear_order_address(cleanup, so, address)
	_forget_cache(cleanup, [c.query for c in planner.candidates({"address": address})])

	with _fake_nominatim({}) as (asked, _slept):
		summary = planner.locate([_job("order:" + so)], max_lookups=2)
	assert len(asked) == 2 and summary["lookups"] == 2 and summary["stopped_at_cap"], summary
	assert planner.MAX_LOOKUPS_PER_RUN <= 300


def test_the_request_names_the_planner_and_asks_for_india_only(cleanup):
	from nhk.api import planner

	url, params, headers = planner.nominatim_request(planner.Candidate("pincode", "560037"))
	assert url == "https://nominatim.openstreetmap.org/search"
	assert "NHK Technician Planner" in headers["User-Agent"]
	assert params["countrycodes"] == "in" and params["format"] == "jsonv2" and params["limit"] == 1
	assert params["postalcode"] == "560037" and "q" not in params
	_url, params, _headers = planner.nominatim_request(planner.Candidate("address", "12 MG Road, Bengaluru"))
	assert params["q"] == "12 MG Road, Bengaluru"


def test_locate_missing_queues_one_run_at_a_time(cleanup):
	from nhk.api import planner

	queued = []
	enqueue = planner._enqueue
	planner._enqueue = lambda **kwargs: queued.append(kwargs)
	frappe.cache.delete_value(planner.STATUS_KEY)
	try:
		first = _as(office_only(), planner.locate_missing)
		assert first["state"] == "queued" and len(queued) == 1, (first, queued)
		again = _as(office_only(), planner.locate_missing)
		assert len(queued) == 1 and again["state"] == "queued", (again, queued)
		assert _as(office_only(), planner.locate_status)["state"] == "queued"
	finally:
		planner._enqueue = enqueue
		frappe.cache.delete_value(planner.STATUS_KEY)


# --------------------------------------------------------------------------
# technicians and km
# --------------------------------------------------------------------------

def _check_in(cleanup, technician, lat, lng, minutes_ago=5):
	at = frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-minutes_ago)
	doc = frappe.get_doc({"doctype": "Technician Check In", "technician_id": technician, "kind": "Duty",
						  "checked_in_at": at, "closed_at": at, "close_reason": "Auto closed",
						  "latitude": lat, "longitude": lng}).insert(ignore_permissions=True)
	frappe.db.set_value("Technician Check In", doc.name, "checked_in_at", at, update_modified=False)
	cleanup.add("Technician Check In", doc.name)
	return doc.name


def test_technicians_are_sent_without_any_position_or_last_seen_time(cleanup):
	"""Owner, 19 Dec: no technician on the map. `jobs` names them for the assign dialog, nothing more (V3 ticket 43)."""
	from nhk.api import planner

	_check_in(cleanup, ASSIGNEE, 12.95, 77.65, minutes_ago=2)
	rows = _as(office_only(), planner.jobs, **WIDE)["technicians"]
	row = next(r for r in rows if r["technician_id"] == ASSIGNEE)
	assert set(row) == {"technician_id", "technician_name", "mobile_number"}, row
	assert row["technician_name"], row


def test_there_is_no_nearest_technician_by_position_any_more(cleanup):
	"""The selected pin's "nearest technicians" was measured from where each was last seen (V3 ticket 43)."""
	from nhk.api import planner

	assert not hasattr(planner, "nearest_technicians")


def test_the_trip_gives_km_between_consecutive_pins_and_the_total(cleanup):
	from nhk.api import planner
	from nhk.api.distance import straight_line_km

	points = [[12.90, 77.60], [12.95, 77.65], [12.97, 77.59]]
	trip = _as(office_only(), planner.trip, json.dumps(points))
	legs = [round(straight_line_km(points[i], points[i + 1]), 1) for i in range(2)]
	assert trip["legs"] == legs and trip["total_km"] == round(sum(legs), 1), trip
	assert _as(office_only(), planner.trip, json.dumps(points[:1])) == {"legs": [], "total_km": 0}


# --------------------------------------------------------------------------
# assigning a group through the desk's own paths
# --------------------------------------------------------------------------

def _assign(job_ids, **kwargs):
	from nhk.api import planner

	kwargs.setdefault("technician_id", ASSIGNEE)
	return _as(office_only(), planner.assign, json.dumps(job_ids), **kwargs)["results"]


def test_assigning_a_sales_order_goes_through_the_desks_assign_technician(cleanup):
	so = _waiting_first_technician("Sales")
	_order_fields(cleanup, so)
	since = frappe.utils.now_datetime()
	try:
		results = _assign(["order:" + so], technician_category="Order")
	finally:
		visits = _forget_what_assigning_made(cleanup, so, since)
	assert results == [{"id": "order:" + so, "ok": True, "message": results[0]["message"]}], results
	assert frappe.db.get_value("Sales Order", so, ["status", "custom_technician_id_before_delivered"]) == (
		"Technician Assigned", ASSIGNEE)
	assert len(visits) == 1
	visit = frappe.get_doc("Technician Visit Entry", visits[0])
	assert (visit.type, visit.technician_id, visit.technician_category) == (
		"Technician Assignment For Sales", ASSIGNEE, "Order")
	assert visit.assigned_by == office_only()


def test_assigning_an_approved_rental_goes_through_the_desks_ready_for_delivery(cleanup):
	so = _approved_rental(cleanup)
	since = frappe.utils.now_datetime()
	try:
		results = _assign(["order:" + so], technician_category="Order")
	finally:
		visits = _forget_what_assigning_made(cleanup, so, since)
	assert results[0]["ok"], results
	assert frappe.db.get_value("Sales Order", so, ["status", "custom_technician_id_before_delivered"]) == (
		"Ready for Delivery", ASSIGNEE)
	visit = frappe.get_doc("Technician Visit Entry", visits[0])
	assert (visit.type, visit.technician_id, visit.technician_category) == ("Delivery", ASSIGNEE, "Order")


def test_assigning_a_pickup_goes_through_assign_pickup_for_order(cleanup):
	so = _ready_for_pickup(cleanup, category="Order")
	since = frappe.utils.now_datetime()
	try:
		results = _assign(["pickup:" + so], pickup_date=str(add_days(today(), 1)), slot="Afternoon")
	finally:
		visits = _forget_what_assigning_made(cleanup, so, since)
	assert results[0]["ok"], results
	visit = frappe.get_doc("Technician Visit Entry", visits[0])
	assert (visit.type, visit.technician_id, visit.technician_category, visit.slot) == (
		"Pickup", ASSIGNEE, "Order", "Afternoon")


def test_assigning_a_rejected_visit_reassigns_it(cleanup):
	visit = _visit(cleanup, response="Rejected")
	frappe.db.set_value("Technician Visit Entry", visit, "technician_id", OTHER)
	since = frappe.utils.now_datetime()
	so = frappe.db.get_value("Technician Visit Entry", visit, "sales_order_id")
	try:
		results = _assign(["visit:" + visit])
	finally:
		_forget_what_assigning_made(cleanup, so, since)
	assert results[0]["ok"], results
	assert frappe.db.get_value("Technician Visit Entry", visit, ["technician_id", "technician_response"]) == (
		ASSIGNEE, "Pending")


def test_a_category_is_needed_for_a_first_technician_and_nothing_is_written_without_it(cleanup):
	so = _waiting_first_technician("Sales")
	results = _assign(["order:" + so])
	assert not results[0]["ok"] and "category" in results[0]["message"].lower(), results
	assert frappe.db.get_value("Sales Order", so, "status") == "Order"


def test_a_job_no_longer_waiting_is_refused_and_the_others_still_go(cleanup):
	so = _ready_for_pickup(cleanup, category="Order")
	busy = _visit(cleanup, response="Accepted")
	frappe.db.set_value("Technician Visit Entry", busy, "started_at", frappe.utils.now_datetime())
	since = frappe.utils.now_datetime()
	try:
		results = _assign(["visit:" + busy, "order:NO-SUCH-ORDER", "pickup:" + so],
						  pickup_date=str(add_days(today(), 1)), slot="Morning")
	finally:
		_forget_what_assigning_made(cleanup, so, since)
	by_id = {r["id"]: r for r in results}
	assert not by_id["visit:" + busy]["ok"] and not by_id["order:NO-SUCH-ORDER"]["ok"], results
	assert by_id["pickup:" + so]["ok"], results
	assert frappe.db.get_value("Technician Visit Entry", busy, "technician_id") == ASSIGNEE


# --------------------------------------------------------------------------
# who may use it, and how the desk reaches it
# --------------------------------------------------------------------------

def test_only_the_office_uses_the_planner(cleanup):
	from nhk.api import planner

	for fn, args in ((planner.jobs, ()), (planner.assign, ("[]", ASSIGNEE)), (planner.locate_missing, ()),
					 (planner.trip, ("[]",))):
		try:
			_as(technician_only(), fn, *args)
		except frappe.PermissionError:
			continue
		raise AssertionError("%s let a technician in" % fn.__name__)


def test_the_app_ships_the_page_and_a_shortcut_on_the_operations_workspace(cleanup):
	page = json.load(open(os.path.join(APP, "nhk", "page", "technician_planner", "technician_planner.json")))
	assert (page["name"], page["module"], page["standard"]) == ("technician-planner", "nhk", "Yes")
	assert sorted(r["role"] for r in page["roles"]) == ["NHK Admin", "System Manager"]

	workspace = next(w for w in json.load(open(os.path.join(APP, "fixtures", "workspace.json")))
					 if w["name"] == "Operations")
	shortcut = next(s for s in workspace["shortcuts"] if s["label"] == "Technician Planner")
	assert shortcut["url"] == "/app/technician-planner", shortcut
	content = json.loads(workspace["content"])
	assert any(b["type"] == "shortcut" and b["data"]["shortcut_name"] == "Technician Planner" for b in content)


def test_the_page_calls_whitelisted_functions_and_never_says_delivery(cleanup):
	script = open(os.path.join(APP, "nhk", "page", "technician_planner", "technician_planner.js")).read()
	called = set(re.findall(r"""["'](nhk\.api\.[\w.]+)["']""", script))
	assert {"nhk.api.planner.jobs", "nhk.api.planner.trip",
			"nhk.api.planner.assign", "nhk.api.planner.locate_missing", "nhk.api.planner.locate_status"} <= called
	for path in called:
		assert frappe.get_attr(path) in frappe.whitelisted, path
	shown = re.findall(r"""__\(\s*["'`]([^"'`]*)""", script)
	assert not [s for s in shown if "deliver" in s.lower()], shown
	assert "tile.openstreetmap.org" in script and "OpenStreetMap" in script


def test_the_page_draws_no_technician_and_no_rental_due_back(cleanup):
	"""Owner, 19 Dec (V3 ticket 43): no black boxes with a technician's initials and "last seen", and pickups only
	for orders Ready for Pickup. The office marker and the patients' pins stay."""
	folder = os.path.join(APP, "nhk", "page", "technician_planner")
	script = open(os.path.join(folder, "technician_planner.js")).read()
	style = open(os.path.join(folder, "technician_planner.css")).read()
	for gone in ("nhk-tp-tech", "last seen", "this.technicians", "nearest", "on_duty", "due_back", "due back",
				 "pickup_reason", "pickup_remark"):
		assert gone not in script.lower(), gone
	assert "nhk-tp-tech" not in style
	assert "nhk-tp-office" in script and "nhk-tp-office" in style and "circleMarker" in script


def test_a_migrate_installs_the_page_and_the_cache(cleanup):
	from nhk.api import planner

	assert frappe.db.exists("Page", "technician-planner")
	assert frappe.db.exists("DocType", planner.CACHE_DOCTYPE)


# --------------------------------------------------------------------------
# review follow-ups
# --------------------------------------------------------------------------

def test_two_spellings_of_one_address_share_one_cache_row_and_both_get_the_pin(cleanup):
	from nhk.api import planner

	jobs = [{"precision": None, "candidates": [["address", "1 Same Street, Samepura"]], "known": None},
			{"precision": None, "candidates": [["address", "1 SAME STREET,  SAMEPURA"]], "known": None}]
	_forget_cache(cleanup, ["1 Same Street, Samepura"])
	with _fake_nominatim({"1 Same Street, Samepura": (12.91, 77.61)}) as (asked, _slept):
		planner.locate(jobs)
	assert asked == ["1 Same Street, Samepura"], asked
	placed = [{"known": None, "candidates": [planner.Candidate(*c) for c in j["candidates"]]} for j in jobs]
	planner._place(placed)
	assert [(p["lat"], p["precision"]) for p in placed] == [(12.91, "address"), (12.91, "address")], placed


def test_state_and_country_words_are_never_looked_up_as_a_locality(cleanup):
	from nhk.api import planner

	found = planner.candidates({"address": "12 Lake Road, Yemalur, Bengaluru, Karnataka, India - 560037"})
	assert [(c.precision, c.query) for c in found] == [
		("address", "12 Lake Road, Yemalur, Bengaluru, Karnataka, India - 560037"),
		("area", "Yemalur, Bengaluru"), ("area", "Yemalur"), ("pincode", "560037"), ("city", "Bengaluru"),
	], found


def test_an_answer_far_from_the_office_counts_as_not_found(cleanup):
	from nhk.api import planner

	_forget_cache(cleanup, ["Far Away Street, 560555", "560555"])
	jobs = [{"precision": None, "candidates": [["address", "Far Away Street, 560555"], ["pincode", "560555"]]}]
	with _fake_nominatim({"Far Away Street, 560555": (28.61, 77.21), "560555": (12.93, 77.62)}) as (asked, _slept):
		summary = planner.locate(jobs)
	assert asked == ["Far Away Street, 560555", "560555"] and summary["located"] == 1, (asked, summary)
	assert not frappe.db.get_value(planner.CACHE_DOCTYPE, planner.cache_key("Far Away Street, 560555"), "found")


def test_a_repeated_or_malformed_id_is_one_refusal_not_a_second_visit(cleanup):
	so = _waiting_first_technician("Sales")
	_order_fields(cleanup, so)
	since = frappe.utils.now_datetime()
	try:
		results = _assign(["order:" + so, "order:" + so, "nonsense"], technician_category="Order")
	finally:
		visits = _forget_what_assigning_made(cleanup, so, since)
	assert [r["id"] for r in results] == ["order:" + so, "nonsense"], results
	assert results[0]["ok"] and not results[1]["ok"], results
	assert len(visits) == 1, visits


# --------------------------------------------------------------------------
# more sources: visit GPS, Plus Codes, Maps links (Lily, 18 Dec)
# --------------------------------------------------------------------------

def _done_visit(cleanup, so, lat, lng, field="complete"):
	"""A finished visit on `so` with the technician's GPS at the patient's home."""
	doc = frappe.get_doc({"doctype": "Technician Visit Entry", "technician_id": ASSIGNEE, "sales_order_id": so,
						  "patient_id": _customer_of(so), "type": "Delivery", "status": "Delivered",
						  "technician_category": "Order", "kilometers": 5, "technician_response": "Accepted",
						  "%s_latitude" % field: lat, "%s_longitude" % field: lng}).insert(ignore_permissions=True)
	cleanup.add("Technician Visit Entry", doc.name)
	for tech in (ASSIGNEE, OTHER):
		cleanup.restore_after_delete("Technician Details", tech, "total_amount_settled")
	return doc.name


def test_a_technicians_gps_at_an_earlier_visit_comes_first(cleanup):
	so = _ready_for_pickup(cleanup)
	_place_customer(cleanup, _customer_of(so), lat="12.9716", lng="77.5946")
	_done_visit(cleanup, so, 12.9001, 77.6101, field="start")
	job = _job("pickup:" + so)
	assert (job["lat"], job["lng"], job["precision"], job["approximate"]) == (12.9001, 77.6101, "gps", False), job


def test_the_latest_visit_gps_of_the_same_patient_places_a_new_order(cleanup):
	so = _waiting_first_technician("Sales")
	older = _running_order()
	customer = frappe.db.get_value("Sales Order", older, "customer")
	cleanup.restore("Sales Order", so, "customer")
	frappe.db.set_value("Sales Order", so, "customer", customer, update_modified=False)
	_place_customer(cleanup, customer)
	_done_visit(cleanup, older, 12.95, 77.65)
	job = _job("order:" + so)
	assert job["precision"] == "gps" and (job["lat"], job["lng"]) != (None, None), job


def test_plus_codes_decode_full_and_short(cleanup):
	from nhk.api import planner

	lat, lng = 12.9716, 77.5946
	full = planner.encode_plus_code(lat, lng)
	assert full.startswith("7J4V") and full[8] == "+", full
	back = planner.decode_plus_code(full)
	assert abs(back[0] - lat) < 0.0002 and abs(back[1] - lng) < 0.0002, back
	short = full[4:]
	near = planner.decode_plus_code(short, reference=(12.8010, 77.6958))
	assert abs(near[0] - lat) < 0.0002 and abs(near[1] - lng) < 0.0002, (short, near)
	assert planner.decode_plus_code("not a code") is None


def test_a_plus_code_in_the_address_places_the_pin_without_any_lookup(cleanup):
	from nhk.api import planner

	so = _waiting_first_technician("Sales")
	code = planner.encode_plus_code(12.9352, 77.6245)[4:]
	_place_customer(cleanup, _customer_of(so))
	_clear_order_address(cleanup, so, "%s, Koramangala, Bengaluru" % code)
	with _fake_nominatim({}) as (asked, _slept):
		job = _job("order:" + so)
	assert asked == [] and job["precision"] == "pluscode" and not job["approximate"], job
	assert abs(job["lat"] - 12.9352) < 0.0002 and abs(job["lng"] - 77.6245) < 0.0002, job


def test_a_maps_link_is_followed_once_and_its_coordinates_place_the_pin(cleanup):
	from nhk.api import planner

	so = _waiting_first_technician("Sales")
	link = "https://maps.app.goo.gl/V3TestPlannerLink1"
	_place_customer(cleanup, _customer_of(so))
	_clear_order_address(cleanup, so, "%s\nFlat 2, Nowhere Street, 560111" % link)
	_forget_cache(cleanup, [link] + [c.query for c in planner.candidates({"address": "Flat 2, Nowhere Street, 560111"})])
	answers = {link: "https://www.google.com/maps/place/Somewhere/@12.97,77.59,17z/data=!3d12.9712!4d77.5946"}
	with _fake_nominatim(answers) as (asked, _slept):
		planner.locate([_job("order:" + so)])
		planner.locate([_job("order:" + so)])
	assert asked == [link], asked
	job = _job("order:" + so)
	assert (job["lat"], job["lng"], job["precision"], job["approximate"]) == (12.9712, 77.5946, "link", False), job


def test_coordinates_are_read_from_every_shape_of_maps_url(cleanup):
	from nhk.api import planner

	assert planner.coordinates_in_url("https://www.google.com/maps/@12.91,77.62,15z") == (12.91, 77.62)
	assert planner.coordinates_in_url("https://maps.google.com/?q=12.93,77.61") == (12.93, 77.61)
	assert planner.coordinates_in_url("https://www.google.com/maps/search/12.94,+77.63?entry=tts") == (12.94, 77.63)
	code = planner.encode_plus_code(12.9352, 77.6245)
	found = planner.coordinates_in_url("https://www.google.com/maps/place/%s" % code.replace("+", "%2B"))
	assert found and abs(found[0] - 12.9352) < 0.0002, found
	assert planner.coordinates_in_url("https://www.google.com/maps/place/Some+Shop") is None


# --------------------------------------------------------------------------
# owner, 18 Dec: drafts to plan, the date each job goes by; 19 Dec: pickups only Ready for Pickup
# --------------------------------------------------------------------------

def _a_draft(cleanup):
	"""A real draft Sales Order, its date fields snapshot and put back."""
	name = frappe.get_all("Sales Order", filters={"docstatus": 0}, order_by="creation desc", pluck="name", limit=1)
	if not name:
		raise AssertionError("no draft Sales Order on this site")
	for field in ("custom_of_study_date", "delivery_date", "transaction_date", "custom_of_kind", "custom_of_test",
				  "custom_of_products", "sales_person", "custom_of_patient_name"):
		cleanup.restore("Sales Order", name[0], field)
	return name[0]


def test_a_draft_order_is_a_to_plan_pin_that_cannot_be_assigned(cleanup):
	so = _a_draft(cleanup)
	frappe.db.set_value("Sales Order", so, {"custom_of_kind": "Rent", "custom_of_test": None,
		"custom_of_products": "Oxygen Concentrator (7 days)", "custom_of_patient_name": "V3 TEST Draft Patient"},
		update_modified=False)
	job = _job("draft:" + so)
	assert job, "the draft is not on the map"
	assert (job["kind"], job["state"], job["assignable"], job["assign_by"]) == ("To plan", "draft", False, None), job
	assert (job["category"], job["requested"], job["patient_name"]) == (
		"Rent", "Oxygen Concentrator (7 days)", "V3 TEST Draft Patient"), job
	assert job["pcc"] == frappe.db.get_value("Sales Order", so, "sales_person"), job
	assert job["sales_order"] == so and not job["technician_id"]
	assert _job("draft:" + so, kinds=json.dumps(["To plan"]))
	assert not _job("draft:" + so, kinds=json.dumps(["Technician visit", "Pickup", "Service"]))


def test_a_sleep_study_draft_is_in_the_sleep_study_category(cleanup):
	so = _a_draft(cleanup)
	frappe.db.set_value("Sales Order", so, {"custom_of_kind": "Diagnostic Study", "custom_of_test": "Sleep Study Test"},
						update_modified=False)
	assert _job("draft:" + so)["category"] == "Sleep Study"


def test_a_draft_goes_by_its_study_date_then_its_requested_date_then_its_order_date(cleanup):
	so = _a_draft(cleanup)
	frappe.db.set_value("Sales Order", so, {"custom_of_study_date": "2026-12-24", "delivery_date": "2026-12-22",
											"transaction_date": "2026-12-20"}, update_modified=False)
	job = _job("draft:" + so)
	assert (job["date"], job["date_label"]) == ("2026-12-24", "Study date"), job
	frappe.db.set_value("Sales Order", so, "custom_of_study_date", None, update_modified=False)
	job = _job("draft:" + so)
	assert (job["date"], job["date_label"]) == ("2026-12-22", "Requested date"), job
	frappe.db.set_value("Sales Order", so, "delivery_date", None, update_modified=False)
	job = _job("draft:" + so)
	assert (job["date"], job["date_label"]) == ("2026-12-20", "Order date"), job


def test_a_draft_is_never_assigned_and_the_reason_is_given(cleanup):
	so = _a_draft(cleanup)
	results = _assign(["draft:" + so], technician_category="Order")
	assert not results[0]["ok"] and "draft" in results[0]["message"].lower(), results
	assert frappe.db.get_value("Sales Order", so, "docstatus") == 0
	assert not frappe.db.exists("Technician Visit Entry", {"sales_order_id": so})


def test_a_new_technician_visit_goes_by_the_orders_start_date(cleanup):
	so = _waiting_first_technician("Sales")
	for field in ("start_date", "transaction_date"):
		cleanup.restore("Sales Order", so, field)
	frappe.db.set_value("Sales Order", so, {"start_date": "2026-12-03", "transaction_date": "2026-12-01"},
						update_modified=False)
	job = _job("order:" + so)
	assert (job["date"], job["date_label"]) == ("2026-12-03", "Start date"), job
	frappe.db.set_value("Sales Order", so, "start_date", None, update_modified=False)
	job = _job("order:" + so)
	assert (job["date"], job["date_label"]) == ("2026-12-01", "Order date"), job


def test_an_assigned_visit_goes_by_its_scheduled_date(cleanup):
	visit = _visit(cleanup, response="Accepted")
	frappe.db.set_value("Technician Visit Entry", visit, "scheduled_datetime", "2026-12-21 13:00:00")
	job = _job("visit:" + visit)
	assert (job["date"], job["date_label"]) == ("2026-12-21", "Scheduled"), job


def _active_rental_ending(cleanup, days=2):
	"""A real Active rental with a Referrer and no open visit, its end date `days` days ahead. Never a V3 TEST order
	(the desk check's seed)."""
	so = frappe.db.sql("""select so.name from `tabSales Order` so where so.order_type = 'Rental' and so.docstatus = 1
		and ifnull(so.custom_referrer, '') != '' and so.customer_name not like 'V3 TEST%%'
		and not exists(select 1 from `tabTechnician Visit Entry` v
			where v.sales_order_id = so.name and v.status = 'Assigned')
		order by so.modified desc limit 1""")[0][0]
	_order_fields(cleanup, so)
	cleanup.restore("Sales Order", so, "end_date")
	frappe.db.set_value("Sales Order", so, {"status": "Active", "end_date": add_days(today(), days), "pickup_date": None},
						update_modified=False)
	for item in frappe.get_all("Sales Order Item", filters={"parent": so}, pluck="name"):
		frappe.db.set_value("Sales Order Item", item, "child_status", "Active", update_modified=False)
	return so


def test_an_active_rental_ending_is_not_a_pickup_on_the_map(cleanup):
	"""Owner, 19 Dec (V3 ticket 43): pickups are only the orders marked Ready for Pickup."""
	so = _active_rental_ending(cleanup, days=2)
	assert not [j for j in _jobs(date_from=today(), date_to=str(add_days(today(), 7))) if j["sales_order"] == so], so
	assert not [j for j in _jobs() if j["assign_by"] == "due_back" or j["stage"].startswith("Due back")
				or j["date_label"] == "Due back"]


def test_an_active_rental_cannot_be_given_out_as_a_pickup_from_the_map(cleanup):
	so = _active_rental_ending(cleanup, days=2)
	since = frappe.utils.now_datetime()
	try:
		results = _assign(["pickup:" + so], pickup_date=str(add_days(today(), 2)) + " 09:00:00", slot="Morning")
	finally:
		_forget_what_assigning_made(cleanup, so, since)
	assert not results[0]["ok"] and "no longer waiting" in results[0]["message"], results
	assert frappe.db.get_value("Sales Order", so, "status") == "Active"
	assert not frappe.db.exists("Technician Visit Entry", {"sales_order_id": so, "creation": (">=", since)})


def test_a_ready_for_pickup_order_by_its_end_date_never_says_due_back(cleanup):
	so = _ready_for_pickup(cleanup)
	frappe.db.set_value("Sales Order", so, {"pickup_date": None, "end_date": add_days(today(), 3)}, update_modified=False)
	job = _job("pickup:" + so)
	assert (job["date"], job["date_label"]) == (str(add_days(today(), 3)), "End date"), job
	assert job["stage"] == "Waiting for a technician", job


def test_the_page_gets_no_pickup_reasons(cleanup):
	"""They were for readying a rental due back; an order Ready for Pickup already has its reason."""
	from nhk.api import planner

	assert "pickup_reasons" not in _as(office_only(), planner.jobs, **WIDE)


def test_a_submitted_order_is_named_by_its_customer_a_draft_by_the_form_answer(cleanup):
	so = _waiting_first_technician("Sales")
	cleanup.restore("Sales Order", so, "custom_of_patient_name")
	frappe.db.set_value("Sales Order", so, "custom_of_patient_name", "Someone Else Typed", update_modified=False)
	job = _job("order:" + so)
	assert job["patient_name"] == frappe.db.get_value("Sales Order", so, "customer_name").strip(), job
	draft = _a_draft(cleanup)
	frappe.db.set_value("Sales Order", draft, "custom_of_patient_name", "V3 TEST Form Answer", update_modified=False)
	assert _job("draft:" + draft)["patient_name"] == "V3 TEST Form Answer"


def test_a_ready_for_pickup_order_keeps_the_reason_and_remark_it_was_readied_with(cleanup):
	"""The map passes no reason or remark: `assign_pickup_for_order` keeps the order's, as the desk does."""
	so = _ready_for_pickup(cleanup, category="Order")
	frappe.db.set_value("Sales Order", so, {"pickup_reason": "Patient recovered", "pickup_remark": "V3 TEST readied"},
						update_modified=False)
	since = frappe.utils.now_datetime()
	try:
		results = _assign(["pickup:" + so], pickup_date=str(add_days(today(), 2)) + " 09:00:00", slot="Morning")
	finally:
		_forget_what_assigning_made(cleanup, so, since)
	assert results[0]["ok"], results
	assert frappe.db.get_value("Sales Order", so, ["pickup_reason", "pickup_remark"]) == (
		"Patient recovered", "V3 TEST readied")


def test_a_ready_for_pickup_order_with_no_first_visit_asks_for_the_pickup_category_in_planner_words(cleanup):
	so = _ready_for_pickup(cleanup, category=None)
	since = frappe.utils.now_datetime()
	try:
		results = _assign(["pickup:" + so], pickup_date=str(add_days(today(), 2)) + " 09:00:00", slot="Morning")
	finally:
		_forget_what_assigning_made(cleanup, so, since)
	assert not results[0]["ok"] and "pickup category" in results[0]["message"].lower(), results
	assert "deliver" not in results[0]["message"].lower(), results
	assert frappe.db.get_value("Sales Order", so, "status") == "Ready for Pickup"
