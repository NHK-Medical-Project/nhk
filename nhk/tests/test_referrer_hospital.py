"""The doctor's Hospital is the linked one (V3 ticket 26, the owner's decisions of 17 Dec): the free-text
Hospital Name on the Referrer is hidden in the desk, a patch links the Hospital that free text names exactly, and
the next one fills Hospital Name on the orders whose doctor now has a Hospital.

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_referrer_hospital.py

The patch tests make their own Hospitals, doctors and orders and delete them afterwards; any of the site's own
doctors the patch could link, and the orders the fill reaches, are put back as they were. The fixture test syncs
only the Property Setter fixture, as a migrate would; run it only on a test site.
"""

import csv
import json
import os
import sys
import tempfile
import uuid

import frappe

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from test_draft_orders import _fixture_file, _shipped
from test_order_form import _mobile, _sales_users, _submit
from test_sales_person import _submitted

from nhk.patches.v3_0 import link_referrer_hospital as patch

HIDDEN = "Referrer-hospital_name-hidden"
ORDER_FIELDS = ("custom_referrer_hospital", "modified")


def _hospital(cleanup, name):
	"""A test Hospital named `name`; the clean-up deletes it."""
	doc = frappe.get_doc({"doctype": "Hospital", "name1": name}).insert(ignore_permissions=True)
	cleanup.add("Hospital", doc.name)
	return doc.name


def _doctor(cleanup, typed, hospital=None):
	"""A test doctor with `typed` as their free-text hospital; the clean-up deletes it."""
	doc = frappe.get_doc({"doctype": "Referrer", "doctor_name": "Dr Hospital Test %s" % uuid.uuid4().hex[:6],
		"hospital": hospital, "hospital_name": typed, "mobile_number": _mobile(), "status": "Active"}).insert(
		ignore_permissions=True)
	cleanup.add("Referrer", doc.name)
	return doc.name


def _set_aside_the_sites_own(cleanup):
	"""The site's own doctors the patch could link get their Hospital back afterwards."""
	for name in frappe.db.sql_list("""select name from `tabReferrer`
			where ifnull(hospital, '') = '' and ifnull(hospital_name, '') != ''"""):
		cleanup.restore("Referrer", name, "hospital")


def _run_patch(cleanup):
	"""The patch over the whole site, with its CSV written to a temporary file. Returns (result, CSV rows)."""
	_set_aside_the_sites_own(cleanup)
	with tempfile.TemporaryDirectory() as folder:
		path = os.path.join(folder, "unmatched.csv")
		result = patch.link_hospitals(path)
		with open(path, newline="") as f:
			return result, list(csv.DictReader(f))


def test_the_typed_hospital_is_compared_case_spaces_and_trailing_punctuation_aside(cleanup):
	normalise = patch.normalise
	assert normalise("  Apollo   CLinic,  Ecity.  ") == normalise("Apollo Clinic, Ecity") == "apollo clinic, ecity"
	assert normalise("NH.,;") == normalise("nh") == "nh"
	assert normalise("St John's") == "st john's"
	# Only trailing punctuation goes: a comma inside the name is part of it, and nothing is guessed.
	assert normalise("Govt Hospital ,Krishnagiri") != normalise("Govt Hospital, Krishnagiri")
	assert normalise("Apollo") != normalise("Apollo, Jayanagar")
	assert normalise(None) == normalise("  .. ") == ""


def test_the_patch_links_the_one_hospital_a_doctors_typed_hospital_names(cleanup):
	tag = uuid.uuid4().hex[:8]
	alpha = _hospital(cleanup, "Test Hosp %s Alpha" % tag)
	# Two Hospitals that read the same once normalised: a doctor typing that name gets neither.
	_hospital(cleanup, "Test Hosp %s Beta" % tag)
	_hospital(cleanup, "Test Hosp %s  Beta." % tag)
	other = _hospital(cleanup, "Test Hosp %s Gamma" % tag)
	matched = _doctor(cleanup, "  test HOSP %s   alpha. " % tag)
	ambiguous = _doctor(cleanup, "test hosp %s beta" % tag)
	unmatched = _doctor(cleanup, "Test Hosp %s Alph" % tag)
	# Only punctuation: nothing to match, so unmatched too.
	dots = _doctor(cleanup, " .. ")
	linked = _doctor(cleanup, "Test Hosp %s Alpha" % tag, hospital=other)
	untyped = _doctor(cleanup, None)
	modified = {n: frappe.db.get_value("Referrer", n, "modified") for n in (matched, ambiguous, unmatched)}

	result, rows = _run_patch(cleanup)

	got = {n: frappe.db.get_value("Referrer", n, ["hospital", "hospital_name"])
		for n in (matched, ambiguous, unmatched, linked, untyped)}
	assert got[matched] == (alpha, "  test HOSP %s   alpha. " % tag), got[matched]
	assert got[ambiguous] == (None, "test hosp %s beta" % tag), got[ambiguous]
	assert got[unmatched] == (None, "Test Hosp %s Alph" % tag), got[unmatched]
	# A doctor already linked keeps their Hospital, whatever they typed; one who typed nothing is not looked at.
	assert got[linked] == (other, "Test Hosp %s Alpha" % tag) and got[untyped][0] is None
	assert all(frappe.db.get_value("Referrer", n, "modified") == m for n, m in modified.items())
	assert matched in result["matched"] and ambiguous in result["ambiguous"]
	assert {unmatched, dots} <= set(result["unmatched"]) and frappe.db.get_value("Referrer", dots, "hospital") is None
	assert not {linked, untyped} & set(result["matched"] + result["ambiguous"] + result["unmatched"])
	# The CSV lists, for the owner, every doctor left without a Hospital and why.
	by_id = {r["doctor"]: r for r in rows}
	assert matched not in by_id
	assert by_id[unmatched] == {"doctor": unmatched, "doctor_name": frappe.db.get_value("Referrer", unmatched,
		"doctor_name"), "typed_hospital": "Test Hosp %s Alph" % tag, "reason": "no match", "candidates": ""}
	assert by_id[ambiguous]["reason"] == "more than one match", by_id[ambiguous]
	assert by_id[ambiguous]["candidates"] == "Test Hosp %s  Beta. | Test Hosp %s Beta" % (tag, tag), by_id[ambiguous]
	assert len(rows) == len(result["ambiguous"]) + len(result["unmatched"])

	# Run again, it changes nothing.
	again, _ = _run_patch(cleanup)
	assert matched not in again["matched"] and ambiguous in again["ambiguous"] and unmatched in again["unmatched"]
	assert frappe.db.get_value("Referrer", matched, "hospital") == alpha
	assert "nhk.patches.v3_0.link_referrer_hospital" in frappe.get_file_items(
		frappe.get_app_path("nhk", "patches.txt"))


def test_linking_a_doctors_hospital_leaves_their_sales_orders_as_they_are(cleanup):
	tag = uuid.uuid4().hex[:8]
	hospital = _hospital(cleanup, "Test Hosp %s Orders" % tag)
	doctor = _doctor(cleanup, "Test Hosp %s Orders" % tag)
	user = _sales_users(1)[0]
	draft, submitted = _submit(cleanup, user), _submit(cleanup, user)
	_submitted(cleanup, submitted)
	for name in (draft, submitted):
		frappe.db.set_value("Sales Order", name, {"custom_referrer": doctor, "custom_referrer_hospital": None},
			update_modified=False)
	before = {n: frappe.db.get_value("Sales Order", n, ORDER_FIELDS) for n in (draft, submitted)}

	result, _ = _run_patch(cleanup)

	assert doctor in result["matched"] and frappe.db.get_value("Referrer", doctor, "hospital") == hospital
	# Hospital Name on an order is what it was when the order was made (ticket 21); the patch writes no order.
	assert {n: frappe.db.get_value("Sales Order", n, ORDER_FIELDS) for n in (draft, submitted)} == before


def test_the_next_patch_fills_hospital_name_on_orders_whose_doctor_now_has_a_hospital(cleanup):
	from nhk.patches.v3_0.fill_order_hospital_name import EMPTY_BUT_REFERRER_HAS_ONE, ORDERS_AND_REFERRERS
	from nhk.patches.v3_0.fill_hospital_name_of_linked_doctors import fill

	tag = uuid.uuid4().hex[:8]
	hospital = _hospital(cleanup, "Test Hosp %s Fill" % tag)
	other = _hospital(cleanup, "Test Hosp %s Fill Other" % tag)
	# One doctor the link patch links now, one linked before it ran (as on a site where it already ran).
	doctor = _doctor(cleanup, "Test Hosp %s Fill" % tag)
	prelinked = _doctor(cleanup, "Typed Elsewhere %s" % tag, hospital=other)
	unlinked = _doctor(cleanup, "Test Hosp %s Nowhere" % tag)
	user = _sales_users(1)[0]
	draft, submitted, cancelled, kept, earlier, nowhere = (_submit(cleanup, user) for _ in range(6))
	for name in (submitted, cancelled, kept, earlier):
		_submitted(cleanup, name)
	frappe.db.set_value("Sales Order", cancelled, "docstatus", 2, update_modified=False)
	for name in (draft, submitted, cancelled):
		frappe.db.set_value("Sales Order", name, {"custom_referrer": doctor, "custom_referrer_hospital": None},
			update_modified=False)
	frappe.db.set_value("Sales Order", earlier, {"custom_referrer": prelinked, "custom_referrer_hospital": ""},
		update_modified=False)
	# An order that names a Hospital keeps it; one whose doctor has none stays empty.
	frappe.db.set_value("Sales Order", kept, {"custom_referrer": doctor, "custom_referrer_hospital": other},
		update_modified=False)
	frappe.db.set_value("Sales Order", nowhere, {"custom_referrer": unlinked, "custom_referrer_hospital": None},
		update_modified=False)
	mine = (draft, submitted, cancelled, kept, earlier, nowhere)
	before = {n: frappe.db.get_value("Sales Order", n, "*", as_dict=True) for n in mine}

	_run_patch(cleanup)
	# The site's own orders the fill reaches, counted once the link patch has linked the site's own doctors, are
	# emptied again afterwards.
	for site_order in frappe.db.sql_list("select so.name from %s where %s and so.name not in %%(mine)s"
			% (ORDERS_AND_REFERRERS, EMPTY_BUT_REFERRER_HAS_ONE), {"mine": mine}):
		cleanup.restore("Sales Order", site_order, "custom_referrer_hospital")
	filled = fill()

	assert frappe.db.get_value("Referrer", doctor, "hospital") == hospital
	after = {n: frappe.db.get_value("Sales Order", n, "*", as_dict=True) for n in mine}
	for name in (draft, submitted, cancelled):
		assert after[name].custom_referrer_hospital == hospital, (name, after[name].custom_referrer_hospital)
	assert after[earlier].custom_referrer_hospital == other, after[earlier].custom_referrer_hospital
	assert after[kept].custom_referrer_hospital == other and after[nowhere].custom_referrer_hospital is None
	# Only Hospital Name changes: not `modified`, not the docstatus, nothing else.
	for name in mine:
		changed = {k for k in before[name] if before[name][k] != after[name][k]}
		assert changed <= {"custom_referrer_hospital"}, (name, changed)
	assert {draft, submitted, cancelled, earlier} <= set(filled) and not {kept, nowhere} & set(filled), filled

	# Run again, it fills nothing.
	assert fill() == []
	patches = frappe.get_file_items(frappe.get_app_path("nhk", "patches.txt"))
	assert patches.index("nhk.patches.v3_0.fill_hospital_name_of_linked_doctors") == patches.index(
		"nhk.patches.v3_0.link_referrer_hospital") + 1


def test_the_free_text_hospital_is_hidden_on_the_referrer_form_and_kept(cleanup):
	from frappe.core.doctype.data_import.data_import import import_doc

	from nhk.hooks import fixtures

	shipped = _shipped("Property Setter")
	assert set(shipped) == {HIDDEN}, set(shipped)
	assert {k: shipped[HIDDEN][k] for k in ("doc_type", "doctype_or_field", "field_name", "property",
		"property_type", "value")} == {"doc_type": "Referrer", "doctype_or_field": "DocField",
		"field_name": "hospital_name", "property": "hidden", "property_type": "Check", "value": "1"}
	assert {"dt": "Property Setter", "filters": [["name", "in", [HIDDEN]]]} in fixtures

	# As a migrate syncs it.
	frappe.flags.in_migrate = frappe.flags.in_fixtures = True
	try:
		import_doc(_fixture_file("Property Setter"), sort=True)
	finally:
		frappe.flags.in_migrate = frappe.flags.in_fixtures = False
	frappe.clear_cache(doctype="Referrer")

	field = frappe.get_meta("Referrer").get_field("hospital_name")
	assert field.hidden == 1 and field.fieldtype == "Data"
	# The column stays, and with it the typed text (the patch test checks the text is kept).
	assert frappe.db.has_column("Referrer", "hospital_name")


def test_a_doctors_mobile_number_is_optional_but_still_unique(cleanup):
	"""As on live since the desk change of 3 Dec (V3 ticket 29): Mobile Number is not mandatory, still unique."""
	def doctor(mobile):
		doc = frappe.get_doc({"doctype": "Referrer", "doctor_name": "Dr Mobile Test %s" % uuid.uuid4().hex[:6],
			"mobile_number": mobile, "status": "Active"})
		doc.insert(ignore_permissions=True)
		cleanup.add("Referrer", doc.name)
		return doc.name

	# The code ships what live has; the site's meta follows it after a migrate.
	with open(frappe.get_app_path("nhk", "nhk", "doctype", "referrer", "referrer.json")) as f:
		shipped = next(d for d in json.load(f)["fields"] if d["fieldname"] == "mobile_number")
	assert (shipped.get("reqd", 0), shipped.get("unique", 0)) == (0, 1), shipped
	field = frappe.get_meta("Referrer").get_field("mobile_number")
	assert (field.reqd, field.unique) == (0, 1), (field.reqd, field.unique)
	# Two doctors without a mobile number are both saved: an empty mobile is not a duplicate.
	for name in (doctor(None), doctor("")):
		assert not frappe.db.get_value("Referrer", name, "mobile_number")
	mobile = _mobile()
	doctor(mobile)
	try:
		doctor(mobile)
	except frappe.UniqueValidationError:
		pass
	else:
		raise AssertionError("a second doctor with mobile %s was saved" % mobile)
	assert frappe.db.count("Referrer", {"mobile_number": mobile}) == 1


if __name__ == "__main__":
	import harness

	raise SystemExit(harness.run(sys.modules[__name__]))
