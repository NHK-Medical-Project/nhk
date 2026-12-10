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

import re

import frappe
from frappe import _
from frappe.utils import cint, cstr, flt

from nhk.api.order_form import links_of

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

#: The columns of a row in `orders`.
_LIST_FIELDS = """so.name, so.customer, so.customer_name, so.customer_mobile_no, so.order_type, so.status,
	so.docstatus, so.transaction_date, so.delivery_date, so.custom_of_kind, so.custom_of_products,
	so.custom_of_doctor, so.creation, so.modified"""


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


def _scope(sales_person, stage=None, search="", include_cancelled=False):
	"""The `where` clause (and values) for the caller's orders: theirs, in `stage`, matching `search`.

	The Sales Person is always part of it: a stage, a search or a cursor can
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
		matches = ["so.name like %(like)s", "so.customer_name like %(like)s"]
		# `%` and `_` typed into the search are text, not wildcards.
		literal = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
		values["like"] = "%" + literal + "%"
		digits = re.sub(r"\D", "", search)
		if len(digits) >= 4:
			# The last ten digits: a number typed with +91 still matches one stored without it.
			matches.append("replace(replace(so.customer_mobile_no, ' ', ''), '-', '') like %(digits)s")
			values["digits"] = "%" + digits[-10:] + "%"
		clauses.append("(" + " or ".join(matches) + ")")
	return " and ".join(clauses), values


def _stage_counts(sales_person, search="", include_cancelled=False):
	"""[{key, label, count}] for the four stages, in order, under `search`."""
	where, values = _scope(sales_person, None, search, include_cancelled)
	by_status = dict(frappe.db.sql(
		f"select so.status, count(*) from `tabSales Order` so where {where} group by so.status", values))
	return [{"key": key, "label": label, "count": sum(by_status.get(s, 0) for s in statuses)}
		for key, label, statuses in STAGES]


@frappe.whitelist()
def home(search=None, include_cancelled=0):
	"""The stage shortcuts for Home: the four stages and how many of the caller's orders each holds."""
	return {"stages": _stage_counts(current_sales_person(), cstr(search).strip(), _flag(include_cancelled))}


@frappe.whitelist()
def orders(stage=None, search=None, cursor=None, limit=DEFAULT_LIMIT, include_cancelled=0):
	"""One page of the caller's Sales Orders, Draft to Completed, newest first.

	`stage` is a stage key (`STAGES`); without one every stage is listed.
	`search` matches the Sales Order ID, the patient's name or their mobile
	number. Pages are keyed on the creation time and name, not offsets, so an
	order arriving while someone scrolls does not shift the rest. `stages` are
	the four counts under the same search, whatever stage is listed.
	Cancelled orders are left out of the list and the counts unless `include_cancelled` is 1.
	"""
	sales_person = current_sales_person()
	search = cstr(search).strip()
	limit = min(max(cint(limit) or DEFAULT_LIMIT, 1), MAX_LIMIT)

	include_cancelled = _flag(include_cancelled)
	where, values = _scope(sales_person, cstr(stage).strip() or None, search, include_cancelled)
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
	for row in rows:
		row["stage"] = stage_of(row.status)
	last = rows[-1] if rows else None
	return {
		"rows": rows,
		"next_cursor": "%s|%s" % (last.creation, last.name) if more else None,
		"stages": _stage_counts(sales_person, search, include_cancelled),
	}


@frappe.whitelist()
def order(name):
	"""One of the caller's Sales Orders: what the form said, its items (no amounts), what is owed, the PCC
	Remarks and its timeline.

	Read-only: nothing here lets the Sales Person change the order beyond
	`comment` and `set_pcc_remarks`, so it carries no `actions`.
	"""
	_own_order(name)
	doc = frappe.get_doc(ORDER, name)
	return {
		"name": doc.name,
		"customer": doc.customer,
		"customer_name": doc.customer_name,
		"customer_mobile_no": doc.customer_mobile_no,
		"order_type": doc.order_type,
		"status": doc.status,
		"is_draft": doc.docstatus == 0,
		"is_cancelled": doc.docstatus == 2,
		"transaction_date": doc.transaction_date,
		"delivery_date": doc.delivery_date,
		"form": {f.fieldname[len("custom_of_"):]: doc.get(f.fieldname) for f in doc.meta.fields
			if f.fieldname.startswith("custom_of_") and f.fieldtype not in ("Section Break", "Column Break", "Tab Break")},
		"items": [{"item_code": i.item_code, "item_name": i.item_name, "description": i.description, "qty": i.qty}
			for i in doc.items],
		"pcc_remarks": doc.get(PCC_REMARKS) or "",
		"payment": _payment(doc),
		"timeline": _timeline(doc.name),
	}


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
