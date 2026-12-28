"""Behaviour of the technician staff app API (`nhk.api.staff`).

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_staff_api.py
"""

import io
import sys
from datetime import datetime, timedelta

import frappe

sys.path.insert(0, __file__.rsplit("/", 1)[0])

PILOT_TECH = "NHK-TEC-002"  # Basawaraj -- the one technician with real assignments
PILOT_USER = "basawaraja.nhkmedical@gmail.com"
OTHER_TECH = "NHK-TEC-003"
OTHER_USER = "suvam.nirmalhealthcare@gmail.com"


def _visit(cleanup, technician=PILOT_TECH, user=PILOT_USER, age_days=0, status="Assigned",
		   type_="Delivery", response="Accepted", sales_order=None):
	"""Create a Technician Visit Entry owned by `technician`, `age_days` old.

	Accepted by default: most tests here are about what happens *after* the
	technician has taken the job on, and the acceptance gate has its own tests.
	"""
	so = sales_order or frappe.db.get_value(
		"Technician Visit Entry", {"sales_order_id": ("is", "set")}, "sales_order_id"
	)
	doc = frappe.get_doc({
		"doctype": "Technician Visit Entry",
		"technician_id": technician,
		"technician_user_id": user,
		"sales_order_id": so,
		"type": type_,
		"status": status,
		"technician_category": "Order",
		"kilometers": 5,
		"technician_response": response,
	}).insert(ignore_permissions=True)
	cleanup.add("Technician Visit Entry", doc.name)
	# Deleting the visit subtracts its charge from the technician's settled total
	# (`TechnicianVisitEntry.on_trash`) -- see `Cleanup.restore_after_delete`.
	# Reassignment tests elsewhere move visits; restore both pilot technicians.
	for tech in {technician, PILOT_TECH, OTHER_TECH}:
		cleanup.restore_after_delete("Technician Details", tech, "total_amount_settled")

	if age_days:
		old = datetime.now() - timedelta(days=age_days)
		frappe.db.set_value("Technician Visit Entry", doc.name, "creation", old, update_modified=False)
		frappe.db.set_value("Technician Visit Entry", doc.name, "scheduled_datetime", old, update_modified=False)

	frappe.share.add("Technician Visit Entry", doc.name, user, read=1, write=1)
	return doc.name


def _as(user):
	frappe.set_user(user)


def _on_duty(cleanup, user=PILOT_USER):
	"""Put `user` on duty and register the check-in for cleanup.

	Reading anything at all needs this now: `my_jobs` and `job` refuse off duty.
	"""
	from nhk.api import staff

	_as(user)
	duty = staff.start_duty()
	# Never claim a duty this test did not start: it would be a real
	# technician's, and the clean-up would delete it (see
	# `Cleanup.set_aside_real_checkins`, which should make this impossible).
	assert not duty["already_on_duty"], "a real duty check-in was still open during a test"
	return cleanup.add("Technician Check In", duty["name"])


# --------------------------------------------------------------------------
# identity and ownership
# --------------------------------------------------------------------------

def test_my_jobs_returns_only_the_callers_jobs(cleanup):
	from nhk.api import staff

	mine = _visit(cleanup)
	theirs = _visit(cleanup, technician=OTHER_TECH, user=OTHER_USER)

	_on_duty(cleanup)
	names = {j["name"] for j in staff.my_jobs()}
	assert mine in names, "own job missing from my_jobs"
	assert theirs not in names, "my_jobs leaked another technician's job"


def test_job_refuses_a_foreign_visit(cleanup):
	from nhk.api import staff

	theirs = _visit(cleanup, technician=OTHER_TECH, user=OTHER_USER)
	_on_duty(cleanup)
	try:
		staff.job(theirs)
	except frappe.DoesNotExistError:
		return
	raise AssertionError("staff.job returned another technician's visit")


def test_my_jobs_hides_the_stale_backlog_by_default(cleanup):
	from nhk.api import staff

	fresh = _visit(cleanup, age_days=1)
	stale = _visit(cleanup, age_days=40)

	_on_duty(cleanup)
	names = {j["name"] for j in staff.my_jobs()}
	assert fresh in names, "fresh job missing"
	assert stale not in names, "40-day-old job should be in the backlog, not the day list"

	backlog = {j["name"] for j in staff.my_jobs(include_backlog=True)}
	assert stale in backlog, "backlog view should include the stale job"


# --------------------------------------------------------------------------
# duty check-in
# --------------------------------------------------------------------------

def test_start_duty_creates_a_duty_checkin(cleanup):
	from nhk.api import staff

	_as(PILOT_USER)
	res = staff.start_duty(latitude=12.97, longitude=77.59, accuracy=8.0)
	cleanup.add("Technician Check In", res["name"])

	assert res["kind"] == "Duty"
	assert staff.duty_status()["on_duty"] is True


def test_duty_lasts_past_midnight_until_the_technician_checks_out(cleanup):
	"""Decided 2026-09-29: no automatic checkout at midnight."""
	from nhk.api import staff

	_as(PILOT_USER)
	res = staff.start_duty(latitude=12.97, longitude=77.59)
	cleanup.add("Technician Check In", res["name"])

	yesterday = datetime.now() - timedelta(days=1)
	frappe.db.set_value("Technician Check In", res["name"], "checked_in_at", yesterday)

	assert staff.duty_status()["on_duty"] is True, "duty started yesterday ended by itself"
	staff.end_duty()
	assert staff.duty_status()["on_duty"] is False


def test_checking_out_closes_every_open_duty(cleanup):
	"""With no midnight expiry a stray second duty would outlive the checkout."""
	from nhk.api import staff

	_as(PILOT_USER)
	first = cleanup.add("Technician Check In", staff.start_duty()["name"])
	frappe.db.set_value("Technician Check In", first, "checked_in_at",
						datetime.now() - timedelta(days=2))
	# A second open duty, as a double tap or an old record could leave.
	second = cleanup.add("Technician Check In", frappe.get_doc({
		"doctype": "Technician Check In", "technician_id": PILOT_TECH, "technician_user_id": PILOT_USER,
		"kind": "Duty", "checked_in_at": datetime.now(),
	}).insert(ignore_permissions=True).name)

	staff.end_duty()
	for name in (first, second):
		assert frappe.db.get_value("Technician Check In", name, "closed_at"), "%s was left open" % name


def test_my_jobs_refuses_off_duty(cleanup):
	"""Off duty there is nothing to read -- not a filtered list, nothing.

	A phone that is not on shift should not be holding patient names, addresses
	and outstanding balances on screen.
	"""
	from nhk.api import staff
	from nhk.api.guards import OffDuty

	_visit(cleanup)
	_as(PILOT_USER)
	try:
		staff.my_jobs()
	except OffDuty:
		return
	raise AssertionError("my_jobs answered off duty")


def test_job_refuses_off_duty(cleanup):
	from nhk.api import staff
	from nhk.api.guards import OffDuty

	visit = _visit(cleanup)
	_as(PILOT_USER)
	try:
		staff.job(visit)
	except OffDuty:
		return
	raise AssertionError("job answered off duty")


def test_end_duty_closes_the_day_and_records_where(cleanup):
	from nhk.api import staff

	duty = _on_duty(cleanup)
	res = staff.end_duty(latitude=12.34, longitude=77.65, accuracy=9.0)

	assert res["on_duty"] is False
	assert staff.duty_status()["on_duty"] is False

	closed = frappe.get_doc("Technician Check In", duty)
	assert closed.closed_at, "end_duty should close the duty check-in"
	assert closed.close_reason == "Day ended"
	assert round(closed.closed_latitude, 2) == 12.34, "going off duty must record where"
	assert round(closed.closed_longitude, 2) == 77.65


def test_end_duty_closes_an_open_visit_checkin(cleanup):
	"""An arrival must not outlive the shift it happened in."""
	from nhk.api import staff

	visit = _visit(cleanup)
	_on_duty(cleanup)
	ci = cleanup.add("Technician Check In", staff.check_in(visit, latitude=12.9, longitude=77.5)["name"])

	res = staff.end_duty(latitude=12.9, longitude=77.5)
	assert res["closed_visit"] == visit

	closed = frappe.get_doc("Technician Check In", ci)
	assert closed.closed_at, "the open visit check-in should have been closed with the day"
	assert closed.close_reason == "Day ended"


def test_end_duty_is_idempotent(cleanup):
	from nhk.api import staff

	_on_duty(cleanup)
	staff.end_duty()
	again = staff.end_duty()
	assert again["already_off_duty"] is True, "a second end_duty should not be an error"


# --------------------------------------------------------------------------
# accepting and rejecting
# --------------------------------------------------------------------------

def test_checkin_requires_accepting_the_job_first(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup, response="Pending")
	_on_duty(cleanup)
	try:
		staff.check_in(visit, latitude=12.9, longitude=77.5)
	except frappe.ValidationError as exc:
		assert "accept" in str(exc).lower(), "the message should say to accept first, got: %s" % exc
		return
	raise AssertionError("check_in should refuse a job the technician has not accepted")


def test_accept_then_check_in(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup, response="Pending")
	_on_duty(cleanup)

	res = staff.accept_job(visit)
	assert res["technician_response"] == "Accepted"
	assert res["already_accepted"] is False

	cleanup.add("Technician Check In", staff.check_in(visit, latitude=12.9, longitude=77.5)["name"])
	assert frappe.db.get_value("Technician Visit Entry", visit, "started_at")


def test_accept_is_idempotent(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup, response="Pending")
	_on_duty(cleanup)

	staff.accept_job(visit)
	assert staff.accept_job(visit)["already_accepted"] is True


def test_reject_needs_a_reason(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup, response="Pending")
	_on_duty(cleanup)
	try:
		staff.reject_job(visit, reason="   ")
	except frappe.ValidationError:
		return
	raise AssertionError("a rejection with no reason gives the office nothing to act on")


def test_reject_hides_the_job_but_leaves_it_assigned(cleanup):
	"""Reassignment is the office's decision -- rejecting must not unassign."""
	from nhk.api import staff

	visit = _visit(cleanup, response="Pending")
	_on_duty(cleanup)

	staff.reject_job(visit, reason="Customer asked to come tomorrow")

	row = frappe.db.get_value(
		"Technician Visit Entry", visit,
		["status", "technician_id", "technician_user_id", "technician_response", "rejection_reason"],
		as_dict=True,
	)
	assert row.status == "Assigned", "rejecting must not move the status"
	assert row.technician_id == PILOT_TECH, "rejecting must not unassign the visit"
	assert row.technician_user_id == PILOT_USER
	assert row.technician_response == "Rejected"
	assert row.rejection_reason

	assert visit not in {j["name"] for j in staff.my_jobs()}, "a rejected job should drop out of the day list"


REASONS = [
	"Off Duty",
	"Bike Service",
	"Going for a different order not in my route",
	"Feeling unwell",
	"Patient Cancelled",
	"Patient Postponed",
	"Others",
]


def _rejected_with(cleanup, reason, note=None):
	from nhk.api import staff

	visit = _visit(cleanup, response="Pending")
	_as(PILOT_USER)
	try:
		staff.reject_job(visit, reason, note=note)
	finally:
		_as("Administrator")
	return frappe.db.get_value("Technician Visit Entry", visit, "rejection_reason")


def test_the_rejection_reasons_are_the_offices_list(cleanup):
	"""User, 2026-09-29: the reasons a technician can reject a job for."""
	from nhk.api import staff

	_as(PILOT_USER)
	try:
		assert staff.rejection_reasons() == REASONS
	finally:
		_as("Administrator")


def test_a_listed_reason_is_stored_as_it_is(cleanup):
	assert _rejected_with(cleanup, "Patient Postponed") == "Patient Postponed"
	# However the phone capitalised it.
	assert _rejected_with(cleanup, "feeling UNWELL") == "Feeling unwell"


def test_others_needs_the_technicians_own_words(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup, response="Pending")
	_as(PILOT_USER)
	try:
		staff.reject_job(visit, "Others")
	except frappe.ValidationError:
		pass
	else:
		raise AssertionError("'Others' was accepted with nothing said")
	finally:
		_as("Administrator")

	assert _rejected_with(cleanup, "Others", note="Road flooded near Silk Board") == "Others: Road flooded near Silk Board"


def test_free_text_from_an_older_app_is_kept_as_others(cleanup):
	"""The notification's reply box and older app builds send free text; it is
	kept, under Others, rather than refused."""
	assert _rejected_with(cleanup, "Customer asked to come tomorrow") == "Others: Customer asked to come tomorrow"


def test_rejected_job_cannot_be_checked_in(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup, response="Pending")
	_on_duty(cleanup)
	staff.reject_job(visit, reason="Wrong area")

	try:
		staff.check_in(visit, latitude=12.9, longitude=77.5)
	except frappe.ValidationError:
		return
	raise AssertionError("check_in should refuse a rejected job")


def test_cannot_reject_after_arriving(cleanup):
	"""Arriving is a commitment; unwinding one is the office's job."""
	from nhk.api import staff

	visit = _visit(cleanup)
	_on_duty(cleanup)
	cleanup.add("Technician Check In", staff.check_in(visit, latitude=12.9, longitude=77.5)["name"])

	try:
		staff.reject_job(visit, reason="Changed my mind")
	except frappe.ValidationError:
		return
	raise AssertionError("a job already under way should not be rejectable")


# --------------------------------------------------------------------------
# visit check-in
# --------------------------------------------------------------------------

def test_visit_checkin_requires_being_on_duty(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup)
	_as(PILOT_USER)
	try:
		staff.check_in(visit, latitude=12.97, longitude=77.59)
	except frappe.ValidationError:
		return
	raise AssertionError("check_in should require an open duty check-in")


def test_second_visit_checkin_auto_closes_the_first(cleanup):
	from nhk.api import staff

	a, b = _visit(cleanup), _visit(cleanup)
	_on_duty(cleanup)

	first = staff.check_in(a, latitude=12.9, longitude=77.5)
	cleanup.add("Technician Check In", first["name"])
	second = staff.check_in(b, latitude=12.9, longitude=77.5)
	cleanup.add("Technician Check In", second["name"])

	closed = frappe.get_doc("Technician Check In", first["name"])
	assert closed.closed_at, "the first visit check-in should have been auto-closed"
	assert closed.close_reason == "Auto closed", "auto-close must be distinguishable from a real completion"


def test_undo_checkin_works_inside_the_window_and_not_outside(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup)
	_on_duty(cleanup)

	ci = staff.check_in(visit, latitude=12.9, longitude=77.5)
	cleanup.add("Technician Check In", ci["name"])
	staff.undo_check_in(ci["name"])
	assert frappe.db.get_value("Technician Check In", ci["name"], "close_reason") == "Reversed by technician"

	ci2 = staff.check_in(visit, latitude=12.9, longitude=77.5)
	cleanup.add("Technician Check In", ci2["name"])
	old = datetime.now() - timedelta(minutes=30)
	frappe.db.set_value("Technician Check In", ci2["name"], "checked_in_at", old)
	try:
		staff.undo_check_in(ci2["name"])
	except frappe.ValidationError:
		return
	raise AssertionError("undo should be refused after the 15 minute window")


# --------------------------------------------------------------------------
# completion
# --------------------------------------------------------------------------

def test_complete_job_requires_a_visit_checkin(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup)
	_on_duty(cleanup)
	try:
		staff.complete_job(visit, kilometers=12)
	except frappe.ValidationError:
		return
	raise AssertionError("complete_job should require a visit check-in")


def test_complete_job_rejects_a_non_integer_distance(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup)
	_on_duty(cleanup)
	cleanup.add("Technician Check In", staff.check_in(visit, latitude=12.9, longitude=77.5)["name"])
	try:
		staff.complete_job(visit, kilometers=12.4)
	except frappe.ValidationError:
		return
	raise AssertionError("distance must be a whole number so it cannot fall in a slab gap")


def test_complete_job_ignores_a_client_supplied_charge(cleanup):
	from nhk.api import staff
	import inspect

	sig = inspect.signature(staff.complete_job)
	assert "charges" not in sig.parameters, (
		"complete_job must not accept charges -- the slab calculation is the only source"
	)


def test_complete_job_reports_an_office_completion(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup)
	_on_duty(cleanup)
	cleanup.add("Technician Check In", staff.check_in(visit, latitude=12.9, longitude=77.5)["name"])

	frappe.set_user("Administrator")
	frappe.db.set_value("Technician Visit Entry", visit, "status", "Delivered")
	_as(PILOT_USER)

	try:
		staff.complete_job(visit, kilometers=12)
	except frappe.ValidationError as exc:
		assert "office" in str(exc).lower(), "the message should say the office completed it, got: %s" % exc
		return
	raise AssertionError("complete_job should refuse a visit the office already completed")


def test_a_failed_sales_order_leaves_the_visit_untouched(cleanup):
	"""The bug the no-commit rule in `nhk.api.visits` exists to prevent.

	`nhk.custom_script.change_status` commits. When the app closed visits with
	it, before the Sales Order was advanced, a `make_delivered` failure -- "Item Is Not Reserved",
	which happens routinely -- left the visit `Delivered` in the database while
	the request rolled back and the app was told the job had failed. The office
	saw a completed job; the technician saw an error and a job still open.
	"""
	from nhk.api import staff

	visit = _visit(cleanup)
	_on_duty(cleanup)
	ci = cleanup.add("Technician Check In", staff.check_in(visit, latitude=12.9, longitude=77.5)["name"])

	# Commit the fixture so the rollback below only takes back what complete_job
	# did -- anything it left behind survived a commit of its own, which is the
	# failure being tested.
	frappe.db.commit()

	from nhk.api import visits

	original = visits._advance_sales_order
	visits._advance_sales_order = lambda *a, **kw: frappe.throw("Item Is Not Reserved")
	try:
		staff.complete_job(visit, kilometers=12)
	except frappe.ValidationError:
		pass
	else:
		raise AssertionError("complete_job should have surfaced the Sales Order failure")
	finally:
		visits._advance_sales_order = original
		# What the request handler does when an endpoint throws.
		frappe.db.rollback()

	status = frappe.db.get_value("Technician Visit Entry", visit, "status")
	assert status == "Assigned", (
		"the visit was left %s after the Sales Order failed -- the app says the job "
		"is open and the desk says it is done" % status
	)
	assert not frappe.db.get_value("Technician Check In", ci, "closed_at"), (
		"the arrival was closed for a completion that did not happen"
	)


def test_delivery_hands_the_sales_order_a_customer_it_can_link(cleanup):
	"""`make_delivered` writes its `customer_name` argument into `Item.customer_n`,
	which is a **Link to Customer** -- so it wants the docname (NHK-CUS-0105), not
	the display name. Customers here are named by series, so passing
	`patient_name` threw `Could not find Customer: <person>` on every delivery.

	Captures the argument instead of letting the call run: whether the real
	`make_delivered` gets far enough to validate the link depends on the order's
	stock state, and the contract being pinned here does not.
	"""
	from nhk.api import visits
	from erpnext.selling.doctype.sales_order import sales_order as so_module

	visit = _visit(cleanup)
	doc = frappe.get_doc("Technician Visit Entry", visit)
	if not doc.sales_order_id:
		raise AssertionError("fixture visit carries no sales order")

	# A display name that is deliberately not any Customer's docname.
	frappe.db.set_value("Technician Visit Entry", visit, "patient_name", "Dr Not A Docname")
	doc.reload()

	captured = {}
	original = so_module.make_delivered
	so_module.make_delivered = lambda docname, customer_name, *a, **kw: captured.update(
		docname=docname, customer_name=customer_name
	)
	try:
		visits._advance_sales_order(doc, "Delivered")
	finally:
		so_module.make_delivered = original
		frappe.db.rollback()

	passed = captured.get("customer_name")
	assert frappe.db.exists("Customer", passed), (
		"make_delivered was handed %r, which is not a Customer docname -- "
		"Item.customer_n is a Link and this throws 'Could not find Customer'" % passed
	)
	assert passed == frappe.db.get_value("Sales Order", doc.sales_order_id, "customer"), (
		"the delivery should name the order's own customer, got %r" % passed
	)


def test_delivery_completes_on_a_dispatched_order(cleanup):
	"""The normal case, which used to fail.

	A rental order is `DISPATCHED` while the technician is on the road. Moving
	it to `Active` fires the core `validate_technician_visit`, which sets every
	open Delivery visit on the order to `Delivered` itself. When the visit was
	still `Assigned` at that point, the `Assigned -> Delivered` change that
	followed found it already `Delivered` and threw "Invalid status change",
	rolling the whole completion back.

	`make_delivered` is replaced by the part of it that matters here -- the
	order's status change, through the real core validation -- because the real
	one also needs the device to be in reserved stock.
	"""
	from nhk.api import staff
	from erpnext.selling.doctype.sales_order import sales_order as so_module

	so = frappe.db.get_value("Sales Order", {"order_type": "Rental", "docstatus": 1}, "name")
	cleanup.restore("Sales Order", so, "status")
	frappe.db.set_value("Sales Order", so, "status", "DISPATCHED", update_modified=False)

	visit = _visit(cleanup, sales_order=so)
	_on_duty(cleanup)
	cleanup.add("Technician Check In", staff.check_in(visit, latitude=12.9, longitude=77.5)["name"])

	def goes_active(docname, *a, **kw):
		order = frappe.get_doc("Sales Order", docname)
		order.status = "Active"
		order.validate_technician_visit()
		frappe.db.set_value("Sales Order", docname, "status", "Active", update_modified=False)

	original = so_module.make_delivered
	so_module.make_delivered = goes_active
	try:
		result = staff.complete_job(visit, kilometers=12)
	finally:
		so_module.make_delivered = original

	assert result["status"] == "Delivered", "delivery closed at %r" % result["status"]
	assert result["charges"], "the delivery was closed without a charge"


def test_distance_drives_the_slab_charge(cleanup):
	"""The payout must come from the distance, not from a default or a caller."""
	name = _visit(cleanup)
	doc = frappe.get_doc("Technician Visit Entry", name)

	# Order / Delivery / 21-40 km is the 200 rupee slab.
	doc.kilometers = 25
	doc.save(ignore_permissions=True)
	assert doc.charges == 200, "expected the 21-40km delivery slab (200), got %s" % doc.charges

	# Moving into the next band must re-price.
	doc.kilometers = 45
	doc.save(ignore_permissions=True)
	assert doc.charges == 300, "expected the 41-50km delivery slab (300), got %s" % doc.charges


def test_pickup_prices_from_the_pickup_column(cleanup):
	name = _visit(cleanup, type_="Pickup")
	doc = frappe.get_doc("Technician Visit Entry", name)
	doc.kilometers = 25
	doc.save(ignore_permissions=True)
	assert doc.charges == 150, "pickup at 21-40km should be 150, got %s" % doc.charges


# --------------------------------------------------------------------------
# Sales and Service orders
# --------------------------------------------------------------------------

#: Visit type -> (Sales Order `order_type`, status the app closes the visit at).
#: A Sales or Service order is assigned from the Sales Order form, which creates
#: a visit of the first two types; `Service` is the one a rental's service call
#: creates. The desk closes all three through `change_status_sales`.
ORDER_FLOW_TYPES = {
	"Technician Assignment For Sales": ("Sales", "Installation Done"),
	"Technician Assignment For Service": ("Service", "Service Done"),
	"Service": ("Service", "Service Done"),
}


def _assigned_order(cleanup, order_type):
	"""A real submitted order of `order_type`, put in `Technician Assigned`.

	Snapshots everything the completion (and the visit's own `on_update`) may
	write on the order, so the harness puts it back.
	"""
	so = frappe.db.get_value("Sales Order", {"order_type": order_type, "docstatus": 1}, "name")
	if not so:
		raise AssertionError("no submitted %s order on this site to test against" % order_type)

	cleanup.restore("Sales Order", so, "status")
	cleanup.restore("Sales Order", so, "custom_technician_id_before_delivered")
	for item in frappe.get_all("Sales Order Item", filters={"parent": so}, pluck="name"):
		cleanup.restore("Sales Order Item", item, "child_status")
		cleanup.restore("Sales Order Item", item, "technician_id_before_deliverd")

	frappe.db.set_value("Sales Order", so, "status", "Technician Assigned", update_modified=False)
	return so


def test_job_names_a_completion_for_every_order_visit_type(cleanup):
	"""The app shows the complete button off `completion_status`. With no entry
	here a Sales or Service order's visit could be accepted and checked in to,
	and then never closed."""
	from nhk.api import staff

	visits = {t: _visit(cleanup, type_=t) for t in ORDER_FLOW_TYPES}
	_on_duty(cleanup)

	for type_, (_order_type, expected) in ORDER_FLOW_TYPES.items():
		got = staff.job(visits[type_])["completion_status"]
		assert got == expected, "%s should close at %r, job() said %r" % (type_, expected, got)


def _complete_order_flow_visit(cleanup, type_):
	from nhk.api import staff

	order_type, expected = ORDER_FLOW_TYPES[type_]
	so = _assigned_order(cleanup, order_type)
	visit = _visit(cleanup, type_=type_, sales_order=so)
	_on_duty(cleanup)
	cleanup.add("Technician Check In", staff.check_in(visit, latitude=12.9, longitude=77.5)["name"])

	result = staff.complete_job(visit, kilometers=12)

	assert result["status"] == expected, "%s closed at %r, expected %r" % (type_, result["status"], expected)
	assert result["completed_at"], "completion time was not recorded"
	assert frappe.db.get_value("Sales Order", so, "status") == "Technician Work Done", (
		"the %s order was left %r -- the desk moves it to Technician Work Done"
		% (order_type, frappe.db.get_value("Sales Order", so, "status"))
	)
	items = frappe.get_all("Sales Order Item", filters={"parent": so}, pluck="child_status")
	assert items and all(s == "Technician Work Done" for s in items), (
		"order items were left %r" % items
	)


def test_installation_visit_completes_a_sales_order(cleanup):
	_complete_order_flow_visit(cleanup, "Technician Assignment For Sales")


def test_service_assignment_visit_completes_a_service_order(cleanup):
	_complete_order_flow_visit(cleanup, "Technician Assignment For Service")


def test_service_visit_completes(cleanup):
	_complete_order_flow_visit(cleanup, "Service")


def test_order_flow_completion_leaves_an_order_past_assignment_alone(cleanup):
	"""The desk only moves an order that is still `Technician Assigned`. One the
	office has already taken further is not the app's to pull back."""
	from nhk.api import staff

	so = _assigned_order(cleanup, "Service")
	frappe.db.set_value("Sales Order", so, "status", "SO Completed", update_modified=False)
	visit = _visit(cleanup, type_="Technician Assignment For Service", sales_order=so)
	_on_duty(cleanup)
	cleanup.add("Technician Check In", staff.check_in(visit)["name"])

	assert staff.complete_job(visit, kilometers=3)["status"] == "Service Done"
	assert frappe.db.get_value("Sales Order", so, "status") == "SO Completed"


def test_endpoints_reject_a_caller_who_is_not_a_technician(cleanup):
	from nhk.api import staff
	from nhk.api.guards import NotATechnician

	frappe.set_user("Administrator")
	try:
		staff.my_jobs()
	except NotATechnician:
		return
	raise AssertionError("my_jobs must not answer for a non-technician")


def test_duty_is_idempotent(cleanup):
	from nhk.api import staff

	_as(PILOT_USER)
	first = staff.start_duty()
	cleanup.add("Technician Check In", first["name"])
	second = staff.start_duty()

	assert second["name"] == first["name"], "a second start_duty should not open a new day"
	assert second["already_on_duty"] is True


# --------------------------------------------------------------------------
# attachments
# --------------------------------------------------------------------------

class _MultipartPost:
	"""Binds `frappe.request` to the multipart POST the phone makes.

	A real `werkzeug` request rather than a stub with a `files` attribute: the
	File doctype reads other things off `frappe.request` while it saves (the
	host, to build the URL), so a stub fails somewhere unrelated to what the
	test is about.
	"""

	def __init__(self, visit_id, filename, content):
		from werkzeug.test import EnvironBuilder
		from werkzeug.wrappers import Request

		builder = EnvironBuilder(
			method="POST",
			data={"visit_id": visit_id, "file": (io.BytesIO(content), filename)},
		)
		self.request = Request(builder.get_environ())

	def __enter__(self):
		self._previous = getattr(frappe.local, "request", None)
		frappe.local.request = self.request
		return self.request

	def __exit__(self, *exc):
		frappe.local.request = self._previous


# A one-pixel PNG: real bytes, so the File doctype's own handling is exercised.
_PNG = bytes.fromhex(
	"89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
	"0000000d49444154789c63f8cfc0f01f00050001ff89993d1d"
	"0000000049454e44ae426082"
)


def _attach(cleanup, visit, filename="doorstep.png", content=_PNG):
	from nhk.api import staff

	with _MultipartPost(visit, filename, content):
		res = staff.attach_to_job(visit)
	cleanup.add("File", res["name"])
	return res


def test_attach_to_job_stores_a_private_file_on_the_visit(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup)
	_on_duty(cleanup)

	res = _attach(cleanup, visit)

	doc = frappe.get_doc("File", res["name"])
	assert doc.attached_to_doctype == "Technician Visit Entry"
	assert doc.attached_to_name == visit, "file landed on the wrong visit"
	assert doc.is_private == 1, "a doorstep photo must not be served from /files/"

	listed = {f["name"] for f in staff.job_attachments(visit)}
	assert res["name"] in listed, "the upload is missing from job_attachments"

	in_job = {f["name"] for f in staff.job(visit)["attachments"]}
	assert res["name"] in in_job, "job() should carry the attachments in the same round trip"


def test_attach_to_job_refuses_a_foreign_visit(cleanup):
	theirs = _visit(cleanup, technician=OTHER_TECH, user=OTHER_USER)
	_on_duty(cleanup)

	try:
		_attach(cleanup, theirs)
	except frappe.DoesNotExistError:
		return
	raise AssertionError("attach_to_job wrote a file onto another technician's visit")


def test_attach_to_job_refuses_a_file_the_office_cannot_open(cleanup):
	visit = _visit(cleanup)
	_on_duty(cleanup)

	try:
		_attach(cleanup, visit, filename="payload.apk", content=b"not a photo")
	except frappe.ValidationError:
		return
	raise AssertionError("attach_to_job accepted an .apk")


def test_attach_to_job_refuses_an_oversize_file(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup)
	_on_duty(cleanup)

	oversize = b"x" * (staff.MAX_ATTACHMENT_BYTES + 1)
	try:
		_attach(cleanup, visit, filename="huge.jpg", content=oversize)
	except frappe.ValidationError:
		return
	raise AssertionError("attach_to_job accepted a file over the size limit")


def test_attach_to_job_refuses_a_job_that_was_never_accepted(cleanup):
	"""Same gate as check-in: nothing in the field starts before acceptance."""
	visit = _visit(cleanup, response="Pending")
	_on_duty(cleanup)

	try:
		_attach(cleanup, visit)
	except frappe.ValidationError:
		return
	raise AssertionError("attach_to_job ran on a job the technician had not accepted")


def test_remove_job_attachment_drops_the_callers_own_file(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup)
	_on_duty(cleanup)
	res = _attach(cleanup, visit)

	assert staff.remove_job_attachment(visit, res["name"])["removed"] is True
	assert not frappe.db.exists("File", res["name"]), "the file survived removal"
	assert staff.job_attachments(visit) == [], "removed file still listed on the job"


def test_remove_job_attachment_leaves_the_offices_own_file_alone(cleanup):
	"""A file the desk put on the visit is not the technician's to delete."""
	from nhk.api import staff

	visit = _visit(cleanup)

	frappe.set_user("Administrator")
	theirs = frappe.get_doc({
		"doctype": "File",
		"attached_to_doctype": "Technician Visit Entry",
		"attached_to_name": visit,
		"file_name": "office-note.txt",
		"is_private": 1,
		"content": b"from the desk",
	}).insert(ignore_permissions=True)
	cleanup.add("File", theirs.name)

	_on_duty(cleanup)
	try:
		staff.remove_job_attachment(visit, theirs.name)
	except frappe.ValidationError:
		assert frappe.db.exists("File", theirs.name), "the office's file was deleted anyway"
		return
	raise AssertionError("a technician removed a file the office had attached")



# --------------------------------------------------------------------------
# comments: the order's Frappe timeline, with the visit's
# --------------------------------------------------------------------------

def _comments_on(visit):
	"""Every Comment on the visit and on its (real, shared) Sales Order."""
	so = frappe.db.get_value("Technician Visit Entry", visit, "sales_order_id")
	return {c for doctype, name in (("Technician Visit Entry", visit), ("Sales Order", so))
			for c in frappe.get_all("Comment", filters={"reference_doctype": doctype,
														"reference_name": name}, pluck="name")}


def _forget_comments(cleanup, visit, before):
	"""Delete the comments the test wrote; the order's earlier ones are real."""
	for name in _comments_on(visit) - set(before):
		cleanup.add("Comment", name)


def test_job_carries_the_visits_comments_as_text(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup)
	before = _comments_on(visit)
	doc = frappe.get_doc("Technician Visit Entry", visit)
	doc.add_comment("Comment", "<p>Call before <b>9am</b></p>")
	doc.add_comment("Info", "Something the system noted")
	_forget_comments(cleanup, visit, before)

	_on_duty(cleanup)
	try:
		comments = staff.job(visit)["comments"]
	finally:
		_as("Administrator")
	# The order's own comments come too (a real order, shared by other tests).
	mine = [c for c in comments if c["content"] == "Call before 9am"]
	assert len(mine) == 1, comments
	assert "Something the system noted" not in [c["content"] for c in comments], comments
	assert mine[0]["is_mine"] is False and mine[0]["by"], comments


def test_a_technician_comments_on_the_orders_timeline(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup)
	so = frappe.db.get_value("Technician Visit Entry", visit, "sales_order_id")
	before = _comments_on(visit)
	_on_duty(cleanup)
	try:
		comments = staff.add_job_comment(visit, "Gate code <1234>\nRing twice")
	finally:
		_as("Administrator")
		_forget_comments(cleanup, visit, before)

	on_visit = frappe.get_all("Comment", filters={"reference_doctype": "Technician Visit Entry",
												  "reference_name": visit, "comment_type": "Comment"})
	assert on_visit == [], on_visit
	row = frappe.get_all("Comment", filters={"reference_doctype": "Sales Order", "reference_name": so,
											 "comment_type": "Comment", "comment_email": PILOT_USER,
											 "content": "Gate code &lt;1234&gt;<br>Ring twice"}, pluck="name")
	assert len(row) == 1, row
	assert comments[-1]["content"] == "Gate code <1234>\nRing twice", comments
	assert comments[-1]["is_mine"] is True


def test_job_reads_the_orders_comments_and_a_shared_line_once(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup)
	before = _comments_on(visit)
	doc = frappe.get_doc("Technician Visit Entry", visit)
	order = frappe.get_doc("Sales Order", doc.sales_order_id)
	order.add_comment("Comment", "Patient prefers mornings")
	doc.add_comment("Comment", "Pickup arranged")
	order.add_comment("Comment", "Pickup arranged")
	_forget_comments(cleanup, visit, before)

	_on_duty(cleanup)
	try:
		texts = [c["content"] for c in staff.job(visit)["comments"]]
	finally:
		_as("Administrator")
	assert "Patient prefers mornings" in texts, texts
	assert texts.count("Pickup arranged") == 1, texts


def test_a_comment_needs_text_the_callers_visit_and_duty(cleanup):
	from nhk.api import staff
	from nhk.api.guards import OffDuty

	visit = _visit(cleanup)
	other = _visit(cleanup, technician=OTHER_TECH, user=OTHER_USER)
	before = _comments_on(visit)
	_on_duty(cleanup)
	try:
		for args, expected in (((visit, "   "), frappe.ValidationError), ((other, "hello"), frappe.DoesNotExistError)):
			try:
				staff.add_job_comment(*args)
			except expected:
				pass
			else:
				raise AssertionError("comment accepted: %s" % (args,))
	finally:
		_as("Administrator")

	_as(PILOT_USER)
	staff.end_duty()
	try:
		staff.add_job_comment(visit, "off duty")
	except OffDuty:
		pass
	else:
		raise AssertionError("commented off duty")
	finally:
		_as("Administrator")
		_forget_comments(cleanup, visit, before)


def test_the_list_carries_each_visits_address(cleanup):
	from nhk.api import addresses, staff

	visit = _visit(cleanup)
	_on_duty(cleanup)
	try:
		row = next(v for v in staff.my_visits() if v.name == visit)
	finally:
		_as("Administrator")
	assert row["address"] == addresses.for_order(row.sales_order_id, row.area, row.patient_id)["address"]


def test_job_returns_pickup_remark_and_reason_when_set_and_none_when_blank(cleanup):
	from nhk.api import staff

	visit = _visit(cleanup, type_="Pickup")
	order = frappe.db.get_value("Technician Visit Entry", visit, "sales_order_id")
	assert order
	orig = frappe.db.get_value(
		"Sales Order", order, ["pickup_remark", "pickup_reason"], as_dict=True
	)
	_on_duty(cleanup)
	try:
		frappe.db.set_value(
			"Sales Order",
			order,
			{
				"pickup_remark": "  Collect humidifier too\nCall daughter  ",
				"pickup_reason": "Other Reason",
			},
			update_modified=False,
		)
		o = staff.job(visit)["order"]
		assert o["pickup_remark"] == "Collect humidifier too\nCall daughter", o
		assert o["pickup_reason"] == "Other Reason", o

		frappe.db.set_value(
			"Sales Order",
			order,
			{"pickup_remark": "  ", "pickup_reason": None},
			update_modified=False,
		)
		blank = staff.job(visit)["order"]
		assert blank["pickup_remark"] is None, blank
		assert blank["pickup_reason"] is None, blank
	finally:
		_as("Administrator")
		frappe.db.set_value("Sales Order", order, orig, update_modified=False)


def test_job_returns_order_form_pcc_and_doctor_details(cleanup):
	from nhk.api import addresses, staff

	visit = _visit(cleanup)
	order = frappe.db.get_value("Technician Visit Entry", visit, "sales_order_id")
	assert order

	sp_row = frappe.db.sql(
		"""
		select sp.name, coalesce(
			nullif(trim(e.cell_number), ''),
			nullif(trim(u.mobile_no), ''),
			nullif(trim(u.phone), '')
		) as mobile
		from `tabSales Person` sp
		left join `tabEmployee` e on e.name = sp.employee
		left join `tabUser` u on u.name = e.user_id
		where sp.enabled = 1 and sp.is_group = 0
			and coalesce(
				nullif(trim(e.cell_number), ''),
				nullif(trim(u.mobile_no), ''),
				nullif(trim(u.phone), '')
			) is not null
		limit 1
		""",
		as_dict=True,
	)
	assert sp_row, "need an enabled Sales Person with a phone number on nhk-test.local"
	sp_name, sp_mobile = sp_row[0].name, sp_row[0].mobile

	meta = frappe.get_meta("Sales Order")
	of_fields = [
		f.fieldname
		for f in meta.fields
		if f.fieldname.startswith("custom_of_")
		and f.fieldtype not in ("Section Break", "Column Break", "Tab Break")
	]
	orig_fields = [
		"sales_person",
		"custom_pcc_remarks",
		"custom_referrer_name",
		"custom_referrer_hospital",
		"start_date",
		"end_date",
		"permanent_address",
		"permanent_address_link",
		"delivery_address",
		*of_fields,
	]
	orig = frappe.db.get_value("Sales Order", order, orig_fields, as_dict=True)
	customer = frappe.db.get_value("Sales Order", order, "customer")
	orig_coords = frappe.db.get_value(
		"Customer",
		customer,
		["custom_google_map_latitude", "custom_google_map_longitude"],
		as_dict=True
	)

	_on_duty(cleanup)
	try:
		blank_of = {f: None for f in of_fields}
		# 1. Sleep Study order with full Order Form + PCC + Doctor + Rental dates
		frappe.db.set_value(
			"Sales Order",
			order,
			{
				**blank_of,
				"sales_person": sp_name,
				"custom_pcc_remarks": "  Call daughter before arriving\nPatient uses oxygen  ",
				"custom_referrer_name": "  Dr. Meera Nair  ",
				"custom_referrer_hospital": "  Apollo Hospital  ",
				"start_date": "2026-12-24",
				"end_date": "2026-12-26",
				"custom_of_kind": "Diagnostic Study",
				"custom_of_test": "Sleep Study Test",
				"custom_of_age": "54",
				"custom_of_gender": "Male",
				"custom_of_height": "5 ft 9 in",
				"custom_of_weight": "82 kg",
				"custom_of_diagnosis": "Suspected OSA",
				"custom_of_whatsapp": "9876543210",
				"custom_of_alternate_mobile": "9123456789",
				"custom_of_delivery_time": "8:00 PM",
				"custom_of_delivery_remarks": "Ring bell twice",
				"custom_of_profession": "Engineer",
				"custom_of_languages": "English, Hindi",
				"custom_of_sleep_time": "22:30:00",
				"custom_of_wake_time": "06:15:00",
				"custom_of_study_date": "2026-12-25",
				"custom_of_symptoms": "Snoring, Daytime sleepiness",
				"custom_of_gps_location": "https://maps.app.goo.gl/testTicket48Pin",
				"permanent_address": "Flat 4B, Green Park",
				"permanent_address_link": None,
			},
			update_modified=False,
		)
		frappe.db.set_value(
			"Customer",
			customer,
			{"custom_google_map_latitude": 0, "custom_google_map_longitude": 0},
			update_modified=False,
		)
		o = staff.job(visit)["order"]
		assert o["sales_person"] == sp_name, o
		assert o["sales_person_mobile"] == sp_mobile, o
		assert o["pcc_remarks"] == "Call daughter before arriving\nPatient uses oxygen", o
		assert o["doctor_name"] == "Dr. Meera Nair", o
		assert o["hospital_name"] == "Apollo Hospital", o
		assert o["order_type"], o
		assert o["start_date"] == "2026-12-24", o
		assert o["end_date"] == "2026-12-26", o
		form = o["form"]
		assert isinstance(form, dict), form
		assert form["height"] == "5 ft 9 in" and form["weight"] == "82 kg", form
		assert form["age"] == "54" and form["gender"] == "Male", form
		assert form["sleep_time"] == "10:30 PM" and form["wake_time"] == "6:15 AM", form
		assert form["study_date"] == frappe.utils.formatdate("2026-12-25"), form
		assert form["symptoms"] == "Snoring, Daytime sleepiness", form
		assert form["languages"] == "English, Hindi" and form["profession"] == "Engineer", form
		assert form["diagnosis"] == "Suspected OSA", form
		assert form["whatsapp"] == "9876543210" and form["alternate_mobile"] == "9123456789", form
		assert form["delivery_time"] == "8:00 PM" and form["delivery_remarks"] == "Ring bell twice", form
		# custom_of_gps_location fallback in addresses.for_order
		assert o["map_url"] == "https://maps.app.goo.gl/testTicket48Pin", o
		addr = addresses.for_order(order)
		assert addr["map_url"] == "https://maps.app.goo.gl/testTicket48Pin"
		# No commission, grand_total, or internal PCC fields exposed
		assert not any(k.startswith("custom_referrer") for k in o), o
		for forbidden in ("grand_total", "requests", "reminders", "timeline"):
			assert forbidden not in o, (forbidden, o)

		# 2. Non-Sleep Study form excludes the 6 Sleep Study answers
		frappe.db.set_value(
			"Sales Order",
			order,
			{
				"custom_of_kind": "Rent",
				"custom_of_test": None,
				"custom_of_sleep_time": "14:42:00",
				"custom_of_wake_time": "14:42:00",
			},
			update_modified=False,
		)
		non_sleep = staff.job(visit)["order"]["form"]
		assert non_sleep["height"] == "5 ft 9 in", non_sleep
		assert not {
			"sleep_time",
			"wake_time",
			"study_date",
			"profession",
			"languages",
			"symptoms",
		} & set(non_sleep), non_sleep

		# 3. Blank / desk-created order returns empty form dict and None for blank fields
		frappe.db.set_value(
			"Sales Order",
			order,
			{
				**blank_of,
				"sales_person": None,
				"custom_pcc_remarks": "   ",
				"custom_referrer_name": "",
				"custom_referrer_hospital": None,
				"start_date": None,
				"end_date": None,
			},
			update_modified=False,
		)
		blank = staff.job(visit)["order"]
		assert blank["form"] == {}, blank
		assert blank["sales_person"] is None and blank["sales_person_mobile"] is None, blank
		assert blank["pcc_remarks"] is None, blank
		assert blank["doctor_name"] is None and blank["hospital_name"] is None, blank
		assert blank["start_date"] is None and blank["end_date"] is None, blank
	finally:
		_as("Administrator")
		frappe.db.set_value("Sales Order", order, orig, update_modified=False)
		if customer and orig_coords is not None:
			frappe.db.set_value("Customer", customer, orig_coords, update_modified=False)

if __name__ == "__main__":
	import harness
	raise SystemExit(harness.run(sys.modules[__name__]))
