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
		_answers(patient_name=""), _answers(age=""), _answers(mobile="12345"), _answers(doctor=""),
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
	assert name in mail["Subject"] and "Rent" in mail["Subject"], mail["Subject"]
	assert mail["Message-Id"], "Gmail needs a Message-Id"
	body = mail.get_body(("html",)).get_content()
	for text in ("&lt;b&gt;Copy&lt;/b&gt; Test", "Dr Test, Test Hospital", "Rent: Oxygen Concentrator, 7 days",
			"Ring twice<br>Gate 2", current_sales_person(enabled)):
		assert text in body, text
	assert "<b>Copy</b>" not in body, "the public form's input must be escaped"
	(pdf,) = list(mail.iter_attachments())
	assert pdf.get_filename() == name + ".pdf" and pdf.get_content()[:4] == b"%PDF", pdf.get_filename()
	notes = frappe.get_all("Comment", filters={"reference_doctype": "Sales Order", "reference_name": name,
		"comment_type": "Info"}, pluck="content")
	assert any(all(e in n for e in expected) for n in notes), notes


def test_no_recipients_or_no_order_sends_nothing(cleanup):
	name = _submit(cleanup, _sales_users(1)[0])
	assert _copy_with([], name) == []
	assert _copy_with([_sales_users(1)[0]], "SAL-ORD-NO-SUCH-ORDER") == []



def test_a_request_that_is_not_a_sleep_study_stores_no_sleep_or_wake_time(cleanup):
	"""Frappe's `new_doc` and `insert` fill every empty Time field with the time now (V3 ticket 18: the
	submission's own time showed as Wake up time on rentals)."""
	name = _submit(cleanup, _sales_users(1)[0])
	stored = frappe.db.get_value("Sales Order", name, ["custom_of_sleep_time", "custom_of_wake_time"])
	assert stored == (None, None), stored


if __name__ == "__main__":
	import harness
	raise SystemExit(harness.run(sys.modules[__name__]))
