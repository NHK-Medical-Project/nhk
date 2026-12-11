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

import frappe
from frappe import _
from frappe.utils import cint, cstr

ORDER = "Sales Order"

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_COMMENT = 2000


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


@frappe.whitelist()
def order(name):
	"""One of the caller's Sales Orders: what the form said, its items (no amounts), and its timeline."""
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
		"transaction_date": doc.transaction_date,
		"delivery_date": doc.delivery_date,
		"form": {f.fieldname[len("custom_of_"):]: doc.get(f.fieldname) for f in doc.meta.fields
			if f.fieldname.startswith("custom_of_") and f.fieldtype not in ("Section Break", "Column Break", "Tab Break")},
		"items": [{"item_code": i.item_code, "item_name": i.item_name, "description": i.description, "qty": i.qty}
			for i in doc.items],
		"timeline": _timeline(doc.name),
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


def _timeline(name):
	"""Comments and status changes on the order, oldest first."""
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
			if field in ("status", "docstatus"):
				entries.append({"kind": "status", "at": v.creation, "by": frappe.utils.get_fullname(v.owner),
					"field": field, "from": old, "to": new})
	entries.sort(key=lambda e: e["at"])
	return entries
