"""The sales person's public order form (`nhk.api.order_form`).

One form replaces two Google Forms the sales people used (user, 2026-10-19):
*Patient Registration Form* (Rent / Purchase / Titration-CPAP Trial / Diagnostic
Study / Nursing) and *Patient Registration Form For Sleep Study*. The sleep study
form is the Diagnostic Study → Sleep Study branch of this one.

A submission is a **draft Sales Order** (docstatus 0) with `sales_person` set,
so the Sales Order list is the one common sheet every form feeds. Every answer
is stored on the order, in the *Order Form* tab (`custom_of_*` fields, patch
`add_order_form_fields`). The patient is a Customer, matched by mobile and
name (see `_customer_for`).

**One submission a day per phone and link** (V3 ticket 08). A second
submission with the same mobile through the same Sales Person's link within
REPEAT_HOURS is refused with AlreadySubmitted, so repeated taps make no repeated
drafts. The per-IP rate limit on `submit` stays as well.

**Items without amounts.** NHK's Items are mostly single serial-numbered
devices that the office assigns later, so the form offers the Google Forms'
product names, never an Item or a price. Each requested product becomes a row
of the placeholder Item `ORDER FORM REQUEST` at rate 0, described with the
product; on a Rental order, which refuses the same Item twice, one row
describes them all. *Requested* (`custom_of_products`) lists every one either way. The office replaces those rows with real Items; `before_submit`
refuses an order that still has one.

**The referring doctor is typed, never looked up**: the Referrer list is
confidential. The text goes in `custom_of_doctor`; the office links the
Referrer (mandatory on submit, skipped for the draft). A logged-in Sales Person
may link it themselves on their draft, from the app (`referrer_values`, V3
ticket 26).

**The token says whom it is from** (user, 2026-10-19). Each Sales Person stores
a random token in `custom_order_form_token`; the office copies the link,
`/order-form?token=<token>`, from the Sales Person form and can replace the
token when a link leaks. No login. A Sales Person reads their own two links in
the app (`nhk.api.sales_person.form_links`) and cannot replace them. A link is
made from the address the request came in on (`_link`, V3 ticket 18).

A new order alerts its Sales Person's phone once it is committed
(`nhk.api.notify.order_from_form`, V3 ticket 15).

Logged in, a sales person follows their orders through the Sales Person API
(`nhk.api.sales_person`), which took over `my_orders`, `order` and `comment`
from this module in V3.
"""

import re
import secrets
import unicodedata

import frappe
from frappe import _
from frappe.email.email_body import get_email, get_message_id
from frappe.rate_limiter import rate_limit
from frappe.utils import add_to_date, cstr, formatdate, get_url, getdate, now_datetime, today
from frappe.utils.data import get_host_name_from_request

from nhk.api import notify

ORDER = "Sales Order"
TOKEN_FIELD = "custom_order_form_token"

#: The Item every requested product is booked against until the office picks the real one.
PLACEHOLDER_ITEM = "ORDER FORM REQUEST"

PRICE_LIST = "Standard Selling"
CUSTOMER_GROUP = "Individual"
TERRITORY = "India"

#: Who may copy or replace a sales person's form link.
LINK_ROLES = ("NHK Admin", "System Manager", "Sales Manager")

# ---------------------------------------------------------------------------
# the form's choices, as the Google Forms had them
# ---------------------------------------------------------------------------

RENT, PURCHASE, TITRATION, DIAGNOSTIC, NURSING = (
	"Rent", "Purchase", "Titration / CPAP Trial", "Diagnostic Study", "Nursing / Caretaker",
)

#: Kind of request → Sales Order `order_type`. Recent orders book devices,
#: studies and nursing as Rental, and purchases as Sales.
KINDS = {RENT: "Rental", PURCHASE: "Sales", TITRATION: "Rental", DIAGNOSTIC: "Rental", NURSING: "Rental"}

RENT_PRODUCTS = (
	"Auto CPAP with new mask tubing", "Auto CPAP without mask tubing", "Oxygen Concentrator", "Oxygen Cylinder",
	"BIPAP with new mask tubing", "BIPAP without mask tubing",
)
RENT_DURATIONS = ("1 day trial", "7 days", "15 days", "30 days")
PURCHASE_PRODUCTS = ("Auto CPAP", "Oxygen Concentrator", "Oxygen Cylinder", "Bipap", "NIV/CPAP Mask & Tubing")
TITRATION_DAYS = ("1 Day", "2 Days", "3 Days")
SLEEP_STUDY = "Sleep Study Test"
#: The answers only the sleep study asks for (`_read`): the *Sleep Study* section of the order, which the desk
#: shows only when the test is a sleep study.
SLEEP_STUDY_ANSWERS = ("profession", "languages", "sleep_time", "wake_time", "study_date", "symptoms")
#: The Time answers. Frappe fills an empty Time field with the time now when the order is made.
TIME_ANSWERS = ("sleep_time", "wake_time")
#: `?form=sleep-study` opens the form on Diagnostic Study → Sleep Study Test
#: with only the sleep study Google Form's questions, for links sent per request.
SLEEP_STUDY_FORM = "sleep-study"
FORMS = (SLEEP_STUDY_FORM,)
TESTS = ("ABPM Test (24 hrs)", "Holter Test", SLEEP_STUDY)
GENDERS = ("Male", "Female", "Other")
LANGUAGES = ("Hindi", "English", "Kannada", "Tamil", "Bengali")
SYMPTOMS = (
	"Smoking", "Alcoholic More than 2 Times a week", "Not Refreshing Sleep", "Day Naps", "Diabetes",
	"High blood pressure", "Heart problem", "Insomnia", "Snoring", "Tired during day time", "Choking in the Night",
	"Day Time Sleepiness", "Low on Energy", "Reduced Sex Drive", "Lack Of Focus", "Stroke", "Headache",
	"None of the Above",
)

#: A typing guard, not a policy.
MAX_TEXT = 140
MAX_LONG_TEXT = 1000
MAX_OTHER_PRODUCTS = 5

SUBMITS_PER_HOUR = 30
#: A mobile number sends one Sales Person's form once in this many hours.
REPEAT_HOURS = 24
#: The office's numbers, as the form's header gives them.
SUPPORT_NUMBERS = "8884880013 or 8884880024"
#: A phone number the form takes (V3 ticket 44): any number of digits, an optional leading `+`.
PHONE_NUMBER_PATTERN = re.compile(r"\+?[0-9]+")

#: The Sales Order check set when the form made a new Customer on a mobile another one already has.
POSSIBLE_DUPLICATE = "custom_possible_duplicate"


def choices():
	"""Every choice the form offers, for the page to draw."""
	return {
		"kinds": list(KINDS), "rent_products": RENT_PRODUCTS, "rent_durations": RENT_DURATIONS,
		"purchase_products": PURCHASE_PRODUCTS, "titration_days": TITRATION_DAYS, "tests": TESTS,
		"sleep_study": SLEEP_STUDY, "genders": GENDERS, "languages": LANGUAGES, "symptoms": SYMPTOMS,
		"kind_names": {"rent": RENT, "purchase": PURCHASE, "titration": TITRATION, "diagnostic": DIAGNOSTIC,
			"nursing": NURSING},
	}


class BadFormLink(frappe.PermissionError):
	"""The form link's token matches no enabled Sales Person."""


class AlreadySubmitted(frappe.ValidationError):
	"""This mobile number sent this Sales Person's form within REPEAT_HOURS."""


# ---------------------------------------------------------------------------
# the token and the link
# ---------------------------------------------------------------------------

def new_token() -> str:
	return secrets.token_urlsafe(18)


def set_token(doc, method=None):
	"""`before_insert` on Sales Person: every new one gets a token."""
	if not doc.get(TOKEN_FIELD):
		doc.set(TOKEN_FIELD, new_token())


def form_sales_person(token) -> str:
	"""The Sales Person a form link's token belongs to, or throw BadFormLink."""
	token = cstr(token).strip()
	row = token and frappe.db.get_value("Sales Person", {TOKEN_FIELD: token, "is_group": 0}, ["name", "enabled"],
		as_dict=True)
	if not row:
		frappe.throw(_("This order form link is not valid. Ask the office for yours."), BadFormLink)
	if not row.enabled:
		frappe.throw(_("This order form is closed. Ask the office."), BadFormLink)
	return row.name


def _link(token, form=None):
	"""The public form link for `token`, on the address the request came in on (V3 ticket 18, demo bug B1).

	Behind nginx that is the site's public address, `https://online.nhkmedical.com`: nginx passes the Host
	and X-Forwarded-Proto on. Frappe's `get_url` would add the bench's own port to it
	(`https://online.nhkmedical.com:8000`, a link patients cannot open) on a bench without the supervisor or
	systemd flag, so it is used only where there is no request (a script) or when the site config names
	its `host_name`.
	"""
	path = f"/order-form?token={token}" + (f"&form={form}" if form else "")
	host = None if (frappe.conf.host_name or frappe.conf.hostname) else get_host_name_from_request()
	return host + path if host else get_url(path)


def links_of(sales_person) -> dict:
	"""`sales_person`'s Order Form and Sleep Study Form links, as the desk's buttons copy them.

	Reads only: a Sales Person with no token yet has no links (None), and this
	never makes or replaces one; only `new_form_link` (admin roles) does that.
	"""
	token = frappe.db.get_value("Sales Person", sales_person, TOKEN_FIELD)
	if not token:
		return {"order_form": None, "sleep_study_form": None}
	return {"order_form": _link(token), "sleep_study_form": _link(token, SLEEP_STUDY_FORM)}


@frappe.whitelist()
def form_link(sales_person, form=None):
	"""`sales_person`'s public form link, making their token first if they have none.

	`form` (one of FORMS) opens the link on that request alone; the token is the same.
	"""
	frappe.only_for(LINK_ROLES)
	form = _pick(form, FORMS, _("Form"), required=False) or None
	if not frappe.db.get_value("Sales Person", sales_person, TOKEN_FIELD):
		new_form_link(sales_person)
	return _link(frappe.db.get_value("Sales Person", sales_person, TOKEN_FIELD), form)


@frappe.whitelist(methods=["POST"])
def new_form_link(sales_person):
	"""Replace `sales_person`'s token, so their old link stops working, and return the new link."""
	frappe.only_for(LINK_ROLES)
	if not frappe.db.exists("Sales Person", sales_person):
		frappe.throw(_("Sales Person {0} not found.").format(sales_person), frappe.DoesNotExistError)
	token = new_token()
	frappe.db.set_value("Sales Person", sales_person, TOKEN_FIELD, token)
	frappe.get_doc("Sales Person", sales_person).add_comment(
		"Info", _("New order form link made; the old one no longer works."))
	return _link(token)


# ---------------------------------------------------------------------------
# the form (public)
# ---------------------------------------------------------------------------

@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=SUBMITS_PER_HOUR, seconds=60 * 60)
def submit(token, form):
	"""Create a draft Sales Order from one form submission and return its name.

	`token` is the form link's; `form` (a dict or JSON) holds the answers under
	the keys the page sends (see `_read`).
	"""
	sales_person = form_sales_person(token)
	answers = _read(frappe.parse_json(form) if isinstance(form, str) else form)
	_refuse_a_repeat(sales_person, answers.mobile)
	customer, possible_duplicate = _customer_for(answers)
	order = _new_draft(sales_person, customer, answers, answers.study_date or getdate(today()),
		{POSSIBLE_DUPLICATE: possible_duplicate, "custom_from_order_form": 1})
	order.add_comment("Comment", _("Raised from the order form of {0}.").format(sales_person))
	_queue_copy(order.name)
	# The Sales Person's phone, after commit (V3 ticket 15).
	notify.order_from_form(order.name, sales_person)
	return {"name": order.name}


def _new_draft(sales_person, customer, answers, delivery_date, fields):
	"""Insert the draft Sales Order that asks for `answers`' products, with every answer stored, and return it.

	The one way an order request becomes a draft: the public form (`submit`) and
	a Sales Person's new order from an existing one (`draft_from_order`, V3
	ticket 19). `fields` are any other Sales Order values to set.
	"""
	requested = _requested(answers)
	order = frappe.new_doc(ORDER)
	order.update({
		"customer": customer,
		"order_type": KINDS[answers.kind],
		"transaction_date": today(),
		"delivery_date": delivery_date,
		"selling_price_list": PRICE_LIST,
		"sales_person": sales_person,
		**fields,
		**{f"custom_of_{key}": value for key, value in _stored(answers, requested).items()},
	})
	for description in _placeholder_rows(order.order_type, requested):
		order.append("items", {"item_code": PLACEHOLDER_ITEM, "qty": 1, "rate": 0, "description": description,
			"delivery_date": order.delivery_date})
	# The company's default tax template and its rows, which the desk's form fills in the browser. Without the
	# rows the GST Items the office adds later are billed without GST (ESS T-0008158).
	order.set_taxes()

	# The caller has checked who asks; neither a form's guest nor a Sales Person
	# holds rights on Sales Order. The Referrer is mandatory but confidential to
	# the form: the office links it from `custom_of_doctor` before submitting,
	# where Frappe checks mandatory fields again.
	order.flags.ignore_permissions = True
	order.flags.ignore_mandatory = True
	order.insert()
	# `new_doc` and `insert` put the time now in every empty Time field: a rental showed its submission time as
	# the patient's wake up time (V3 ticket 18, demo bug B6). An unanswered time stays empty.
	unanswered = {f"custom_of_{key}": None for key in TIME_ANSWERS if not answers[key]}
	if unanswered:
		frappe.db.set_value(ORDER, order.name, unanswered, update_modified=False)
		order.update(unanswered)
	return order


# ---------------------------------------------------------------------------
# a new order from an existing one (V3 ticket 19)
# ---------------------------------------------------------------------------

#: The answers a patient gives once and every later order of theirs keeps: who
#: they are, where, their phones and their doctor. Not what is asked for, the
#: dates, the delivery time or remarks, or the sleep study's own questions,
#: which belong to one order.
PATIENT_ANSWERS = ("patient_name", "age", "gender", "mobile", "whatsapp", "alternate_mobile", "email",
	"delivery_address", "gps_location", "permanent_address", "doctor", "diagnosis", "height", "weight")

#: The source order's own fields that go with the patient: the Referrer the
#: office linked, the PCC Remarks, and the Customer's address and contact.
#: Never the Technician, visits, payments, deposit, billing or renewal chain.
CARRIED_FIELDS = ("custom_referrer", "custom_referrer_name", "custom_referrer_hospital", "custom_pcc_remarks",
	"customer_address", "address_display", "shipping_address_name", "shipping_address", "permanent_address_link",
	"contact_person", "contact_display", "contact_mobile", "contact_phone", "contact_email")


def draft_from_order(source, form, sales_person, doctor=None):
	"""A new draft Sales Order for `source`'s patient, asking for what `form` asks for (V3 ticket 19).

	A Sales Person whose patient needs something more (a CPAP after a sleep
	study) starts from that patient's order instead of filling the form again.
	The Customer, the patient's answers (`PATIENT_ANSWERS`; from the order and
	its Customer when the office keyed it in the desk) and `CARRIED_FIELDS` come
	from `source`. `form` holds what is chosen fresh, under the form's own keys:
	`kind` with its products (`rent`, `purchase`, `purchase_other`,
	`titration_days`, `test`), and `delivery_date` (today if none; a sleep
	study's date). The draft goes the form's way (`_new_draft`): placeholder
	rows at rate 0, nothing billed or submitted, the office's copy mailed. Both
	orders name each other in a comment. The caller checks `source` is the Sales
	Person's; no repeat check, as they are logged in.

	`doctor`, a Referrer, replaces `source`'s doctor (V3 ticket 26): the draft
	gets it as `referrer_values` gives it, and the form's doctor answer, which
	would otherwise be a copy naming the old doctor, names the new one.
	"""
	form = frappe._dict(form if isinstance(form, dict) else {})
	a = frappe._dict(dict.fromkeys(("titration_days", "test", "profession", "sleep_time", "wake_time",
		"study_date", "delivery_time", "delivery_remarks")), rent=[], purchase=[], languages=[], symptoms=[])
	a.update(_patient_of(source))
	a.kind = _pick(form.kind, KINDS, _("Type"))
	_read_products(form, a)
	date = getdate(form.delivery_date) if form.delivery_date else getdate(today())
	if date < getdate(today()):
		frappe.throw(_("The date cannot be in the past."))
	if a.test == SLEEP_STUDY:
		a.study_date = date
	carried = {f: source.get(f) for f in CARRIED_FIELDS}
	if doctor is not None:
		carried.update(referrer_values(doctor))
		a.doctor = _doctor_answer(carried)

	order = _new_draft(sales_person, source.customer, a, date, carried)
	order.add_comment("Comment", _("New order raised by {0} from {1}.").format(sales_person, source.name))
	source.add_comment("Comment", _("New order {0} raised from this order by {1}.").format(order.name, sales_person))
	_queue_copy(order.name)
	return order


def _patient_of(source):
	"""`PATIENT_ANSWERS` from `source`'s form answers, else from the order and its Customer."""
	known = {
		"patient_name": source.customer_name, "mobile": source.customer_mobile_no, "email": source.customer_email_id,
		"delivery_address": source.delivery_address, "permanent_address": source.permanent_address,
		"doctor": _doctor_answer(source),
	}
	answers = {}
	for key in PATIENT_ANSWERS:
		value = source.get(f"custom_of_{key}")
		answers[key] = value if cstr(value).strip() else (known.get(key) or "")
	return answers


def _doctor_answer(values):
	"""The form's doctor answer for a Referrer: its name and Hospital Name, as a person would type them."""
	return ", ".join(cstr(values.get(f)).strip() for f in (REFERRER_NAME, REFERRER_HOSPITAL)
		if cstr(values.get(f)).strip())


# ---------------------------------------------------------------------------
# the order's doctor (V3 ticket 26)
# ---------------------------------------------------------------------------

#: The doctor master. Each row is a doctor who refers patients: `doctor_name` and `hospital` (a Hospital) say who
#: and where. Its older free-text `hospital_name` is kept but hidden in the desk and used nowhere (the owner,
#: 17 Dec). It also holds each doctor's commission, never shown to a Sales Person.
REFERRER = "Referrer"
#: The Sales Order's link to its doctor, and the Referrer Name and Hospital Name (ticket 21) fetched from it.
REFERRER_FIELD = "custom_referrer"
REFERRER_NAME = "custom_referrer_name"
REFERRER_HOSPITAL = "custom_referrer_hospital"


def referrer_values(doctor, order=None):
	"""The Sales Order values a desk save stores when Referrer `doctor` is linked: the link, and every field
	fetched from it (Referrer Name, Hospital Name), through Frappe's own fetch. On `order`, a field fetched only
	when empty keeps a value it has, as on the desk. Refuses an empty or unknown doctor.

	The public order form never looks the list up (the doctor is typed); a
	logged-in Sales Person picks from it (`nhk.api.sales_person.doctors`).
	"""
	doctor = cstr(doctor).strip()
	if not doctor:
		frappe.throw(_("Choose a doctor."))
	fetched = [df for df in frappe.get_meta(ORDER).get_fields_to_fetch(REFERRER_FIELD)
		if not df.fetch_if_empty or not (order and order.get(df.fieldname))]
	values = frappe.db.get_value(REFERRER, doctor, ["name", *(df.fetch_from.split(".")[-1] for df in fetched)],
		as_dict=True)
	if not values:
		frappe.throw(_("Doctor {0} not found.").format(doctor), frappe.DoesNotExistError)
	holder = frappe.new_doc(ORDER)
	for df in fetched:
		holder.set_fetch_from_value(REFERRER, df, values)
	return {REFERRER_FIELD: values.name, **{df.fieldname: holder.get(df.fieldname) for df in fetched}}


# ---------------------------------------------------------------------------
# the office's copy (user, 2026-10-26)
# ---------------------------------------------------------------------------

#: Formatted for reading; every other answer goes in as typed, escaped.
DATE_TYPES = ("Date", "Time", "Datetime")


def _queue_copy(name):
	"""Queue the office's copy once the order is committed. The one seam to the mail; tests replace it."""
	frappe.enqueue("nhk.api.order_form.email_copy", queue="short", enqueue_after_commit=True, name=name)


def email_copy(name):
	"""Background job: mail a copy of an order form's draft to the Admin Settings recipients.

	Recipients are *Sales Order Email Notification CC* (enabled Users only), sent
	from its *Email Account* (else the default outgoing one). The body holds every
	answer, so nothing is attached: no PDF of the order (owner, 19 Dec, V3 ticket 42). The subject is the
	patient and "Order" or "Sleep Study" (`_copy_title`, V3 ticket 37); the order number is only in the link to
	the order.

	**One mail, everyone in To, one SMTP send** (user, 2026-11-20). Not the Email
	Queue: it sends a multi-recipient mail as one SMTP send per recipient, all with
	one Message-ID, and Gmail delivers only the first. The order's timeline notes
	who it went to.
	"""
	if not frappe.db.exists(ORDER, name):
		return
	settings = frappe.get_single("Admin Settings")
	users = [row.user for row in settings.sales_order_email_notification_cc]
	recipients = frappe.get_all("User", filters={"name": ("in", users or [""]), "enabled": 1}, pluck="email")
	if not recipients:
		return

	# The form is public, so the job runs as the guest who filled it; the order is read and noted as Administrator.
	frappe.set_user("Administrator")
	order = frappe.get_doc(ORDER, name)
	account = _email_account(settings)
	title = _copy_title(order)
	mail = get_email(
		recipients,
		sender=account.default_sender,
		subject=title,
		msg=_copy_body(order),
		email_account=account,
		expose_recipients="header",
	)
	mail.set_header("Message-Id", get_message_id())
	_smtp_send(account, recipients, mail.as_string())
	order.add_comment("Info", _("Order form copy emailed to {0}").format(", ".join(recipients)))


def _email_account(settings):
	"""The Admin Settings Email Account, else Frappe's default outgoing one."""
	from frappe.email.doctype.email_account.email_account import EmailAccount

	if settings.email_account:
		return frappe.get_doc("Email Account", settings.email_account)
	return EmailAccount.find_outgoing(_raise_error=True)


def _smtp_send(account, recipients, message):
	"""One SMTP send to every recipient. The one seam to the mail server; tests replace it."""
	server = account.get_smtp_server()
	try:
		server.session.sendmail(account.email_id, recipients, message.encode())
	finally:
		server.quit()


def _copy_title(order):
	"""The copy's subject: the patient, then "Sleep Study" or "Order" (V3 ticket 37).

	The client files these mails under Gmail labels on those two words. With form answers, the form's test
	decides: Sleep Study Test (the Sleep Study Form, or Diagnostic Study → Sleep Study Test; an order raised in
	the app with `draft_from_order` stores the same answers) is a Sleep Study, every other request (Rent,
	Purchase, Titration / CPAP Trial, Nursing / Caretaker, ABPM, Holter) an Order, even once the office has
	submitted it. Without, the rule the app's order labels and the Draft Orders tabs use
	(`nhk.api.revenue.kinds_of`): a sleep study item makes it a Sleep Study. The order number is not in it.
	Words are not translated: the labels match them as written.
	"""
	if order.custom_of_kind:
		sleep_study = order.custom_of_test == SLEEP_STUDY
	else:
		from nhk.api.revenue import kinds_of
		from nhk.nhk.report.sales_person_doctor_monthly import sales_person_doctor_monthly as report

		sleep_study = kinds_of([order.name])[order.name] == report.SLEEP_STUDY
	kind = "Sleep Study" if sleep_study else "Order"
	patient = " ".join(cstr(order.custom_of_patient_name or order.customer_name).split())
	return f"{patient} {kind}" if patient else kind


def _copy_body(order):
	"""Every answer of the *Order Form* tab, in the tab's order, escaped: the form is public. No order number
	(V3 ticket 37); the link to the order carries it."""
	from frappe.utils import escape_html
	from frappe.utils.formatters import format_value

	rows = [(_("Sales Person"), order.sales_person)]
	for df in order.meta.fields:
		value = order.get(df.fieldname)
		if df.fieldname.startswith("custom_of_") and df.fieldtype not in frappe.model.no_value_fields and value:
			rows.append((_(df.label), format_value(value, df, order) if df.fieldtype in DATE_TYPES else value))
	cells = "".join(
		"<tr><th align='left' valign='top'>{0}</th><td>{1}</td></tr>".format(
			escape_html(label), escape_html(cstr(value)).replace("\n", "<br>"))
		for label, value in rows
	)
	link = get_url(f"/app/sales-order/{order.name}")
	return (f"<p>{_('A new order came in through the order form.')}</p>"
		f"<table border='1' cellpadding='5' cellspacing='0'>{cells}</table>"
		f"<p><a href='{link}'>{_('Open the order')}</a></p>")


def _read(form):
	"""The answers, cleaned and checked as the Google Forms checked them, or a ValidationError."""
	form = frappe._dict(form or {})
	a = frappe._dict(
		kind=_pick(form.kind, KINDS, _("Type")),
		patient_name=_text(form.patient_name, _("Name"), required=True),
		age=_text(form.age, _("Age"), required=True, limit=20),
		gender=_gender(form.gender, form.gender_other),
		mobile=_mobile(form.mobile, _("Mobile number"), required=True),
		whatsapp=_mobile(form.whatsapp, _("WhatsApp number")),
		alternate_mobile=_mobile(form.alternate_mobile, _("Alternative mobile number")),
		email=_email(form.email),  # both Google Forms required it
		delivery_address=_text(form.delivery_address, _("Address"), required=True, limit=MAX_LONG_TEXT),
		gps_location=_text(form.gps_location, _("GPS location"), limit=MAX_LONG_TEXT),
		permanent_address=_text(form.permanent_address, _("Permanent address"), limit=MAX_LONG_TEXT),
		doctor=_text(form.doctor, _("Dr name & hospital name"), required=True),
		diagnosis=_text(form.diagnosis, _("Diagnosis"), limit=MAX_LONG_TEXT),
		height=_text(form.height, _("Height"), limit=20),
		weight=_text(form.weight, _("Weight"), limit=20),
		delivery_time=_text(form.delivery_time, _("Delivery time")),
		delivery_remarks=_text(form.delivery_remarks, _("Delivery remarks"), limit=MAX_LONG_TEXT),
		rent=[],
		purchase=[],
		titration_days=None,
		test=None,
		profession=None,
		languages=[],
		symptoms=[],
		sleep_time=None,
		wake_time=None,
		study_date=None,
	)

	if not a.email:
		frappe.throw(_("Email is required."))

	_read_products(form, a)
	if a.kind == DIAGNOSTIC and not (a.height and a.weight):
		frappe.throw(_("Height and weight are required for a diagnostic study."))

	if a.test == SLEEP_STUDY:
		# The sleep study form's own questions.
		if not a.gender:
			frappe.throw(_("Gender is required."))
		a.profession = _text(form.profession, _("Profession"), required=True)
		a.languages = [_pick(x, LANGUAGES, _("Preferred language")) for x in (form.languages or [])]
		other_language = _text(form.language_other, _("Other language"))
		if other_language:
			a.languages.append(other_language)
		a.symptoms = [_pick(x, SYMPTOMS, _("Symptom")) for x in (form.symptoms or [])]
		if not a.symptoms:
			frappe.throw(_("Tick at least one of the listed conditions, or None of the Above."))
		a.sleep_time = _time(form.sleep_time, _("Sleep time"))
		a.wake_time = _time(form.wake_time, _("Wake up time"))
		a.study_date = getdate(form.study_date) if form.study_date else None
		if a.study_date and a.study_date < getdate(today()):
			frappe.throw(_("The sleep study cannot be scheduled in the past."))
	elif not a.diagnosis:
		# The patient registration form asked for it; the sleep study form did not.
		frappe.throw(_("Diagnosis / problems faced by the patient is required."))
	return a


def _read_products(form, a):
	"""Put what `form` asks for under `a.kind` in `a` (rent, purchase, titration_days, test), checked as the
	Google Forms checked it, or a ValidationError."""
	if a.kind == RENT:
		# The Google Form's grid: one row per period, at most one product in each.
		for row in form.rent or []:
			row = frappe._dict(row)
			a.rent.append((_pick(row.product, RENT_PRODUCTS, _("Rental product")),
				_pick(row.duration, RENT_DURATIONS, _("Rental period"))))
		if not a.rent:
			frappe.throw(_("Choose at least one product in the rental grid."))
		if len({duration for _product, duration in a.rent}) < len(a.rent):
			frappe.throw(_("Choose one product per rental period."))
	elif a.kind == PURCHASE:
		for product in form.purchase or []:
			a.purchase.append(_pick(product, PURCHASE_PRODUCTS, _("Product")))
		others = [_text(o, _("Other product")) for o in (form.purchase_other or []) if cstr(o).strip()]
		a.purchase += others[:MAX_OTHER_PRODUCTS]
		if not a.purchase:
			frappe.throw(_("Choose at least one product to buy."))
	elif a.kind == TITRATION:
		a.titration_days = _pick(form.titration_days, TITRATION_DAYS, _("Number of days"))
	elif a.kind == DIAGNOSTIC:
		a.test = _pick(form.test, TESTS, _("Test"))


def _requested(a):
	"""One line per product or service asked for: the description of its placeholder row."""
	if a.kind == RENT:
		return [_("Rent: {0}, {1}").format(product, duration) for product, duration in a.rent]
	if a.kind == PURCHASE:
		return [_("Purchase: {0}").format(product) for product in a.purchase]
	if a.kind == TITRATION:
		return [_("Titration / CPAP trial: {0}").format(a.titration_days)]
	if a.kind == DIAGNOSTIC:
		return [_("Diagnostic study: {0}").format(a.test)]
	return [_("Nursing / Caretaker")]


def _placeholder_rows(order_type, requested):
	"""The descriptions of the placeholder rows: one per request, or all in one on a Rental order.

	The ERPNext fork refuses the same Item twice on a Rental order
	(`SalesOrder.prevent_duplicate_items`), and every request is the one placeholder
	Item. Either way `custom_of_products` (Requested) keeps one line per request,
	whatever the office later does to the item table.
	"""
	if order_type == "Rental":
		return ["<br>".join(requested)]
	return requested


def _stored(a, requested):
	"""The `custom_of_*` values: every answer, as the office reads it on the order."""
	return {
		"kind": a.kind, "patient_name": a.patient_name, "age": a.age, "gender": a.gender or None,
		"mobile": a.mobile, "whatsapp": a.whatsapp, "alternate_mobile": a.alternate_mobile, "email": a.email,
		"delivery_address": a.delivery_address, "gps_location": a.gps_location,
		"permanent_address": a.permanent_address, "doctor": a.doctor, "diagnosis": a.diagnosis,
		"height": a.height, "weight": a.weight, "products": "\n".join(requested),
		"titration_days": a.titration_days, "test": a.test, "profession": a.profession,
		"languages": ", ".join(a.languages), "symptoms": ", ".join(a.symptoms), "sleep_time": a.sleep_time,
		"wake_time": a.wake_time, "study_date": a.study_date, "delivery_time": a.delivery_time,
		"delivery_remarks": a.delivery_remarks,
	}


def _text(value, label, required=False, limit=MAX_TEXT):
	# Short answers collapse to one line; addresses and remarks keep theirs.
	value = cstr(value).strip() if limit > MAX_TEXT else " ".join(cstr(value).split())
	if required and not value:
		frappe.throw(_("{0} is required.").format(label))
	if len(value) > limit:
		frappe.throw(_("{0} is at most {1} characters.").format(label, limit))
	return value


def _pick(value, allowed, label, required=True):
	value = cstr(value).strip()
	if not value and not required:
		return ""
	if value not in allowed:
		frappe.throw(_("Choose a {0}.").format(label.lower()) if not value else
			_("{0} is not a choice for {1}.").format(value, label))
	return value


def _gender(value, other):
	"""Male, Female, or what was typed beside Other, as the sleep study form allowed."""
	value = _pick(value, GENDERS, _("Gender"), required=False)
	if value == "Other":
		return _text(other, _("Gender")) or value
	return value


def _clean_phone(value):
	"""Strip invisible format/control marks, spaces, dashes, parens and dots (V3 ticket 46)."""
	return "".join(
		c for c in cstr(value).replace("\uff0b", "+")
		if not c.isspace()
		and unicodedata.category(c) not in ("Cf", "Cc", "Pd")
		and c not in "()\u2212."
	)


def _mobile(value, label, required=False):
	"""A phone number as stored: digits with an optional leading `+` (V3 tickets 44, 46).

	The only rule is that it is a number, so Indian and international numbers both go in:
	no length, no first digit. Invisible copy-paste marks (WhatsApp/Contacts bidi marks),
	spaces, dashes, parentheses and dots are dropped. An Indian number with its country code
	(`+91 98450 12345`, `919845012345`) is stored as its 10 digits, so the patient match and
	the repeat check find it whichever way it was typed.
	"""
	number = _clean_phone(value)
	if not number:
		if required:
			frappe.throw(_("{0} is required.").format(label))
		return ""
	if not PHONE_NUMBER_PATTERN.fullmatch(number):
		frappe.throw(_("{0}: enter digits only, with a + in front for an international number.")
			.format(label))
	digits = number.lstrip("+")
	if len(digits) == 12 and digits.startswith("91"):
		return digits[2:]
	return number


def _email(value):
	value = cstr(value).strip()
	if value and not frappe.utils.validate_email_address(value):
		frappe.throw(_("Enter a valid email address."))
	return value


def _time(value, label):
	value = cstr(value).strip()
	if not value:
		return None
	try:
		return frappe.utils.get_time(value).strftime("%H:%M:%S")
	except Exception:
		frappe.throw(_("{0} is not a time.").format(label))


def _refuse_a_repeat(sales_person, mobile):
	"""Throw AlreadySubmitted if `mobile` sent `sales_person`'s form in the last REPEAT_HOURS.

	Any earlier order from the form counts, whoever the patient was, unless it is
	cancelled (submitted and cancelled, or a draft set to Cancelled; owner,
	2026-12-11). Locking the Sales Person row until the
	order is committed makes two taps at once wait for each other, so the second
	sees the first.
	"""
	frappe.db.get_value("Sales Person", sales_person, "name", for_update=True)
	since = add_to_date(now_datetime(), hours=-REPEAT_HOURS)
	# A blank status (old data) is not Cancelled, so such an order still counts.
	if frappe.db.sql(
		"""
		select name from `tabSales Order`
		where sales_person = %s and custom_from_order_form = 1 and custom_of_mobile = %s and creation > %s
			and docstatus != 2 and ifnull(status, '') != 'Cancelled'
		limit 1
		""",
		(sales_person, mobile, since),
	):
		frappe.throw(
			_("We have already received a request from this mobile number in the last {0} hours. "
				"There is no need to send it again: NHK Medical will contact you. "
				"To change anything, call {1}.").format(REPEAT_HOURS, SUPPORT_NUMBERS),
			AlreadySubmitted, title=_("Already received"))


def _name_key(name):
	"""`name` as the form compares names: case and spaces do not count."""
	return " ".join(cstr(name).split()).casefold()


def _customer_for(a):
	"""(Customer, possible duplicate) for this patient.

	The Customer with this mobile and this name (`_name_key`; the newest, should
	there be two), else a new one. When another Customer already has the mobile
	under a different name -- family members often share a phone -- the patients
	are not merged: the new Customer is made and the order is marked a possible
	duplicate for Operations to check. Existing Customers are never renamed.

	A Sales Order fetches `customer_mobile_no`, `delivery_address` and
	`permanent_address` from the Customer on every save, so a new patient's are
	set there; an existing patient's blank ones are filled in. What the form
	said is on the order in `custom_of_*` either way.
	"""
	same_mobile = frappe.db.sql(
		"""
		select name, customer_name, delivery_address, permanent_address, alternate_mobile_no
		from `tabCustomer`
		where disabled = 0 and replace(replace(mobile_number, ' ', ''), '-', '') in (%(mobile)s, %(with_code)s)
		order by modified desc
		""",
		# As `_mobile` stores it; a desk-typed Indian number may carry +91 and spaces (V3 ticket 44).
		{"mobile": a.mobile, "with_code": "+91" + a.mobile},
		as_dict=True,
	)
	patient = _name_key(a.patient_name)
	existing = next((c for c in same_mobile if _name_key(c.customer_name) == patient), None)
	details = {"delivery_address": a.delivery_address, "permanent_address": a.permanent_address,
		"alternate_mobile_no": a.alternate_mobile or a.whatsapp}
	if existing:
		blank = {k: v for k, v in details.items() if v and not cstr(existing.get(k)).strip()}
		if blank:
			frappe.db.set_value("Customer", existing.name, blank)
		return existing.name, 0

	customer = frappe.get_doc({
		"doctype": "Customer",
		"customer_name": a.patient_name,
		"customer_type": "Individual",
		"customer_group": CUSTOMER_GROUP,
		"territory": TERRITORY,
		"gst_category": "Unregistered",
		"mobile_number": a.mobile,
		**details,
	})
	customer.flags.ignore_permissions = True
	customer.insert()
	return customer.name, int(bool(same_mobile))


def renewal_drops_possible_duplicate(doc, method=None):
	"""`before_insert` on Sales Order: a renewal is not marked a possible duplicate.

	Renew (`create_renewal_order` in the fork) copies every field of the order,
	`no_copy` ones too. A renewal is the same patient's next period, checked when
	the first order was, so the mark is cleared (owner, 2026-12-11). A renewal is an
	order with `previous_order_id`, as in `nhk.api.order_steps`. An Amend
	(`amended_from`) is the same order again and keeps the mark; a desk Duplicate
	drops it already, as the field is `no_copy`.
	"""
	if doc.get("previous_order_id") and not doc.get("amended_from"):
		doc.set(POSSIBLE_DUPLICATE, 0)


def refuse_placeholder_on_submit(doc, method=None):
	"""`before_submit` on Sales Order: a form request must be swapped for a real Item first."""
	rows = [row.idx for row in doc.items if row.item_code == PLACEHOLDER_ITEM]
	if rows:
		frappe.throw(_("Replace the order form request in row {0} with the actual item before submitting.").format(
			", ".join(str(i) for i in rows)))


def form_answers(doc):
	"""The order form's answered questions (`custom_of_<question>`), formatted for display.

	Dates and times read as a person writes them, blank answers are left out
	(so a desk-created order with no form answers returns `{}`), and the sleep
	study's own questions (`SLEEP_STUDY_ANSWERS`) appear only when
	`custom_of_test == SLEEP_STUDY` (V3 ticket 18 / V3 ticket 48).
	"""
	if not doc:
		return {}
	sleep_study = doc.get("custom_of_test") == SLEEP_STUDY
	answers = {}
	for f in doc.meta.fields:
		if not f.fieldname.startswith("custom_of_") or f.fieldtype in (
			"Section Break",
			"Column Break",
			"Tab Break",
		):
			continue
		question = f.fieldname[len("custom_of_") :]
		if question in SLEEP_STUDY_ANSWERS and not sleep_study:
			continue
		val = _readable_answer(doc.get(f.fieldname), f.fieldtype)
		if val is None:
			continue
		if isinstance(val, str):
			val = val.strip()
			if not val:
				continue
		answers[question] = val
	return answers


def _readable_answer(value, fieldtype):
	"""A Time as `6:30 AM`, a Date in the site's date format; anything else as stored."""
	if value in (None, "") or (isinstance(value, str) and not value.strip()):
		return None
	if fieldtype == "Time":
		return frappe.utils.get_time(value).strftime("%I:%M %p").lstrip("0")
	if fieldtype == "Date":
		return formatdate(value)
	return value
