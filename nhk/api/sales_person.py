"""The Sales Person's side of the NHK Medical app: the Sales Person API.

A sibling of the Office API (`nhk.api.ops`), for the people a Sales Order is
tagged to (V3 spec: Identity and roles; Sales Person API). Their logins are
Website Users with the `NHK Sales Person` role, which grants nothing on the
desk; everything a Sales Person reads or writes goes through here, and this
module checks on the server that it is theirs.

**Who is a Sales Person** is decided by records, never by role: login →
Employee (`user_id`) → enabled, non-group Sales Person, as the public order
form decides whose a submission is. A login matching no Sales Person, or more
than one, is not a Sales Person. Every endpoint resolves the caller first
(`current_sales_person`) and refuses anyone else before reading its arguments.

`my_orders`, `order` and `comment` came here from `nhk.api.order_form`
unchanged; the rest of the API arrives with the V3 tickets that need it.
"""

import html
import re
from typing import NamedTuple

import frappe
from frappe import _
from frappe.utils import add_days, cint, cstr, escape_html, flt, formatdate, getdate, today

from nhk.api.order_form import (
	REFERRER,
	REFERRER_FIELD,
	REFERRER_HOSPITAL,
	REFERRER_NAME,
	SLEEP_STUDY,
	SLEEP_STUDY_ANSWERS,
	choices,
	draft_from_order,
	links_of,
	referrer_values,
)
from nhk.api.revenue import kinds_of, month_key, parse_month, sales_person_rows
from nhk.api.visits import TECHNICIAN_MOBILE_SQL

ORDER = "Sales Order"

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_COMMENT = 2000
MAX_PCC_REMARKS = 2000

#: The Sales Order field holding the Sales Person's PCC Remarks (fixture
#: `Sales Order-custom_pcc_remarks`). Change-tracked: each edit leaves a Version.
PCC_REMARKS = "custom_pcc_remarks"

#: The Version changes `order` shows in its timeline, and the kind each one is.
_TIMELINE_CHANGES = {"status": "status", "docstatus": "status", PCC_REMARKS: "pcc_remarks"}

#: The four stages a Sales Person follows an order through, and the Sales Order
#: statuses each one holds. The one place this mapping lives (V3 spec: Sales
#: Person Home and search): the app shows only what `home` and `orders` return.
#: Every status of the doctype is in exactly one stage; `test_sales_person`
#: reads the doctype's status options and fails when one is missing or doubled.
#:
#: * **Draft** -- not yet submitted by the office.
#: * **Open** -- submitted, and the product has not reached the patient yet:
#:   waiting on the office, a technician or a device, or on its way.
#: * **Active** -- with the patient (rentals in use or due back), or the
#:   technician's work is done and the order is not yet closed.
#: * **Completed** -- finished, closed or cancelled. A cancelled order is
#:   in this stage by its status but is listed and counted only when asked for
#:   (`include_cancelled`, see `_scope`).
STAGES = (
	("draft", "Draft", ("Draft",)),
	("open", "Open", (
		"Pending", "Approved", "Order", "Submitted to Office", "On Hold", "To Pay", "To Deliver and Bill",
		"To Bill", "To Deliver", "Technician Assigned", "Rental Device Assigned", "Ready for Delivery",
		"DISPATCHED",
	)),
	("active", "Active", (
		"DELIVERED", "Active", "Overdue", "RENEWED", "Ready for Pickup", "Picked Up", "Technician Work Done",
		"Partially Closed",
	)),
	("completed", "Completed", (
		"Completed", "Closed", "Cancelled", "Sales Completed", "Rental SO Completed", "SO Completed",
	)),
)

#: The columns of a row in `orders`. The Referrer fields become the row's `doctor` (`_doctor_of`).
_LIST_FIELDS = """so.name, so.customer, so.customer_name, so.customer_mobile_no, so.order_type, so.status,
	so.docstatus, so.transaction_date, so.delivery_date, so.custom_of_kind, so.custom_of_products,
	so.custom_of_doctor, so.custom_referrer, so.custom_referrer_name, so.custom_referrer_hospital, so.creation,
	so.modified"""

#: `doctors` pages.
DEFAULT_DOCTORS = 20
MAX_DOCTORS = 100


class NotASalesPerson(frappe.PermissionError):
	"""The session user is not exactly one enabled Sales Person."""


def _sales_persons_of(user: str) -> list[str]:
	"""Every enabled, non-group Sales Person behind `user`'s Employee, at most two."""
	if user in (None, "", "Guest", "Administrator"):
		return []
	return frappe.db.sql(
		"""
		select sp.name from `tabSales Person` sp
		join `tabEmployee` e on e.name = sp.employee
		where e.user_id = %s and sp.enabled = 1 and sp.is_group = 0
		limit 2
		""",
		user,
		pluck=True,
	)


def sales_person_of(user: str | None = None) -> str | None:
	"""The caller's Sales Person, or None when they are not exactly one. Never throws.

	For `nhk.api.ops.whoami`, which must answer every signed-in user.
	"""
	names = _sales_persons_of(user or frappe.session.user)
	return names[0] if len(names) == 1 else None


def current_sales_person(user: str | None = None) -> str:
	"""Return the `Sales Person` name for the calling user, or throw NotASalesPerson."""
	user = user or frappe.session.user
	names = _sales_persons_of(user)
	if not names:
		frappe.throw(_("No sales person is linked to {0}.").format(user), NotASalesPerson)
	if len(names) > 1:
		# Two Sales Person records on one login would make "whose order is this"
		# ambiguous. Fail loudly rather than pick one.
		frappe.throw(_("More than one sales person is linked to {0}. Ask the office to fix it.").format(user),
			NotASalesPerson)
	return names[0]


def login_of(sales_person: str | None) -> str | None:
	"""The enabled login of a Sales Person, through their Employee, when it resolves back to exactly this
	Sales Person (`sales_person_of`); else None. Never throws.

	Who a Task is assigned to (`nhk.api.request_queue.assign_to_sales_person`) and whose phone a Sales Person's
	alert goes to (`nhk.api.notify`)."""
	if not sales_person:
		return None
	row = frappe.db.sql(
		"""
		select e.user_id from `tabSales Person` sp join `tabEmployee` e on e.name = sp.employee
		where sp.name = %s and sp.enabled = 1 and sp.is_group = 0
		""",
		cstr(sales_person),
	)
	user = row[0][0] if row else None
	if not user or sales_person_of(user) != sales_person or not frappe.db.get_value("User", user, "enabled"):
		return None
	return user


def _own_order(name):
	"""The Sales Order `name`, if it belongs to the caller; else a PermissionError."""
	sales_person = current_sales_person()
	order = frappe.db.get_value(ORDER, cstr(name), ["name", "sales_person", "docstatus"], as_dict=True)
	if not order or order.sales_person != sales_person:
		frappe.throw(_("Sales Order {0} is not one of yours.").format(name), frappe.PermissionError)
	return order


# ---------------------------------------------------------------------------
# following an order
# ---------------------------------------------------------------------------

@frappe.whitelist()
def my_orders(status=None, drafts_only=0, limit=DEFAULT_LIMIT):
	"""The caller's Sales Orders, newest first. `drafts_only` keeps those the office has not submitted."""
	filters = {"sales_person": current_sales_person(), "docstatus": ["<", 2]}
	if cint(drafts_only):
		filters["docstatus"] = 0
	if status:
		filters["status"] = status
	return frappe.get_all(
		ORDER,
		filters=filters,
		fields=["name", "customer", "customer_name", "customer_mobile_no", "order_type", "status", "docstatus",
			"transaction_date", "delivery_date", "custom_of_kind", "custom_of_products", "custom_of_doctor",
			"modified"],
		order_by="creation desc",
		limit=min(cint(limit) or DEFAULT_LIMIT, MAX_LIMIT),
		ignore_permissions=True,
	)


def stage_of(status):
	"""The stage key for a Sales Order status, or None for a status the table does not hold."""
	for key, _label, statuses in STAGES:
		if status in statuses:
			return key
	return None


def _flag(value):
	"""A query-string flag: 1 or "true" (any case) is on, anything else is off."""
	return bool(cint(value)) or cstr(value).strip().lower() == "true"


def _month_bounds(month=None):
	"""`(start, end, 'YYYY-MM')` for `month` (this calendar month when None), matching `revenue`."""
	year, number = parse_month(month)
	start = getdate(f"{year}-{number:02d}-01")
	end = getdate(f"{year + (number == 12)}-{number % 12 + 1:02d}-01")
	return start, end, month_key(year, number)


def _today_bounds():
	"""Half-open `[today, tomorrow)` on `transaction_date` in the site's timezone."""
	day = getdate(today())
	return day, add_days(day, 1)


def _scope(sales_person, stage=None, search="", include_cancelled=False, date_from=None, date_to=None):
	"""The `where` clause (and values) for the caller's orders: theirs, in `stage`, matching `search`,
	and optionally within `[date_from, date_to)` on `transaction_date`.

	The Sales Person is always part of it: a stage, a search, a date window or a cursor can
	only narrow what the caller owns, never widen it.
	"""
	clauses = ["so.sales_person = %(sales_person)s"]
	if not include_cancelled:
		clauses.append("so.docstatus < 2")
	values = {"sales_person": sales_person}
	if stage:
		statuses = next((s for key, _label, s in STAGES if key == stage), None)
		if statuses is None:
			frappe.throw(_("Unknown stage {0}.").format(stage))
		clauses.append("so.status in %(statuses)s")
		values["statuses"] = list(statuses)
	if search:
		clauses.append(_search_clause(search, ("so.name", "so.customer_name"), "so.customer_mobile_no", values))
	if date_from is not None:
		clauses.append("so.transaction_date >= %(date_from)s")
		values["date_from"] = date_from
	if date_to is not None:
		clauses.append("so.transaction_date < %(date_to)s")
		values["date_to"] = date_to
	return " and ".join(clauses), values


def _search_clause(search, columns, mobile_column, values):
	"""`(… or …)`: any of `columns` contains `search`, or `mobile_column` holds the number typed in it.
	Adds the clause's values to `values`."""
	# `%` and `_` typed into the search are text, not wildcards.
	literal = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
	values["like"] = "%" + literal + "%"
	matches = [f"{column} like %(like)s" for column in columns]
	digits = re.sub(r"\D", "", search)
	if len(digits) >= 4:
		# The last ten digits: a number typed with +91 still matches one stored without it.
		matches.append(f"replace(replace({mobile_column}, ' ', ''), '-', '') like %(digits)s")
		values["digits"] = "%" + digits[-10:] + "%"
	return "(" + " or ".join(matches) + ")"


def _stage_counts(sales_person, search="", include_cancelled=False, date_from=None, date_to=None):
	"""[{key, label, count}] for the four stages, in order, under `search` and optional date window."""
	where, values = _scope(sales_person, None, search, include_cancelled, date_from=date_from, date_to=date_to)
	by_status = dict(frappe.db.sql(
		f"select so.status, count(*) from `tabSales Order` so where {where} group by so.status", values))
	return [{"key": key, "label": label, "count": sum(by_status.get(s, 0) for s in statuses)}
		for key, label, statuses in STAGES]


@frappe.whitelist()
def home(search=None, include_cancelled=0, month=None):
	"""The stage shortcuts for Home: the four stages and how many of the caller's orders each holds
	in `month` (this calendar month by default, by `transaction_date`, matching `revenue`)."""
	sales_person = current_sales_person()
	start, end, key = _month_bounds(month)
	return {
		"month": key,
		"stages": _stage_counts(
			sales_person,
			cstr(search).strip(),
			_flag(include_cancelled),
			date_from=start,
			date_to=end,
		),
	}


@frappe.whitelist()
def orders(stage=None, search=None, cursor=None, limit=DEFAULT_LIMIT, include_cancelled=0, today_only=0, month=None):
	"""One page of the caller's Sales Orders, Draft to Completed, newest first. Each row has its `kind`
	(`kinds_of`: Order, Rental, Sleep Study, Service, Visit or Renewal), the label the app shows.

	`stage` is a stage key (`STAGES`); without one every stage is listed.
	`search` matches the Sales Order ID, the patient's name or their mobile
	number. Pages are keyed on the creation time and name, not offsets, so an
	order arriving while someone scrolls does not shift the rest. `stages` are
	the four counts under the same search and date filter, whatever stage is listed.
	Cancelled orders are left out of the list and the counts unless `include_cancelled` is 1.
	When `today_only` is 1 ("true"), only orders whose `transaction_date` is today are listed and counted
	(takes precedence over `month`). Otherwise, when `month` (`YYYY-MM`) is given, only orders whose
	`transaction_date` falls in that calendar month are listed and counted.
	"""
	sales_person = current_sales_person()
	search = cstr(search).strip()
	limit = min(max(cint(limit) or DEFAULT_LIMIT, 1), MAX_LIMIT)

	include_cancelled = _flag(include_cancelled)
	if _flag(today_only):
		date_from, date_to = _today_bounds()
	elif cstr(month).strip():
		date_from, date_to, _month_key = _month_bounds(cstr(month).strip())
	else:
		date_from, date_to = None, None
	where, values = _scope(
		sales_person,
		cstr(stage).strip() or None,
		search,
		include_cancelled,
		date_from=date_from,
		date_to=date_to,
	)
	if cursor:
		try:
			after_creation, after_name = cstr(cursor).split("|", 1)
			frappe.utils.get_datetime(after_creation)
		except Exception:
			frappe.throw(_("That page of orders has expired. Pull down to refresh."))
		where += """ and (so.creation < %(after_creation)s
			or (so.creation = %(after_creation)s and so.name < %(after_name)s))"""
		values.update(after_creation=after_creation, after_name=after_name)

	rows = frappe.db.sql(
		f"""select {_LIST_FIELDS} from `tabSales Order` so where {where}
		order by so.creation desc, so.name desc limit %(limit)s""",
		{**values, "limit": limit + 1}, as_dict=True)
	more = len(rows) > limit
	rows = rows[:limit]
	visits = _visits_of([r.name for r in rows], latest_of_each_type=True)
	kinds = kinds_of([r.name for r in rows])
	for row in rows:
		row["stage"] = stage_of(row.status)
		row["kind"] = kinds[row.name]
		row["visits"] = visits.get(row.name, [])
		row["doctor"] = _doctor_of(row)
		for field in (REFERRER_FIELD, REFERRER_NAME, REFERRER_HOSPITAL):
			del row[field]
	last = rows[-1] if rows else None
	return {
		"rows": rows,
		"next_cursor": "%s|%s" % (last.creation, last.name) if more else None,
		"stages": _stage_counts(sales_person, search, include_cancelled, date_from=date_from, date_to=date_to),
	}


@frappe.whitelist()
def order(name):
	"""One of the caller's Sales Orders: what the form said, its items (no amounts), what is owed, the PCC
	Remarks, who its Technicians are (`_visits_of`), its timeline, the Requests raised on it and the caller's
	own Reminders on it.

	Read-only: nothing here lets the Sales Person change the order beyond
	`comment`, `set_pcc_remarks` and, on a draft, `set_doctor`, so it carries no
	`actions`. `doctor` is the order's Referrer (`_doctor_of`). `new_order`
	holds what the app's Add New Order sheet offers (`_new_order_choices`).
	"""
	_own_order(name)
	doc = frappe.get_doc(ORDER, name)
	return {
		"name": doc.name,
		"customer": doc.customer,
		"customer_name": doc.customer_name,
		"customer_mobile_no": doc.customer_mobile_no,
		"order_type": doc.order_type,
		"kind": kinds_of([doc.name])[doc.name],
		"status": doc.status,
		"is_draft": doc.docstatus == 0,
		"is_cancelled": doc.docstatus == 2,
		"transaction_date": doc.transaction_date,
		"delivery_date": doc.delivery_date,
		"form": _form_answers(doc),
		"doctor": _doctor_of(doc),
		"items": [{"item_code": i.item_code, "item_name": i.item_name, "description": i.description, "qty": i.qty}
			for i in doc.items],
		"pcc_remarks": doc.get(PCC_REMARKS) or "",
		"payment": _payment(doc),
		"visits": _visits_of([doc.name]).get(doc.name, []),
		"timeline": _timeline(doc.name),
		"requests": _requests({SALES_ORDER_FIELD: doc.name}),
		"reminders": _reminders(frappe.session.user, {SALES_ORDER_FIELD: doc.name}),
		"new_order": _new_order_choices(),
	}


def _form_answers(doc):
	"""The order form's answers by question (`custom_of_<question>`), as the order details list them.

	Dates and times read as a person writes them, and the sleep study's own
	questions (`SLEEP_STUDY_ANSWERS`) only on a sleep study, as the desk shows
	its Sleep Study section: rentals showed the submission's own time as Wake up
	time (V3 ticket 18, demo bug B6).
	"""
	sleep_study = doc.get("custom_of_test") == SLEEP_STUDY
	answers = {}
	for f in doc.meta.fields:
		if not f.fieldname.startswith("custom_of_") or f.fieldtype in ("Section Break", "Column Break", "Tab Break"):
			continue
		question = f.fieldname[len("custom_of_"):]
		if question in SLEEP_STUDY_ANSWERS and not sleep_study:
			continue
		answers[question] = _readable(doc.get(f.fieldname), f.fieldtype)
	return answers


def _readable(value, fieldtype):
	"""A Time as `6:30 AM`, a Date in the site's date format; anything else as stored."""
	if value in (None, ""):
		return value
	if fieldtype == "Time":
		return frappe.utils.get_time(value).strftime("%I:%M %p").lstrip("0")
	if fieldtype == "Date":
		return formatdate(value)
	return value


def _visits_of(orders, latest_of_each_type=False):
	"""{order: [visit]}: who each order's Technicians are and how to call them, newest visit first (V3 ticket 17).

	Every visit that has a Technician, done ones included: the Sales Person
	calls them to troubleshoot after a delivery. Left out: a visit its
	Technician handed back (Rejected), no longer theirs, and a Replacement
	called off (Closed and never paid, as `nhk.api.visits` reads it), which
	never happened. The name and number come from the Technician's own record,
	else the visit's copy (`TECHNICIAN_MOBILE_SQL`). `latest_of_each_type`
	keeps one visit per type, for a card in My Orders. Callers pass only orders
	the caller may see.
	"""
	if not orders:
		return {}
	rows = frappe.db.sql(
		f"""
		select v.sales_order_id, v.type, v.status,
			trim(coalesce(nullif(trim(t.name1), ''), v.technician_name, '')) as technician_name,
			{TECHNICIAN_MOBILE_SQL} as technician_mobile_no
		from `tabTechnician Visit Entry` v
		left join `tabTechnician Details` t on t.name = v.technician_id
		where v.sales_order_id in %(orders)s and ifnull(v.technician_id, '') != ''
			and ifnull(v.technician_response, '') != 'Rejected'
			and not (v.type = 'Replacement' and v.status = 'Closed' and ifnull(v.payout_month, '') = '')
		order by v.creation desc, v.name desc
		""",
		{"orders": list(orders)},
		as_dict=True,
	)
	by_order = {}
	for row in rows:
		visits = by_order.setdefault(row.pop("sales_order_id"), [])
		if latest_of_each_type and any(v.type == row.type for v in visits):
			continue
		visits.append(row)
	return by_order


def _payment(doc):
	"""What is owed on a submitted order; None for a draft (nothing is billed before the office submits it)
	and for a cancelled one (`is_cancelled` says why).

	The figures are `get_sales_order_details`, the ones the job screen, the
	Office tab and the desk's "Enter Payment Details" use; `status` is Pending
	or Paid as the Office tab reads them (`nhk.api.ops._payment_status`).
	"""
	if doc.docstatus != 1:
		return None
	from nhk.api.ops import _payment_status
	from nhk.custom_script import get_sales_order_details

	detail = get_sales_order_details(doc.name)
	return {
		"status": _payment_status(detail),
		"total": doc.rounded_total or 0,
		"paid": detail["paid_rental_amount"],
		"unpaid": detail["unpaid_rental_amount"],
		"rental_status": detail["rental_payment_status"],
		# A Data field on the fork's Sales Order: a number typed as text, or nothing.
		"deposit": flt(doc.security_deposit),
		"deposit_paid": detail["paid_security_deposit_amount"],
		"deposit_unpaid": detail["unpaid_security_deposit_amount"],
		"deposit_status": detail["security_deposit_payment_status"],
	}


@frappe.whitelist(methods=["POST"])
def comment(name, text):
	"""Add the caller's comment to one of their Sales Orders; it shows on the desk timeline."""
	_own_order(name)
	text = cstr(text).strip()
	if not text:
		frappe.throw(_("Write a comment first."))
	if len(text) > MAX_COMMENT:
		frappe.throw(_("A comment is at most {0} characters.").format(MAX_COMMENT))

	added = frappe.get_doc(ORDER, name).add_comment("Comment", frappe.utils.escape_html(text))
	return {"name": added.name, "creation": added.creation}


@frappe.whitelist(methods=["POST"])
def set_pcc_remarks(name, text):
	"""Replace the PCC Remarks on one of the caller's Sales Orders, at any stage.

	The old text is kept: the edit is written as a Version, as a desk save
	writes one, so Operations sees who changed it and from what in the order's
	history. Only this field is written, without the order's own save, so a
	note never runs the Sales Order's validations or its after-submit steps.
	Markup is cleaned as a desk save cleans it. The same text again changes
	nothing. Returns the stored text and whether it changed.
	"""
	_own_order(name)
	text = cstr(text).strip()
	if len(text) > MAX_PCC_REMARKS:
		frappe.throw(_("PCC Remarks are at most {0} characters.").format(MAX_PCC_REMARKS))
	if "<" in text or ">" in text:
		from frappe.utils.html_utils import sanitize_html

		text = sanitize_html(text).strip()

	doc = frappe.get_doc(ORDER, name)
	if (doc.get(PCC_REMARKS) or "") == text:
		return {"pcc_remarks": text, "changed": False}

	# The order as it was, child rows and all under their own names, so the Version holds this one change.
	before = frappe.get_doc(doc.as_dict())
	doc.db_set(PCC_REMARKS, text, notify=True)
	version = frappe.new_doc("Version")
	if version.update_version_info(before, doc):
		version.insert(ignore_permissions=True)
	return {"pcc_remarks": text, "changed": True}


@frappe.whitelist(methods=["POST"])
def new_order_from(name, request, doctor=None):
	"""Start a new draft order for the patient of one of the caller's orders, and return its name (V3 ticket 19).

	The patient's details, address, phones, Referrer and PCC Remarks come from
	order `name`; `request` (a dict or JSON) holds what is chosen fresh: `kind`
	and its products, under the order form's keys, and `delivery_date`. See
	`nhk.api.order_form.draft_from_order`. `doctor`, a Referrer ID from
	`doctors`, replaces the copied doctor (V3 ticket 26); empty or missing
	keeps it. The draft waits for Operations in Draft Orders like any form
	order; nothing is billed or submitted. Refused, with nothing made, for an
	order that is not the caller's or an unknown doctor.
	"""
	sales_person = _own_order(name).sales_person
	request = frappe.parse_json(request) if isinstance(request, str) else request
	# An empty doctor from the app means "keep the copied one", not "no doctor".
	doctor = cstr(doctor).strip() or None
	return {"name": draft_from_order(frappe.get_doc(ORDER, name), request, sales_person, doctor).name}


def _new_order_choices():
	"""What Add New Order offers: the order form's kinds and their products, as `new_order_from` checks them."""
	c = choices()
	return {key: list(c[key]) for key in ("kinds", "rent_products", "rent_durations", "purchase_products",
		"titration_days", "tests")} | {"kind_names": c["kind_names"]}


def _timeline(name):
	"""Comments, status changes and PCC Remarks edits on the order, oldest first."""
	entries = [
		{"kind": "comment", "at": c.creation, "by": frappe.utils.get_fullname(c.owner), "text": c.content}
		for c in frappe.get_all(
			"Comment",
			filters={"reference_doctype": ORDER, "reference_name": name, "comment_type": "Comment"},
			fields=["creation", "owner", "content"],
			ignore_permissions=True,
		)
	]
	for v in frappe.get_all(
		"Version",
		filters={"ref_doctype": ORDER, "docname": name},
		fields=["creation", "owner", "data"],
		ignore_permissions=True,
	):
		for field, old, new in (frappe.parse_json(v.data) or {}).get("changed", []):
			if field in _TIMELINE_CHANGES:
				entries.append({"kind": _TIMELINE_CHANGES[field], "at": v.creation,
					"by": frappe.utils.get_fullname(v.owner), "field": field, "from": old, "to": new})
	entries.sort(key=lambda e: e["at"])
	return entries


# ---------------------------------------------------------------------------
# the order's doctor (V3 ticket 26)
# ---------------------------------------------------------------------------

def _doctor_of(row):
	"""An order's doctor as the app shows it: `{id, doctor_name, hospital}` from its Referrer, Referrer Name and
	Hospital Name; None while no Referrer is linked. `row` is the order or one of `orders`' rows."""
	if not row.get(REFERRER_FIELD):
		return None
	return {"id": row.get(REFERRER_FIELD), "doctor_name": row.get(REFERRER_NAME),
		"hospital": row.get(REFERRER_HOSPITAL) or None}


@frappe.whitelist()
def doctors(search=None, limit=DEFAULT_DOCTORS, start=0):
	"""One page of the doctor master (Referrer), Active doctors first and then the rest, each by name, for the
	caller to pick their order's doctor from (the app greys out the others; the owner, 17 Dec).

	`search` matches the doctor's ID, name or linked Hospital, or their
	mobile number (four digits or more; +91 and spaces do not matter). Every
	doctor is listed whatever their Status (Active, Inactive or none):
	Operations link Inactive doctors to new orders every week, and few
	doctors are tied to a Sales Person (ticket 26 evidence). Each row: `id`,
	`doctor_name`, `hospital` (the linked Hospital, whose ID is its name, and
	which becomes the order's Hospital Name), `speciality` and `status`. The
	free-text Hospital Name on the Referrer is neither returned nor searched:
	the owner keeps only the linked Hospital (17 Dec), and it is hidden in the
	desk. Never the doctor's phone or commission. `next_start` is the `start`
	of the next page, None on the last.
	"""
	current_sales_person()
	limit = min(max(cint(limit) or DEFAULT_DOCTORS, 1), MAX_DOCTORS)
	start = max(cint(start), 0)
	search = cstr(search).strip()
	values = {"limit": limit + 1, "start": start}
	where = ""
	if search:
		where = "where " + _search_clause(search, ("r.name", "r.doctor_name", "r.hospital"),
			"r.mobile_number", values)
	rows = frappe.db.sql(
		f"""
		select r.name as id, trim(r.doctor_name) as doctor_name, nullif(r.hospital, '') as hospital,
			nullif(trim(r.speciality), '') as speciality, ifnull(r.status, '') as status
		from `tab{REFERRER}` r {where}
		order by ifnull(r.status, '') = 'Active' desc, trim(r.doctor_name), r.name
		limit %(limit)s offset %(start)s
		""",
		values,
		as_dict=True,
	)
	more = len(rows) > limit
	return {"rows": rows[:limit], "next_start": start + limit if more else None}


@frappe.whitelist(methods=["POST"])
def set_doctor(order, doctor):
	"""Link Referrer `doctor` (an ID from `doctors`) to one of the caller's draft Sales Orders.

	Referrer Name and Hospital Name fill from the doctor as a desk save fills
	them (`nhk.api.order_form.referrer_values`). Only these fields are written,
	without the order's own save, as `set_pcc_remarks` does; a Version keeps
	the old values for the desk, and History says "Doctor set to … by …".
	Once Operations submit the order it is theirs to change: a submitted or
	cancelled order is refused, as is someone else's order or an unknown
	doctor. The same doctor again changes nothing. Returns `changed` and the
	order's `doctor` (`_doctor_of`). The form's typed doctor answer
	(`form.doctor` in `order`) stays as the form had it: it is what was
	written, and `doctor` is the doctor linked.
	"""
	sales_person = _own_order(order).sales_person
	# Locked until the request ends, so Operations cannot submit it between this check and the write.
	doc = frappe.get_doc(ORDER, order, for_update=True)
	if doc.docstatus == 1:
		frappe.throw(_("Sales Order {0} is already submitted. Ask Operations to change its doctor.").format(doc.name))
	if doc.docstatus == 2:
		frappe.throw(_("Sales Order {0} is cancelled. Its doctor cannot be changed.").format(doc.name))
	values = referrer_values(doctor, doc)
	if all(doc.get(field) == value for field, value in values.items()):
		return {"changed": False, "doctor": _doctor_of(doc)}

	# The order as it was, child rows and all under their own names, so the Version holds this one change.
	before = frappe.get_doc(doc.as_dict())
	doc.db_set(values, notify=True)
	version = frappe.new_doc("Version")
	if version.update_version_info(before, doc):
		version.insert(ignore_permissions=True)
	doctor_name = cstr(doc.get(REFERRER_NAME)).strip() or doc.get(REFERRER_FIELD)
	doc.add_comment("Comment", _("Doctor set to {0} by {1}.").format(escape_html(doctor_name),
		escape_html(sales_person)))
	return {"changed": True, "doctor": _doctor_of(doc)}


# ---------------------------------------------------------------------------
# the revenue card
# ---------------------------------------------------------------------------

@frappe.whitelist()
def revenue(month=None):
	"""The caller's revenue card for one month (`YYYY-MM`, this month if None).

	The figures are the Sales Person Doctor Monthly report's own row for the
	caller and the month (`nhk.api.revenue`): count and amount of each of the
	six kinds, then the total count and amount, paid and unpaid. No commission.
	"""
	sales_person = current_sales_person()
	year, number = parse_month(month)
	# The report gives a chosen Sales Person exactly one row, zeros included.
	(row,) = sales_person_rows(year, number, sales_person)
	return {"month": month_key(year, number),
		**{k: v for k, v in row.items() if k not in ("sales_person", "label")}}


# ---------------------------------------------------------------------------
# the Order Form and Sleep Study Form links
# ---------------------------------------------------------------------------

@frappe.whitelist()
def form_links():
	"""The caller's own Order Form and Sleep Study Form links, for Profile to copy and share.

	Read-only, and it takes no Sales Person, so it can give only the caller's. A
	new link kills the old one, which may already be with patients, so making
	one stays an admin-only desk button (`nhk.api.order_form.new_form_link`).
	Both links are None while the caller has no token yet.
	"""
	return links_of(current_sales_person())


# ---------------------------------------------------------------------------
# Requests to Operations (V3 spec: Requests and Reminders on ERPNext Task)
# ---------------------------------------------------------------------------

TASK = "Task"
#: The desk-editable list of Request kinds (doctype in this app; five seeded once by
#: `nhk.patches.v3_0.seed_request_types`, then owned by the desk).
REQUEST_TYPE = "Request Type"

#: The Task fields this app adds (fixtures `Task-custom_*`). A Task with a
#: Request Type is a Request: it sits in the shared Operations queue. A private
#: one is a Sales Person's own Reminder (ticket 11).
REQUEST_TYPE_FIELD = "custom_request_type"
SALES_ORDER_FIELD = "custom_sales_order"
RAISED_BY = "custom_raised_by_sales_person"
PRIVATE = "custom_private"

#: Task's Data field `subject` holds 140 characters.
MAX_SUBJECT = 140
MAX_NOTES = 2000

#: What the app shows for each Task status. Operations moves a Request from
#: Open to Working (taken) to Completed; ERPNext itself sets Overdue on any open
#: Task whose expected end date has passed, and Pending Review is a desk step
#: between Working and Completed.
STATUS_SHOWN = {
	"Open": "Open",
	"Overdue": "Open",
	"Working": "In Progress",
	"Pending Review": "In Progress",
	"Completed": "Complete",
	"Cancelled": "Cancelled",
}
#: Task statuses past which nothing is left to do.
CLOSED_STATUSES = ("Completed", "Cancelled")



class Move(NamedTuple):
	"""One `set_task_status` move: the status the app then shows, and the Task status written."""

	shown: str
	task_status: str


#: What a Sales Person may ask `set_task_status` for on their Reminders and the Tasks assigned to them.
MOVES = {
	"open": Move("Open", "Open"),
	"in_progress": Move("In Progress", "Working"),
	"complete": Move("Complete", "Completed"),
}
#: The moves offered from each status shown: Open to In Progress or Complete, In Progress back to Open or
#: on to Complete, Complete back to Open (a Reminder only, `_moves`).
MOVES_FROM = {
	"Open": ["in_progress", "complete"],
	"In Progress": ["open", "complete"],
	"Complete": ["open"],
}


@frappe.whitelist()
def request_types():
	"""The Request types the caller can raise, and what each one asks for, in name order."""
	current_sales_person()
	return [
		{"name": t.name, "needs_sales_order": bool(t.needs_sales_order), "needs_date": bool(t.needs_date)}
		for t in frappe.get_all(
			REQUEST_TYPE, fields=["name", "needs_sales_order", "needs_date"], order_by="name")
	]


@frappe.whitelist(methods=["POST"])
def raise_request(request_type, subject, notes=None, sales_order=None, expected_date=None):
	"""Raise a Request for Operations: a Task with a Request Type, raised by the caller, Open.

	A type that needs a Sales Order is refused without one, and any Sales Order
	given must be the caller's own. A type that needs a date (Pickup) is refused
	without the patient's preferred date, which becomes the Task's expected end
	date; a past date is refused. No one is assigned: the Request waits in the
	shared Operations queue until someone takes it. Returns the Request as
	`tasks` lists it.
	"""
	sales_person = current_sales_person()
	kind = frappe.db.get_value(REQUEST_TYPE, cstr(request_type).strip() or None,
		["name", "needs_sales_order", "needs_date"], as_dict=True)
	if not kind:
		frappe.throw(_("Choose a request type."))

	subject = _subject(subject, _("the request"))
	notes = cstr(notes).strip()
	if len(notes) > MAX_NOTES:
		frappe.throw(_("Notes are at most {0} characters.").format(MAX_NOTES))

	sales_order = cstr(sales_order).strip() or None
	if sales_order:
		_own_order(sales_order)
	elif kind.needs_sales_order:
		frappe.throw(_("A {0} request needs the Sales Order it is about.").format(kind.name))

	date = _date_not_past(expected_date, _("preferred date"))
	if kind.needs_date and not date:
		frappe.throw(_("A {0} request needs the patient's preferred date.").format(kind.name))

	task = frappe.get_doc({
		"doctype": TASK,
		"subject": subject,
		"description": _notes_html(notes),
		"status": "Open",
		"exp_end_date": date,
		REQUEST_TYPE_FIELD: kind.name,
		SALES_ORDER_FIELD: sales_order,
		RAISED_BY: sales_person,
	})
	task.insert(ignore_permissions=True)
	return _requests({"name": task.name})[0]


@frappe.whitelist(methods=["POST"])
def add_reminder(subject, due_date, sales_order=None):
	"""Set the caller a private Reminder: a Task with no Request Type, marked private, Open, due on `due_date`.

	It is the caller's alone: never in the Operations queue, on the Sales
	Order's Tasks in the desk, or in anyone else's lists (`nhk.api.request_queue`
	keeps it out of the desk). A Sales Order is optional and must be the
	caller's own; a past due date is refused. Returns the Reminder as `tasks`
	lists it.
	"""
	sales_person = current_sales_person()
	subject = _subject(subject, _("the reminder"))
	date = _date_not_past(due_date, _("due date"))
	if not date:
		frappe.throw(_("Choose the reminder's due date."))
	sales_order = cstr(sales_order).strip() or None
	if sales_order:
		_own_order(sales_order)

	task = frappe.get_doc({
		"doctype": TASK,
		"subject": subject,
		"status": "Open",
		"exp_end_date": date,
		SALES_ORDER_FIELD: sales_order,
		RAISED_BY: sales_person,
		PRIVATE: 1,
	})
	# Inserted as the caller, so they are its owner: the desk's privacy rule reads the owner.
	task.insert(ignore_permissions=True)
	return _reminders(frappe.session.user, {"name": task.name})[0]


@frappe.whitelist(methods=["POST"])
def set_task_status(name, status):
	"""Move one of the caller's Reminders, or a Task assigned to them, to `status`: `open`, `in_progress` or
	`complete` (shown Open, In Progress, Complete).

	Only a move the row's `actions` offers is made; the same status again
	changes nothing. A Reminder can be opened again after Complete. Completing
	an assigned Task closes the assignment (ERPNext's Task does it), and it
	stays in the caller's list as Complete. A Request is Operations' to move,
	and a Task assigned to someone else is not the caller's: both are refused
	(PermissionError). Someone else's Reminder is refused as if it were not
	there. Returns the row as `tasks` lists it.
	"""
	current_sales_person()
	user = frappe.session.user
	key = cstr(status).strip()
	if key not in MOVES:
		frappe.throw(_("Unknown status {0}.").format(key))
	move = MOVES[key]
	task = frappe.db.get_value(TASK, cstr(name), ["name", "owner", PRIVATE, REQUEST_TYPE_FIELD], as_dict=True,
		for_update=True)
	if not task or (task[PRIVATE] and task.owner != user):
		frappe.throw(_("Task {0} not found.").format(name), frappe.DoesNotExistError)

	row = None if task[REQUEST_TYPE_FIELD] else _my_row(task, user)
	if not row:
		frappe.throw(_("{0} is not yours to move.").format(task.name), frappe.PermissionError)
	if row["status"] == move.shown:
		return row
	if key not in row["actions"]:
		frappe.throw(_("{0} is {1} and cannot be moved to {2}.").format(
			task.name, _(row["status"]), _(move.shown)))

	completing = key == "complete"
	doc = frappe.get_doc(TASK, task.name)
	doc.status = move.task_status
	doc.completed_by = user if completing else None
	doc.completed_on = today() if completing else None
	# The caller's right to move it was checked above; the desk's Task rights are not needed.
	doc.save(ignore_permissions=True)
	return _my_row(task, user)


@frappe.whitelist()
def tasks():
	"""The caller's Tasks tab, each row with the status the app shows and the `actions` it may take on it:

	* `requests`: the Requests they raised, newest first (no actions: Operations moves them);
	* `reminders`: their private Reminders, the ones still to do first by due date, then the rest;
	* `assigned`: the Tasks someone assigned to them, newest assignment first, with who assigned each.
	"""
	return {
		"requests": _requests({RAISED_BY: current_sales_person()}),
		"reminders": _reminders(frappe.session.user),
		"assigned": _assigned(frappe.session.user),
	}


def _subject(value, of_what):
	"""A Task subject: required, and at most what Task's `subject` holds."""
	subject = cstr(value).strip()
	if not subject:
		frappe.throw(_("Write a subject for {0}.").format(of_what))
	if len(subject) > MAX_SUBJECT:
		frappe.throw(_("A subject is at most {0} characters.").format(MAX_SUBJECT))
	return subject


def _date_not_past(value, label):
	"""The date in `value`, or None when none was given; a past or unreadable one is refused."""
	value = cstr(value).strip()
	if not value:
		return None
	try:
		date = getdate(value)
	except (ValueError, frappe.ValidationError):
		date = None
	if not date:
		frappe.throw(_("{0} is not a date.").format(value))
	if date < getdate():
		frappe.throw(_("The {0} {1} is already past.").format(label, formatdate(date)))
	return date


def _notes_html(notes):
	"""Plain notes as the Task's Text Editor description: markup kept as text, lines kept."""
	return escape_html(notes).replace("\n", "<br>") if notes else None


def _notes_text(description):
	"""The Task description as plain text, whether `raise_request` or a desk edit wrote it."""
	text = re.sub(r"<br\s*/?>|</p>|</div>", "\n", cstr(description))
	text = html.unescape(re.sub(r"<[^>]*>", "", text))
	return re.sub(r"\n{3,}", "\n\n", text).strip()


def _requests(filters):
	"""Requests (Tasks with a Request Type) matching `filters`, newest first, as the app lists them. Their
	Sales Person cannot move them (Operations does), so `actions` is empty."""
	rows = task_rows({**filters, REQUEST_TYPE_FIELD: ["is", "set"]})
	for row in rows:
		row["actions"] = []
	return rows


def _moves(row, may_reopen):
	"""The `set_task_status` keys a Sales Person may move this row to (`MOVES_FROM`); from Complete only
	when `may_reopen`."""
	if row["status"] == "Complete" and not may_reopen:
		return []
	return list(MOVES_FROM.get(row["status"], []))


def _reminders(user, filters=None):
	"""`user`'s private Reminders matching `filters`: the ones still to do first, soonest due first, then
	the Complete and Cancelled ones, last changed first. Each may be moved to any other status."""
	rows = task_rows({**(filters or {}), PRIVATE: 1, "owner": user})
	for row in rows:
		row["actions"] = _moves(row, may_reopen=True)
	to_do = [r for r in rows if r["task_status"] not in CLOSED_STATUSES]
	done = [r for r in rows if r["task_status"] in CLOSED_STATUSES]
	to_do.sort(key=lambda r: (r["expected_date"] is None, r["expected_date"] or 0, r["name"]))
	done.sort(key=lambda r: r["modified"], reverse=True)
	return to_do + done


def _assigned(user, names=None):
	"""The Tasks someone assigned to `user` (among `names`, when given), newest assignment first.

	An assignment is a ToDo on the Task, whether Operations made it with
	`nhk.api.request_queue.assign_to_sales_person` or the desk's own Assign To.
	A Task is listed while its assignment is open, and stays, Complete, once
	completed (ERPNext closes the assignment then); one whose assignment was
	taken off, or closed without completing it, is no longer theirs. A Complete
	one is not moved again: its assignment is closed. A private Reminder is never listed here.
	"""
	filters = {"allocated_to": user, "reference_type": TASK, "status": ["in", ("Open", "Closed")]}
	if names is not None:
		filters["reference_name"] = ["in", list(names)]
	todos = frappe.get_all(
		"ToDo",
		filters=filters,
		fields=["reference_name", "assigned_by", "status"],
		order_by="creation desc",
		limit=MAX_LIMIT,
		ignore_permissions=True,
	)
	assignment_of = {}
	for t in todos:
		# An open assignment beats a closed one from earlier.
		if t.reference_name not in assignment_of or t.status == "Open":
			assignment_of[t.reference_name] = t
	if not assignment_of:
		return []
	rows = {r["name"]: r for r in task_rows({"name": ["in", list(assignment_of)], PRIVATE: ["!=", 1]})}
	listed = []
	for name, todo in assignment_of.items():
		row = rows.get(name)
		if not row or (todo.status == "Closed" and row["task_status"] != "Completed"):
			continue
		row["assigned_by"] = frappe.utils.get_fullname(todo.assigned_by) if todo.assigned_by else None
		# A Request is Operations' to move, even if one was ever handed to a Sales Person.
		row["actions"] = [] if row["request_type"] else _moves(row, may_reopen=False)
		listed.append(row)
	return listed


def _my_row(task, user):
	"""The Task as `tasks` lists it for `user` when it is theirs to move (their Reminder, or assigned to
	them), else None."""
	rows = _reminders(user, {"name": task.name}) if task[PRIVATE] else _assigned(user, [task.name])
	return rows[0] if rows else None


def task_rows(filters, order_by="creation desc, name desc"):
	"""Tasks matching `filters`, as the app and the Operations queue (`nhk.api.request_queue`) list them.

	`status` is what the app shows (`STATUS_SHOWN`); `task_status` is the Task's own.
	"""
	rows = frappe.get_all(
		TASK,
		filters=filters,
		fields=["name", "subject", "description", "status", "exp_end_date", "creation", "modified",
			REQUEST_TYPE_FIELD, SALES_ORDER_FIELD, RAISED_BY],
		order_by=order_by,
		limit=MAX_LIMIT,
		ignore_permissions=True,
	)
	orders = {r[SALES_ORDER_FIELD] for r in rows if r[SALES_ORDER_FIELD]}
	patients = dict(frappe.get_all(ORDER, filters={"name": ["in", list(orders)]},
		fields=["name", "customer_name"], as_list=True, ignore_permissions=True)) if orders else {}
	return [
		{
			"name": r.name,
			"request_type": r[REQUEST_TYPE_FIELD],
			"subject": r.subject,
			"notes": _notes_text(r.description),
			"sales_order": r[SALES_ORDER_FIELD],
			"customer_name": patients.get(r[SALES_ORDER_FIELD]),
			"expected_date": r.exp_end_date,
			"status": STATUS_SHOWN.get(r.status, r.status),
			"task_status": r.status,
			"raised_by": r[RAISED_BY],
			"creation": r.creation,
			"modified": r.modified,
		}
		for r in rows
	]
