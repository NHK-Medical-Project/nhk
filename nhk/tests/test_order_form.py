"""The sales person's public order form (`nhk.api.order_form`): a submission
through a sales person's token link is a draft Sales Order under their name
holding every answer, and only that sales person can follow it when logged in.

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_order_form.py

Needs the patches `add_sales_person_order_form_token` and
`add_order_form_fields`. The sales people are real (Sales Person →
Employee → User on the snapshot); every order and customer a test makes is
deleted afterwards, and every token it changes is put back.
"""

import email
import email.policy
import os
import sys
import uuid

import frappe

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from nhk.api import order_form as _order_form
from nhk.api.order_form import POSSIBLE_DUPLICATE, TOKEN_FIELD
from nhk.api.sales_person import current_sales_person

#: The harness commits, so a real copy would reach the office's inboxes:
#: submissions record the copy they would queue, and mail is captured.
QUEUED = []
SENT = []
_order_form._queue_copy = QUEUED.append
_order_form._smtp_send = lambda account, recipients, message: SENT.append(
	frappe._dict(account=account, recipients=recipients, message=message))


def _sales_users(n=2):
	"""Logins that resolve to exactly one enabled Sales Person."""
	rows = frappe.db.sql(
		"""
		select e.user_id from `tabSales Person` sp join `tabEmployee` e on e.name = sp.employee
		where sp.enabled = 1 and sp.is_group = 0 and coalesce(e.user_id, '') != ''
		group by e.user_id having count(*) = 1 order by e.user_id limit %s
		""",
		n,
		pluck=True,
	)
	assert len(rows) == n, "the snapshot needs %s sales people with a login" % n
	return rows


def _priced_item():
	return frappe.db.sql(
		"""
		select ip.item_code, ip.price_list_rate from `tabItem Price` ip join `tabItem` i on i.name = ip.item_code
		where ip.price_list = 'Standard Selling' and ip.selling = 1 and ip.price_list_rate > 0
			and i.disabled = 0 and i.is_sales_item = 1 and i.has_variants = 0
		limit 1
		""",
		as_dict=True,
	)[0]


def _mobile():
	return "9" + str(uuid.uuid4().int)[:9]


def _as(user, fn, *args, **kwargs):
	frappe.set_user(user)
	try:
		return fn(*args, **kwargs)
	finally:
		frappe.set_user("Administrator")


def _token(user):
	"""The sales person behind `user`, and their stored token."""
	sp = current_sales_person(user)
	token = frappe.db.get_value("Sales Person", sp, TOKEN_FIELD)
	assert token, "%s has no order form token: run the patch" % sp
	return sp, token


def _answers(**overrides):
	"""A complete Rent request, as the page sends it."""
	answers = {
		"kind": "Rent", "patient_name": "Order Form Test", "age": "64", "mobile": _mobile(),
		"email": "patient@example.com", "delivery_address": "1 Test Street", "doctor": "Dr Test, Test Hospital",
		"diagnosis": "Sleep apnoea", "rent": [{"product": "Oxygen Concentrator", "duration": "7 days"}],
	}
	answers.update(overrides)
	return answers


def _sleep_study(**overrides):
	return _answers(**{"kind": "Diagnostic Study", "test": "Sleep Study Test", "rent": [], "diagnosis": "",
		"gender": "Male", "height": "170 cm", "weight": "80 kg", "profession": "Teacher",
		"symptoms": ["Snoring", "Day Naps"], "languages": ["Kannada"], "language_other": "Tulu",
		"sleep_time": "23:00", "wake_time": "06:30", **overrides})


def _submit(cleanup, user, **overrides):
	"""Fill `user`'s public form as a guest would."""
	from nhk.api import order_form

	answers = _answers(**overrides)
	result = _as("Guest", order_form.submit, _token(user)[1], answers)
	customer = frappe.db.get_value("Sales Order", result["name"], "customer")
	if frappe.db.get_value("Customer", customer, "customer_name") == answers["patient_name"]:
		cleanup.add("Customer", customer)
	cleanup.add("Sales Order", result["name"])
	return result["name"]


def _office_outsider():
	"""An enabled login with none of the roles that may copy links."""
	from nhk.api import order_form

	return frappe.db.sql(
		"""
		select u.name from `tabUser` u where u.enabled = 1 and u.user_type = 'System User'
			and u.name not in ('Administrator', 'Guest')
			and u.name not in (select parent from `tabHas Role` where parenttype = 'User' and role in %s)
		limit 1
		""",
		[order_form.LINK_ROLES],
		pluck=True,
	)[0]


# --------------------------------------------------------------------------
# the token and the link
# --------------------------------------------------------------------------

def test_every_enabled_sales_person_has_a_distinct_token(cleanup):
	rows = frappe.get_all("Sales Person", filters={"is_group": 0}, fields=["name", TOKEN_FIELD])
	tokens = [r[TOKEN_FIELD] for r in rows]
	assert all(tokens), [r.name for r in rows if not r[TOKEN_FIELD]]
	assert len(set(tokens)) == len(tokens), "two sales people share a token"


def test_a_new_sales_person_gets_a_token(cleanup):
	parent = frappe.db.get_value("Sales Person", {"is_group": 1}, "name")
	sp = frappe.get_doc({"doctype": "Sales Person", "sales_person_name": "Order Form Test " + uuid.uuid4().hex[:6],
						 "parent_sales_person": parent, "is_group": 0}).insert(ignore_permissions=True)
	cleanup.add("Sales Person", sp.name)
	assert sp.get(TOKEN_FIELD), "no token on insert"


def test_the_office_copies_the_link_and_can_replace_it(cleanup):
	from nhk.api import order_form

	sp, token = _token(_sales_users(1)[0])
	cleanup.restore("Sales Person", sp, TOKEN_FIELD)

	assert order_form.form_link(sp).endswith("/order-form?token=" + token)  # as Administrator
	new = order_form.new_form_link(sp)
	fresh = frappe.db.get_value("Sales Person", sp, TOKEN_FIELD)
	assert fresh != token and new.endswith("token=" + fresh), new
	try:
		order_form.form_sales_person(token)
	except order_form.BadFormLink:
		pass
	else:
		raise AssertionError("the replaced link still works")
	assert order_form.form_sales_person(fresh) == sp

	for user in ("Guest", _office_outsider()):
		for fn in (order_form.form_link, order_form.new_form_link):
			try:
				_as(user, fn, sp)
			except frappe.PermissionError:
				continue
			raise AssertionError("%s reached %s" % (user, fn.__name__))


def test_the_sleep_study_link_opens_the_same_form_on_the_sleep_study(cleanup):
	from nhk.api import order_form

	sp, token = _token(_sales_users(1)[0])
	link = order_form.form_link(sp, form=order_form.SLEEP_STUDY_FORM)
	assert link.endswith("/order-form?token=%s&form=sleep-study" % token), link
	try:
		order_form.form_link(sp, form="nursing")
	except frappe.ValidationError:
		pass
	else:
		raise AssertionError("an unknown form name made a link")


# --------------------------------------------------------------------------
# the public form
# --------------------------------------------------------------------------

def test_a_rent_request_is_a_draft_sales_order_holding_every_answer(cleanup):
	from nhk.api import order_form

	user = _sales_users(1)[0]
	mobile = _mobile()
	name = _submit(cleanup, user, mobile=mobile, alternate_mobile="9000000001", permanent_address="2 Home Road",
		rent=[{"product": "Auto CPAP with new mask tubing", "duration": "1 day trial"},
			  {"product": "Oxygen Concentrator", "duration": "15 days"},
			  {"product": "Oxygen Concentrator", "duration": "30 days"}],
		delivery_time="After 5 pm", delivery_remarks="Call first")

	so = frappe.get_doc("Sales Order", name)
	assert (so.docstatus, so.order_type, so.custom_from_order_form) == (0, "Rental", 1), (so.docstatus, so.order_type)
	assert so.sales_person == current_sales_person(user), so.sales_person
	assert not so.custom_referrer, "the referrer is confidential to the form"
	assert so.custom_of_doctor == "Dr Test, Test Hospital", so.custom_of_doctor
	assert (so.customer_mobile_no, so.delivery_address, so.permanent_address) == (mobile, "1 Test Street", "2 Home Road")
	assert (so.custom_of_age, so.custom_of_email, so.custom_of_delivery_time, so.custom_of_delivery_remarks) == (
		"64", "patient@example.com", "After 5 pm", "Call first")
	# A Rental order refuses the same Item twice (ERPNext fork, `prevent_duplicate_items`),
	# so every rental line shares one placeholder row; Requested keeps them one per line.
	lines = ["Rent: Auto CPAP with new mask tubing, 1 day trial", "Rent: Oxygen Concentrator, 15 days",
		"Rent: Oxygen Concentrator, 30 days"]
	assert [(i.item_code, i.description, i.qty, i.rate) for i in so.items] == [
		(order_form.PLACEHOLDER_ITEM, "<br>".join(lines), 1, 0),
	], [(i.item_code, i.description, i.qty, i.rate) for i in so.items]
	assert so.custom_of_products.splitlines() == lines, so.custom_of_products

	# Requested outlives the item table: the office swaps the placeholder for the real devices.
	so.items[0].item_code = _priced_item().item_code
	so.flags.ignore_mandatory = True
	so.save(ignore_permissions=True)
	assert frappe.db.get_value("Sales Order", name, "custom_of_products").splitlines() == lines


def test_a_sleep_study_request_stores_the_sleep_study_answers(cleanup):
	user = _sales_users(1)[0]
	from nhk.api import order_form

	answers = _sleep_study(study_date=frappe.utils.add_days(frappe.utils.today(), 2))
	name = _as("Guest", order_form.submit, _token(user)[1], answers)["name"]
	cleanup.add("Sales Order", name)
	so = frappe.get_doc("Sales Order", name)
	cleanup.add("Customer", so.customer)

	assert (so.custom_of_kind, so.custom_of_test, so.order_type) == ("Diagnostic Study", "Sleep Study Test", "Rental")
	assert (so.custom_of_gender, so.custom_of_profession, so.custom_of_height, so.custom_of_weight) == (
		"Male", "Teacher", "170 cm", "80 kg")
	assert so.custom_of_languages == "Kannada, Tulu" and so.custom_of_symptoms == "Snoring, Day Naps", so.custom_of_symptoms
	assert (str(so.custom_of_sleep_time), str(so.custom_of_wake_time)) == ("23:00:00", "6:30:00"), (so.custom_of_sleep_time, so.custom_of_wake_time)
	assert str(so.delivery_date) == answers["study_date"] == str(so.custom_of_study_date)
	assert [i.description for i in so.items] == ["Diagnostic study: Sleep Study Test"]

	# "Other" on gender takes the typed text, as the sleep study form did.
	other = _as("Guest", order_form.submit, _token(user)[1], _sleep_study(gender="Other", gender_other="Transgender"))
	cleanup.add("Sales Order", other["name"])
	assert frappe.db.get_value("Sales Order", other["name"], "custom_of_gender") == "Transgender"


def _tax_rows(rows):
	return [(r.charge_type, r.account_head, r.rate) for r in rows]


def _item_taxed_at(template):
	"""An Item whose new row in the desk gets `template`; NHK's GST Items allow Non-GST as well."""
	return frappe.db.sql(
		"""
		select i.name from `tabItem` i join `tabItem Tax` t on t.parent = i.name and t.parenttype = 'Item'
		where i.disabled = 0 and i.is_sales_item = 1 and i.has_variants = 0 and i.has_serial_no = 0
			and i.name != %s and t.idx = 1 and t.item_tax_template = %s
		order by i.name limit 1
		""",
		(_order_form.PLACEHOLDER_ITEM, template),
		pluck=True,
	)[0]


def _save_in_the_desk(so):
	from frappe.desk.form.save import savedocs

	# The office links the Referrer before anything else; it is mandatory.
	so.custom_referrer = so.custom_referrer or frappe.db.get_value(_order_form.REFERRER, {}, "name")
	savedocs(frappe.as_json(so.as_dict()), "Save")
	return frappe.get_doc("Sales Order", so.name)


def _add_in_the_desk(so, item_code, rate):
	"""Add a row for `item_code` as the desk's form does: its details, the Item Tax Template too, come from
	`get_item_details`."""
	from erpnext.stock.get_item_details import get_item_details

	details = get_item_details({"item_code": item_code, "company": so.company, "customer": so.customer,
		"doctype": "Sales Order", "currency": so.currency, "conversion_rate": 1, "price_list": so.selling_price_list,
		"price_list_currency": so.currency, "plc_conversion_rate": 1, "transaction_date": str(so.transaction_date),
		"tax_category": so.tax_category, "qty": 1})
	so.append("items", {"item_code": item_code, "qty": 1, "rate": rate, "delivery_date": so.delivery_date,
		**{f: details.get(f) for f in ("item_name", "description", "uom", "stock_uom", "conversion_factor",
			"item_tax_template", "item_tax_rate")}})


def test_a_form_order_has_the_taxes_of_an_order_made_in_the_desk(cleanup):
	"""SAL-ORD-2026-16117 (ESS T-0008158): with no tax rows on the draft, the office's GST items were billed
	without GST."""
	from erpnext.controllers.accounts_controller import get_default_taxes_and_charges

	name = _submit(cleanup, _sales_users(1)[0], kind="Purchase", rent=[], purchase=["Auto CPAP"])
	so = frappe.get_doc("Sales Order", name)
	# What the desk's form asks the server for on a new order.
	desk = get_default_taxes_and_charges("Sales Taxes and Charges Template", company=so.company)
	assert desk["taxes_and_charges"], "the snapshot needs a default Sales Taxes and Charges Template"
	assert so.taxes_and_charges == desk["taxes_and_charges"], so.taxes_and_charges
	assert _tax_rows(so.taxes) == _tax_rows(frappe._dict(r) for r in desk["taxes"]), _tax_rows(so.taxes)
	assert so.grand_total == 0, "a request has no amount yet"

	# The office removes the request and adds a GST Item: its GST is added, once, however often it is saved.
	so.items = []
	_add_in_the_desk(so, _item_taxed_at("GST 5% - INR"), 18571.43)
	for _save in range(2):
		so = _save_in_the_desk(so)
		assert (so.net_total, so.total_taxes_and_charges, so.rounded_total) == (18571.43, 928.58, 19500), (
			so.items[0].item_tax_template, so.net_total, so.total_taxes_and_charges, so.rounded_total)
		assert len(so.taxes) == len(desk["taxes"]), _tax_rows(so.taxes)

	# A Non-GST Item adds none, though the template's own rates are not zero.
	_add_in_the_desk(so, _item_taxed_at("Non-GST - INR"), 1000)
	so = _save_in_the_desk(so)
	assert (so.net_total, so.total_taxes_and_charges) == (19571.43, 928.58), (so.net_total, so.total_taxes_and_charges)


def test_purchase_titration_and_nursing_each_book_their_request(cleanup):
	user = _sales_users(1)[0]
	cases = {
		"Purchase": ({"purchase": ["Auto CPAP", "Bipap"], "purchase_other": ["Humidifier"]},
					 "Sales", ["Purchase: Auto CPAP", "Purchase: Bipap", "Purchase: Humidifier"]),
		"Titration / CPAP Trial": ({"titration_days": "2 Days"}, "Rental", ["Titration / CPAP trial: 2 Days"]),
		"Nursing / Caretaker": ({}, "Rental", ["Nursing / Caretaker"]),
	}
	for kind, (extra, order_type, lines) in cases.items():
		name = _submit(cleanup, user, kind=kind, rent=[], **extra)
		so = frappe.get_doc("Sales Order", name)
		assert so.order_type == order_type and [i.description for i in so.items] == lines, (kind, so.order_type,
			[i.description for i in so.items])
		assert so.custom_of_products.splitlines() == lines, (kind, so.custom_of_products)




def _a_day_ago(name):
	"""Make the order look as if it came in just over 24 hours ago."""
	frappe.db.set_value("Sales Order", name, "creation",
		frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-25), update_modified=False)


def _customer_and_flag(name):
	return frappe.db.get_value("Sales Order", name, ["customer", POSSIBLE_DUPLICATE])


def test_the_mobile_number_is_required_on_both_forms(cleanup):
	from nhk.api import order_form

	token = _token(_sales_users(1)[0])[1]
	for answers in (_answers(mobile=""), _answers(mobile="  "), _sleep_study(mobile="")):
		try:
			_as("Guest", order_form.submit, token, answers)
		except frappe.ValidationError as exc:
			assert "Mobile number is required" in str(exc), exc
			continue
		raise AssertionError("accepted a form without a mobile number: %s" % answers["kind"])


# --------------------------------------------------------------------------
# phone numbers: digits only, any length (V3 ticket 44)
# --------------------------------------------------------------------------

def test_a_phone_number_is_digits_with_an_optional_plus_of_any_length(cleanup):
	from nhk.api.order_form import _mobile as clean

	taken = {
		"+447911123456": "+447911123456", "+44 7911-123 456": "+447911123456", "12345678": "12345678",
		"12345": "12345", "+1 202 555 0143": "+12025550143", "+123456789012345": "+123456789012345",
		"0091 98450 12345": "00919845012345", " 080-2345 6789 ": "08023456789",
	}
	for typed, saved in taken.items():
		assert clean(typed, "Mobile number") == saved, (typed, clean(typed, "Mobile number"))
	for typed in ("98abc", "NA", "+", "9845+012345", "++447911123456", "98450/12345", "+ - "):
		try:
			clean(typed, "WhatsApp number")
		except frappe.ValidationError as exc:
			assert "WhatsApp number" in str(exc), exc
			continue
		raise AssertionError("took %r" % typed)


def test_an_indian_number_is_saved_as_ten_digits_as_before(cleanup):
	from nhk.api.order_form import _mobile as clean

	for typed in ("9845012345", "98450 12345", "98450-12345", "+91 98450 12345", "+919845012345",
			"91 98450 12345", "919845012345"):
		assert clean(typed, "Mobile number") == "9845012345", (typed, clean(typed, "Mobile number"))
	assert clean("", "WhatsApp number") == "" and clean("  ", "WhatsApp number") == ""


def test_pasted_phone_numbers_with_invisible_marks_and_formatting_are_cleaned(cleanup):
	"""Drop WhatsApp/Contacts marks, Unicode dashes, parens and dots (V3 ticket 46)."""
	from nhk.api.order_form import _mobile as clean

	taken = {
		"\u202a+91 98765 43210\u202c": "9876543210",
		"\u202a91 98765 43210\u202c": "9876543210",
		"98765 43210\u202c": "9876543210",
		"\u200e+91 98765 43210": "9876543210",
		"\u200f+91 98765 43210": "9876543210",
		"\u200b+91 98765 43210": "9876543210",
		"\ufeff+91 98765 43210": "9876543210",
		"\u2066+91 98765 43210\u2069": "9876543210",
		"+91\u00a098765\u00a043210\u202c": "9876543210",
		"\t98765 43210": "9876543210",
		"+91\u201198765\u201143210": "9876543210",
		"+91\u20139876543210": "9876543210",
		"+91\u20149876543210": "9876543210",
		"+91\u22129876543210": "9876543210",
		"(+91) 98765 43210": "9876543210",
		"+1 (415) 555-0199": "+14155550199",
		"+91.98765.43210": "9876543210",
		"(080) 1234": "0801234",
		"\uff0b91 98765 43210": "9876543210",
		"\u202a+44 (7911) 123\u2011456\u202c": "+447911123456",
	}
	for typed, saved in taken.items():
		got = clean(typed, "Mobile number")
		assert got == saved, (typed, got)
	assert clean("\u202a \u202c", "WhatsApp number") == ""
	try:
		clean("\u202a \u202c", "Mobile number", required=True)
	except frappe.ValidationError as exc:
		assert "Mobile number is required" in str(exc), exc
	else:
		raise AssertionError("accepted invisible-only required mobile")
	bad = (
		"98abc", "NA", "+", "9845+012345", "++447911123456",
		"98450/12345", "\u202a98abc\u202c",
	)
	for typed in bad:
		try:
			clean(typed, "Mobile number")
		except frappe.ValidationError as exc:
			assert "Mobile number" in str(exc), exc
			continue
		raise AssertionError(f"took {typed!r}")


def test_the_form_takes_international_and_short_numbers(cleanup):
	user = _sales_users(1)[0]
	# Unique to this run: the repeat check counts the last REPEAT_HOURS.
	mobile = "+44" + str(uuid.uuid4().int)[:12]
	typed = mobile[:3] + " " + mobile[3:7] + "-" + mobile[7:]
	name = _submit(cleanup, user, mobile=typed, whatsapp="12345678", alternate_mobile="+1 202-555-0143")
	so = frappe.get_doc("Sales Order", name)
	assert (so.custom_of_mobile, so.custom_of_whatsapp, so.custom_of_alternate_mobile) == (
		mobile, "12345678", "+12025550143"), (so.custom_of_mobile, so.custom_of_whatsapp, so.custom_of_alternate_mobile)
	# 16 characters: more than the Customer's old 13-character Mobile Number held.
	assert frappe.db.get_value("Customer", so.customer, "mobile_number") == mobile
	assert so.customer_mobile_no == mobile, so.customer_mobile_no
	# The same patient on the same number again is found, not made twice.
	_a_day_ago(name)
	again = _submit(cleanup, user, mobile=mobile, patient_name=so.customer_name)
	assert _customer_and_flag(again) == (so.customer, 0), _customer_and_flag(again)


def test_a_short_number_with_91_in_front_finds_its_patient_again(cleanup):
	"""`+91` plus anything but ten digits is kept as typed, and the patient match still finds it."""
	user = _sales_users(1)[0]
	mobile = "+91" + str(uuid.uuid4().int)[:7]
	first = _submit(cleanup, user, mobile=mobile, patient_name="Short Number")
	_a_day_ago(first)
	again = _submit(cleanup, user, mobile=mobile[:3] + " " + mobile[3:], patient_name="Short Number")
	assert _customer_and_flag(again) == _customer_and_flag(first), (_customer_and_flag(first), _customer_and_flag(again))


def test_a_desk_typed_mobile_with_spaces_dashes_or_91_finds_its_patient(cleanup):
	user = _sales_users(1)[0]
	first = _submit(cleanup, user, patient_name="Desk Typed")
	customer = _customer_and_flag(first)[0]
	mobile = frappe.db.get_value("Customer", customer, "mobile_number")
	_a_day_ago(first)
	for typed in ("+91 " + mobile[:5] + " " + mobile[5:], mobile[:5] + "-" + mobile[5:]):
		frappe.db.set_value("Customer", customer, "mobile_number", typed)
		again = _submit(cleanup, user, mobile=mobile, patient_name="Desk Typed")
		assert _customer_and_flag(again) == (customer, 0), (typed, _customer_and_flag(again))
		_a_day_ago(again)


def test_the_form_refuses_a_phone_number_with_letters(cleanup):
	from nhk.api import order_form

	token = _token(_sales_users(1)[0])[1]
	for field in ("mobile", "whatsapp", "alternate_mobile"):
		try:
			_as("Guest", order_form.submit, token, _answers(**{field: "98abc"}))
		except frappe.ValidationError as exc:
			assert "digits" in str(exc), exc
			continue
		raise AssertionError("accepted 98abc as %s" % field)


def test_the_page_puts_no_length_on_a_phone_number(cleanup):
	with open(os.path.join(os.path.dirname(_order_form.__file__), "..", "www", "order-form.html"),
			encoding="utf-8") as f:
		page = f.read()
	for field in ("mobile", "whatsapp", "alternate_mobile"):
		tag = page.split('id="%s"' % field, 1)[1].split(">", 1)[0]
		assert "maxlength" not in tag and "pattern" not in tag, (field, tag)


def test_the_page_strips_invisible_format_marks_on_phone_inputs(cleanup):
	with open(os.path.join(os.path.dirname(_order_form.__file__), "..", "www", "order-form.html"),
			encoding="utf-8") as f:
		page = f.read()
	block = page.split("const INVISIBLE_PHONE_MARKS", 1)[1].split("const value", 1)[0]
	for token in (r"\u200B-\u200F", r"\u202A-\u202E", r"\u2066-\u2069", r"\uFEFF"):
		assert token in block, token
	for field in ('"mobile"', '"whatsapp"', '"alternate_mobile"', '"input"', '"paste"'):
		assert field in block, field


def test_the_form_accepts_whatsapp_pasted_phone_numbers(cleanup):
	user = _sales_users(1)[0]
	raw_ten = _mobile()
	pasted_mobile = f"\u202a+91 {raw_ten[:5]} {raw_ten[5:]}\u202c"
	pasted_wa = f"{raw_ten[:5]}\u00a0{raw_ten[5:]}\u202c"
	pasted_alt = f"+91\u2011{raw_ten[:5]}\u2011{raw_ten[5:]}"
	name = _submit(cleanup, user, mobile=pasted_mobile, whatsapp=pasted_wa,
		alternate_mobile=pasted_alt)
	so = frappe.get_doc("Sales Order", name)
	assert (so.custom_of_mobile, so.custom_of_whatsapp, so.custom_of_alternate_mobile) == (
		raw_ten, raw_ten, raw_ten)


def test_the_desk_customer_mobile_number_is_a_normal_data_field(cleanup):
	"""The ERPNext fork caps Customer Mobile Number at 13 characters; the nhk Property Setter lifts it (ticket 44)."""
	field = frappe.get_meta("Customer").get_field("mobile_number")
	assert (field.fieldtype, field.length) == ("Data", 140), (field.fieldtype, field.length)
	column = frappe.db.sql("""select character_maximum_length from information_schema.columns
		where table_schema = database() and table_name = 'tabCustomer' and column_name = 'mobile_number'""")
	assert column[0][0] >= 140, column


def test_the_same_mobile_and_name_reuses_the_patient(cleanup):
	user = _sales_users(1)[0]
	mobile = _mobile()
	first = _submit(cleanup, user, mobile=mobile, patient_name="Lakshmi Devi")
	_a_day_ago(first)
	# Case and spaces do not make a different patient; neither does the +91.
	second = _submit(cleanup, user, mobile="+91 " + mobile, patient_name="  lakshmi   DEVI ")
	(customer, flag), (again, again_flag) = _customer_and_flag(first), _customer_and_flag(second)
	assert again == customer, (customer, again)
	assert (flag, again_flag) == (0, 0), (flag, again_flag)
	assert frappe.db.get_value("Customer", customer, "customer_name") == "Lakshmi Devi", "Customer renamed"


def test_the_same_mobile_with_another_name_is_a_new_patient_and_a_possible_duplicate(cleanup):
	user = _sales_users(1)[0]
	mobile = _mobile()
	first = _submit(cleanup, user, mobile=mobile, patient_name="Ravi Kumar")
	_a_day_ago(first)
	existing = frappe.get_doc("Customer", _customer_and_flag(first)[0])

	second = _submit(cleanup, user, mobile=mobile, patient_name="Sita Kumar")  # the wife, on his phone

	customer, flag = _customer_and_flag(second)
	assert customer != existing.name, "two patients were merged on one mobile"
	new = frappe.db.get_value("Customer", customer, ["customer_name", "mobile_number"])
	assert new == ("Sita Kumar", mobile), new
	assert flag == 1, "the draft is not marked as a possible duplicate"
	assert _customer_and_flag(first)[1] == 0, "the first patient's order was marked"
	# The existing Customer is left as it was.
	assert frappe.get_doc("Customer", existing.name).as_dict() == existing.as_dict()

	# Next time she is found by mobile and name: her Customer again, and not marked,
	# since only a new Customer on a shared mobile is a possible duplicate.
	_a_day_ago(second)
	third = _submit(cleanup, user, mobile=mobile, patient_name="Sita Kumar")
	assert _customer_and_flag(third) == (customer, 0), _customer_and_flag(third)


def test_operations_see_the_mark_on_the_order_and_a_copy_of_it_does_not_keep_it(cleanup):
	user = _sales_users(1)[0]
	mobile = _mobile()
	_a_day_ago(_submit(cleanup, user, mobile=mobile, patient_name="Mark One"))
	marked = frappe.get_doc("Sales Order", _submit(cleanup, user, mobile=mobile, patient_name="Mark Two"))

	field = marked.meta.get_field(POSSIBLE_DUPLICATE)
	assert (field.label, marked.get(POSSIBLE_DUPLICATE)) == ("Possible Duplicate", 1), (field.label, marked)
	assert not field.hidden
	# The desk's Duplicate copies all but the `no_copy` fields (`ignore_no_copy=False` is that rule on the
	# server); the copy is not a form submission, so it is not marked.
	copy = frappe.copy_doc(marked, ignore_no_copy=False)
	assert not copy.get(POSSIBLE_DUPLICATE), "a copied order still claims to be a possible duplicate"


def _write_order(name, **values):
	"""Set fields on a Sales Order directly, as the office's later steps would leave them."""
	frappe.db.set_value("Sales Order", name, values, update_modified=False)


def test_a_renewal_clears_the_mark_and_an_amendment_keeps_it(cleanup):
	"""Owner, 2026-12-11: a renewal is the same patient's next period, already checked;
	an Amend is the same order again."""
	from erpnext.selling.doctype.sales_order.sales_order import create_renewal_order

	user = _sales_users(1)[0]
	mobile = _mobile()
	_a_day_ago(_submit(cleanup, user, mobile=mobile, patient_name="Renew One"))
	marked = _submit(cleanup, user, mobile=mobile, patient_name="Renew Two")
	assert _customer_and_flag(marked)[1] == 1
	# Renew needs what the office sets before submitting: the Referrer.
	referrer = frappe.get_meta("Sales Order").get_field("custom_referrer").options
	_write_order(marked, custom_referrer=frappe.db.get_value(referrer, {}, "name"))

	renewal = cleanup.add("Sales Order", create_renewal_order(marked))
	assert frappe.db.get_value("Sales Order", renewal, "previous_order_id") == marked
	assert _customer_and_flag(renewal)[1] == 0, "the renewal still claims to be a possible duplicate"

	# The desk's Amend copies every field, `no_copy` ones too, and records the order it amends;
	# it has no server method, so the copy is made here as the desk makes it.
	amendment = frappe.copy_doc(frappe.get_doc("Sales Order", marked))
	amendment.amended_from = marked
	amendment.flags.ignore_mandatory = True
	amendment.insert(ignore_permissions=True)
	cleanup.add("Sales Order", amendment.name)
	assert _customer_and_flag(amendment.name)[1] == 1, "the amendment lost the mark"


def test_a_cancelled_earlier_order_does_not_block_a_new_form(cleanup):
	"""Owner, 2026-12-11: only orders still standing count towards the 24 hours."""
	from nhk.api import order_form

	user = _sales_users(1)[0]
	mobile = _mobile()

	cancelled = _submit(cleanup, user, mobile=mobile, patient_name="Cancelled Before")
	cleanup.restore("Sales Order", cancelled, "docstatus")  # a submitted order cannot be deleted
	# Each rule on its own: here a cancelled order whose status was never moved on.
	_write_order(cancelled, docstatus=2)
	second = _submit(cleanup, user, mobile=mobile, patient_name="Cancelled Before")

	# A draft the office set to Cancelled without submitting it.
	_write_order(second, status="Cancelled")
	standing = _submit(cleanup, user, mobile=mobile, patient_name="Cancelled Before")

	# Any other earlier order still counts, submitted or not.
	cleanup.restore("Sales Order", standing, "docstatus")
	_write_order(standing, docstatus=1, status="Approved")
	try:
		_as("Guest", order_form.submit, _token(user)[1], _answers(mobile=mobile))
	except order_form.AlreadySubmitted:
		pass
	else:
		raise AssertionError("an order still standing did not count towards the 24 hours")


def test_a_second_submission_within_24_hours_through_the_same_link_is_refused(cleanup):
	from nhk.api import order_form

	user, other_user = _sales_users(2)
	mobile = _mobile()
	first = _submit(cleanup, user, mobile=mobile, patient_name="Repeat Tap")
	orders = frappe.db.count("Sales Order", {"custom_of_mobile": mobile})

	# Same patient, or someone else on that phone, or the mobile written another way: refused.
	for again in (_answers(mobile=mobile, patient_name="Repeat Tap"), _answers(mobile="+91 " + mobile),
			_sleep_study(mobile=mobile)):
		try:
			_as("Guest", order_form.submit, _token(user)[1], again)
		except order_form.AlreadySubmitted as exc:
			message = str(exc)
		else:
			raise AssertionError("a second submission within 24 hours made a second draft")
	assert "already received" in message and "last 24 hours" in message, message
	assert frappe.db.count("Sales Order", {"custom_of_mobile": mobile}) == orders, "a refusal left an order"

	# Through another Sales Person's link it goes through.
	theirs = _submit(cleanup, other_user, mobile=mobile, patient_name="Repeat Tap")
	assert frappe.db.get_value("Sales Order", theirs, "sales_person") == current_sales_person(other_user)

	# After 24 hours the same link takes it again.
	_a_day_ago(first)
	later = _submit(cleanup, user, mobile=mobile, patient_name="Repeat Tap")
	assert later != first


def test_the_per_ip_rate_limit_still_turns_away_a_flood(cleanup):
	from nhk.api import order_form

	token = _token(_sales_users(1)[0])[1]
	ip = "203.0.113.%d" % (uuid.uuid4().int % 250)
	cmd = "nhk.api.order_form.submit"
	key = frappe.cache.make_key("rl:%s:%s" % (cmd, ip))
	saved = {k: getattr(frappe.local, k, None) for k in ("request", "request_ip", "form_dict")}

	def post_from_that_ip():
		# As the web server sees a guest's POST: the limiter counts by the request's IP
		# and the method called. (`set_user` empties form_dict, so set it after.)
		frappe.local.request = frappe._dict(method="POST")
		frappe.local.request_ip = ip
		frappe.local.form_dict = frappe._dict(cmd=cmd)
		return order_form.submit(token, _answers())

	frappe.cache.setex(key, 60 * 60, order_form.SUBMITS_PER_HOUR)  # this hour's submissions so far
	try:
		result = _as("Guest", post_from_that_ip)
	except frappe.ValidationError as exc:
		assert "rate limit" in str(exc), exc
	else:
		cleanup.add("Customer", frappe.db.get_value("Sales Order", result["name"], "customer"))
		cleanup.add("Sales Order", result["name"])
		raise AssertionError("submission %d in an hour from one IP went through" % (order_form.SUBMITS_PER_HOUR + 1))
	finally:
		frappe.cache.delete(key)
		for k, v in saved.items():
			setattr(frappe.local, k, v)


def test_the_form_refuses_what_the_google_forms_refused(cleanup):
	from nhk.api import order_form

	token = _token(_sales_users(1)[0])[1]
	bad_answers = [
		_answers(patient_name=""), _answers(age=""), _answers(mobile="98abc"), _answers(doctor=""),
		_answers(delivery_address=""), _answers(diagnosis=""), _answers(email=""), _answers(email="not-an-email"),
		_answers(kind="Shopping Cart"), _answers(rent=[]), _answers(rent=[{"product": "Oxygen Concentrator"}]),
		_answers(rent=[{"product": "Rocket", "duration": "7 days"}]),
		_answers(rent=[{"product": "Oxygen Concentrator", "duration": "7 days"},       # one product per period
					   {"product": "Oxygen Cylinder", "duration": "7 days"}]),
		_answers(kind="Purchase", rent=[], purchase=[]), _answers(kind="Titration / CPAP Trial", rent=[]),
		_answers(kind="Diagnostic Study", rent=[], test="ABPM Test (24 hrs)"),          # no height / weight
		_sleep_study(symptoms=[]), _sleep_study(gender=""), _sleep_study(profession=""), _sleep_study(email=""),
		_sleep_study(study_date="2020-01-01"), _sleep_study(sleep_time="25:99"),
	]
	for answers in bad_answers:
		try:
			_as("Guest", order_form.submit, token, answers)
		except frappe.ValidationError:
			continue
		raise AssertionError("accepted %s" % answers)
	for bad_token in ("nope", ""):
		try:
			_as("Guest", order_form.submit, bad_token, _answers())
		except order_form.BadFormLink:
			continue
		raise AssertionError("accepted token %r" % bad_token)


def test_a_draft_with_a_form_request_cannot_be_submitted(cleanup):
	from nhk.api import order_form

	so = frappe.get_doc("Sales Order", _submit(cleanup, _sales_users(1)[0]))
	try:
		order_form.refuse_placeholder_on_submit(so)
	except frappe.ValidationError:
		pass
	else:
		raise AssertionError("a placeholder row was let through to submit")
	so.items[0].item_code = _priced_item().item_code
	so.items = so.items[:1]
	order_form.refuse_placeholder_on_submit(so)  # nothing left to swap: allowed


def test_a_disabled_sales_person_has_no_form(cleanup):
	from nhk.api import order_form

	sp, token = _token(_sales_users(1)[0])
	cleanup.restore("Sales Person", sp, "enabled")
	frappe.db.set_value("Sales Person", sp, "enabled", 0, update_modified=False)
	try:
		_as("Guest", order_form.submit, token, _answers())
	except order_form.BadFormLink:
		return
	raise AssertionError("a disabled sales person's form stayed open")


# --------------------------------------------------------------------------
# the office's copy
# --------------------------------------------------------------------------

class _Settings:
	"""Admin Settings as `email_copy` reads it, with chosen recipients."""

	def __init__(self, users, real):
		self.email_account = real.email_account
		self.sales_order_email_notification_cc = [frappe._dict(user=u) for u in users]


def _copy_with(users, name):
	from nhk.api import order_form

	get_single = frappe.get_single
	settings = _Settings(users, get_single("Admin Settings"))
	frappe.get_single = lambda doctype: settings if doctype == "Admin Settings" else get_single(doctype)
	SENT.clear()
	try:
		order_form.email_copy(name)
	finally:
		frappe.get_single = get_single
		frappe.set_user("Administrator")
	return list(SENT)


def _copy_of(name, users=None):
	"""The office's copy of order `name`, as the mail it would send: (mail, its HTML body, its attachments)."""
	(sent,) = _copy_with(users or _sales_users(1), name)
	mail = email.message_from_string(sent.message, policy=email.policy.default)
	return mail, mail.get_body(("html",)).get_content(), list(mail.iter_attachments())


def _assert_no_pdf(mail, label):
	"""No PDF on a new order's copy (V3 ticket 42, owner 19 Dec): nothing attached, no application/pdf part."""
	parts = [part.get_content_type() for part in mail.walk()]
	assert list(mail.iter_attachments()) == [] and "application/pdf" not in parts, (label, parts)


def test_a_submission_queues_the_office_copy(cleanup):
	QUEUED.clear()
	name = _submit(cleanup, _sales_users(1)[0])
	assert QUEUED == [name], QUEUED


def test_the_copy_goes_to_the_admin_settings_recipients_with_every_answer(cleanup):
	from nhk.api import order_form

	enabled, other = _sales_users(2)
	disabled = frappe.db.get_value("User", {"enabled": 0, "user_type": "System User"}, "name")
	name = _submit(cleanup, enabled, patient_name="<b>Copy</b> Test", delivery_remarks="Ring twice\nGate 2")

	sent = _copy_with([enabled, other, disabled], name)
	# One mail, one SMTP send, everyone in To: the Email Queue's per-recipient sends reached only the first.
	assert len(sent) == 1, sent
	sent = sent[0]
	expected = frappe.get_all("User", filters={"name": ("in", [enabled, other])}, pluck="email")
	assert sorted(sent.recipients) == sorted(expected), (sent.recipients, "a disabled user is skipped")
	mail = email.message_from_string(sent.message, policy=email.policy.default)
	assert sorted(a.addr_spec for a in mail["To"].addresses) == sorted(expected), mail["To"]
	account = frappe.get_doc("Email Account", frappe.get_single("Admin Settings").email_account)
	assert sent.account.name == account.name
	assert mail["From"].addresses[0].addr_spec == account.email_id, mail["From"]
	assert mail["Subject"] == "<b>Copy</b> Test Order", mail["Subject"]
	assert mail["Message-Id"], "Gmail needs a Message-Id"
	body = mail.get_body(("html",)).get_content()
	for text in ("&lt;b&gt;Copy&lt;/b&gt; Test", "Dr Test, Test Hospital", "Rent: Oxygen Concentrator, 7 days",
			"Ring twice<br>Gate 2", current_sales_person(enabled)):
		assert text in body, text
	assert "<b>Copy</b>" not in body, "the public form's input must be escaped"
	_assert_no_pdf(mail, name)
	notes = frappe.get_all("Comment", filters={"reference_doctype": "Sales Order", "reference_name": name,
		"comment_type": "Info"}, pluck="content")
	assert any(all(e in n for e in expected) for n in notes), notes


def test_no_recipients_or_no_order_sends_nothing(cleanup):
	name = _submit(cleanup, _sales_users(1)[0])
	assert _copy_with([], name) == []
	assert _copy_with([_sales_users(1)[0]], "SAL-ORD-NO-SUCH-ORDER") == []


# The copy names the patient and the kind, never the order number (V3 ticket 37, client 18 Dec): the office
# sorts these mails into Gmail labels on "Order" and "Sleep Study".


def test_the_copy_is_the_patients_order_with_no_order_number_but_the_link(cleanup):
	name = _submit(cleanup, _sales_users(1)[0], patient_name="Sandeep  Copy Test")
	mail, body, _attachments = _copy_of(name)

	assert mail["Subject"] == "Sandeep Copy Test Order", mail["Subject"]
	link = "/app/sales-order/" + name
	assert link in body and "Open the order" in body, "the link to the order stays"
	assert name not in body.replace(link, ""), body
	assert "Sales Person" in body and "Sandeep" in body, body
	_assert_no_pdf(mail, name)


def test_a_sleep_study_is_titled_sleep_study_and_every_other_request_order(cleanup):
	user = _sales_users(1)[0]
	sleep = _submit(cleanup, user, **_sleep_study(patient_name="Sandeep Sleep"))
	mail, _body, _attachments = _copy_of(sleep)
	assert mail["Subject"] == "Sandeep Sleep Sleep Study", mail["Subject"]
	_assert_no_pdf(mail, sleep)

	others = {
		"Purchase": {"kind": "Purchase", "purchase": ["Auto CPAP"]},
		"Titration": {"kind": "Titration / CPAP Trial", "titration_days": "2 Days"},
		"Nursing": {"kind": "Nursing / Caretaker"},
		"ABPM": {"kind": "Diagnostic Study", "test": "ABPM Test (24 hrs)", "height": "170 cm", "weight": "80 kg"},
		"Holter": {"kind": "Diagnostic Study", "test": "Holter Test", "height": "170 cm", "weight": "80 kg"},
	}
	for label, request in others.items():
		name = _submit(cleanup, user, patient_name="Sandeep " + label, rent=[], **request)
		mail, _body, _attachments = _copy_of(name)
		assert mail["Subject"] == "Sandeep %s Order" % label, (label, mail["Subject"])
		_assert_no_pdf(mail, label)


def test_with_form_answers_the_forms_test_decides_whatever_the_order_became(cleanup):
	"""`kinds_of` reads the form's test on drafts only, and a renewal first; the copy follows the form."""
	sleep = _submit(cleanup, _sales_users(1)[0], **_sleep_study(patient_name="Sandeep Renewed"))
	earlier = frappe.get_all("Sales Order", filters={"docstatus": 1}, limit=1, pluck="name")[0]
	frappe.db.set_value("Sales Order", sleep, "previous_order_id", earlier, update_modified=False)
	mail, _body, _attachments = _copy_of(sleep)
	assert mail["Subject"] == "Sandeep Renewed Sleep Study", mail["Subject"]


def test_an_order_raised_from_the_app_is_titled_by_its_own_request(cleanup):
	"""`new_order_from` (`draft_from_order`) stores the request's answers as the form does, so its test
	decides."""
	from nhk.api import order_form

	user = _sales_users(1)[0]
	source = _submit(cleanup, user, patient_name="Sandeep From App")
	sales_person = current_sales_person(user)
	requests = (
		({"kind": "Diagnostic Study", "test": "Sleep Study Test"}, "Sandeep From App Sleep Study"),
		({"kind": "Purchase", "purchase": ["Bipap"]}, "Sandeep From App Order"),
	)
	for request, title in requests:
		new = order_form.draft_from_order(frappe.get_doc("Sales Order", source), request, sales_person).name
		cleanup.add("Sales Order", new)
		mail, body, _attachments = _copy_of(new)
		assert mail["Subject"] == title, mail["Subject"]
		assert new not in body.replace("/app/sales-order/" + new, "")
		_assert_no_pdf(mail, title)


def test_an_order_with_no_form_answers_is_a_sleep_study_by_its_items(cleanup):
	"""The same rule as the app's order labels and the Draft Orders tabs (`nhk.api.revenue.kinds_of`): a desk
	order with a sleep study item is a Sleep Study. The copy only reads the order, but notes on it that it
	went."""
	from nhk.api.revenue import kinds_of
	from nhk.nhk.report.sales_person_doctor_monthly import sales_person_doctor_monthly as report

	desk = frappe.db.sql(
		"""select name, customer_name from `tabSales Order`
		where docstatus = 1 and coalesce(custom_of_kind, '') = '' and coalesce(customer_name, '') != ''
			and order_type = 'Rental'
		order by creation desc limit 200""",
		as_dict=True,
	)
	kinds = kinds_of([o.name for o in desk])
	sleep = next((o for o in desk if kinds[o.name] == report.SLEEP_STUDY), None)
	rental = next((o for o in desk if kinds[o.name] == report.RENTAL), None)
	assert sleep and rental, "the snapshot needs a recent submitted desk sleep study and a desk rental"
	before = {o.name: _comments_on(o.name) for o in (sleep, rental)}
	try:
		for order, word in ((sleep, "Sleep Study"), (rental, "Order")):
			mail, _body, _attachments = _copy_of(order.name)
			assert mail["Subject"] == "%s %s" % (" ".join(order.customer_name.split()), word), mail["Subject"]
			_assert_no_pdf(mail, order.name)
	finally:
		for order in (sleep, rental):
			for comment in _comments_on(order.name) - before[order.name]:
				frappe.delete_doc("Comment", comment, ignore_permissions=True, force=True)
		frappe.db.commit()


def _comments_on(order):
	return set(frappe.get_all("Comment", filters={"reference_doctype": "Sales Order", "reference_name": order},
		pluck="name"))


def test_the_copy_makes_no_print_and_goes_without_a_pdf(cleanup):
	"""A new order's copy has no PDF (V3 ticket 42, owner 19 Dec): the order is never printed for it, for any
	kind of request, and nothing is logged."""
	from frappe.utils import pdf as frappe_pdf

	user = _sales_users(1)[0]
	names = {
		"Sandeep Rent Order": _submit(cleanup, user, patient_name="Sandeep Rent"),
		"Sandeep Bought Order": _submit(cleanup, user, patient_name="Sandeep Bought", rent=[], kind="Purchase",
			purchase=["Auto CPAP"]),
		"Sandeep Slept Sleep Study": _submit(cleanup, user, **_sleep_study(patient_name="Sandeep Slept")),
	}
	printed = []
	get_print, get_pdf = frappe.get_print, frappe_pdf.get_pdf

	def recording(*args, **kwargs):
		printed.append((args, kwargs))
		raise AssertionError("the copy printed the order")

	logs = set(frappe.get_all("Error Log", pluck="name"))
	frappe.get_print = frappe_pdf.get_pdf = recording
	try:
		copies = {title: _copy_of(name) for title, name in names.items()}
	finally:
		frappe.get_print, frappe_pdf.get_pdf = get_print, get_pdf
		for log in set(frappe.get_all("Error Log", pluck="name")) - logs:
			cleanup.add("Error Log", log)
	assert printed == [], printed
	for title, (mail, body, _attachments) in copies.items():
		assert mail["Subject"] == title, (title, mail["Subject"])
		_assert_no_pdf(mail, title)
		patient = " ".join(title.split()[:2])
		assert patient in body, (title, "the body names the patient")
	assert not frappe.get_all("Error Log", filters={"name": ("not in", list(logs) or [""]),
		"reference_name": ("in", list(names.values()))}), "the copy logged an error"



def test_a_request_that_is_not_a_sleep_study_stores_no_sleep_or_wake_time(cleanup):
	"""Frappe's `new_doc` and `insert` fill every empty Time field with the time now (V3 ticket 18: the
	submission's own time showed as Wake up time on rentals)."""
	name = _submit(cleanup, _sales_users(1)[0])
	stored = frappe.db.get_value("Sales Order", name, ["custom_of_sleep_time", "custom_of_wake_time"])
	assert stored == (None, None), stored


if __name__ == "__main__":
	import harness
	raise SystemExit(harness.run(sys.modules[__name__]))
