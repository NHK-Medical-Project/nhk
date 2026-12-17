"""The app's notifications page and bell: every alert, kept (V3 ticket 30).

The push sender (`nhk.api.notify`) saves each alert it sends here, once per
recipient, before it pushes: the same recipients, whether they have a phone
or not and whether the push works or not. Each is a Notification Log (type
Alert, so Frappe never emails it) about the alert's record, carrying the
alert's `event` and the exact data the push carries, so the app routes a tap
on it as it routes a tap on the push. Desk users see the same rows in the
desk's bell.

The API gives the caller their own alerts only: Notification Logs with an
`event`. The desk's other notifications (mentions, assignments, the office's
accept/reject alert) have none and are left out. Frappe deletes Notification
Logs after 180 days (Log Settings), and with the record they are about.
"""

import json

import frappe
from frappe import _
from frappe.utils import cint, get_datetime

LOG = "Notification Log"
#: The alert's `event` (`notify._EVENTS`) and its push data, as JSON (custom fields, fixtures).
EVENT_FIELD = "custom_nhk_event"
DATA_FIELD = "custom_nhk_data"

DEFAULT_LIMIT = 20
MAX_LIMIT = 100


def save(user, event, doctype, name, title, body, data):
	"""Keep one alert for `user`: `event` about `doctype` `name`, with the push's `title`, `body` and `data`.
	The caller commits. Returns the notification's id."""
	doc = frappe.get_doc({
		"doctype": LOG,
		"for_user": user,
		"from_user": frappe.session.user,
		"type": "Alert",
		"document_type": doctype,
		"document_name": name,
		"subject": title,
		"email_content": body,
		EVENT_FIELD: event,
		DATA_FIELD: json.dumps(data, ensure_ascii=False, sort_keys=True),
	})
	doc.insert(ignore_permissions=True)
	return doc.name


def sent_since(event, doctype, name, since=None):
	"""Whether `event` about `doctype` `name` has been kept for anyone: ever, or since `since` (a date or
	datetime)."""
	filters = {EVENT_FIELD: event, "document_type": doctype, "document_name": name}
	if since:
		filters["creation"] = (">=", since)
	return bool(frappe.db.exists(LOG, filters))


@frappe.whitelist()
def notifications(start=0, limit=DEFAULT_LIMIT):
	"""One page of the caller's alerts, newest first.

	Each row: `id`, `event`, `title`, `body`, `created` ("YYYY-MM-DD HH:MM:SS",
	server time), `read`, and `data`, the push's data, to route a tap by.
	`next_start` is the `start` of the next page, None on the last.
	"""
	limit = min(max(cint(limit) or DEFAULT_LIMIT, 1), MAX_LIMIT)
	start = max(cint(start), 0)
	rows = frappe.get_all(
		LOG,
		filters=_mine(),
		fields=["name", "creation", "read", EVENT_FIELD, DATA_FIELD],
		order_by="creation desc, name desc",
		start=start,
		limit=limit + 1,
	)
	more = len(rows) > limit
	return {
		"rows": [_row(r) for r in rows[:limit]],
		"next_start": start + limit if more else None,
		"unread_count": _unread(),
	}


@frappe.whitelist()
def unread_count():
	"""How many of the caller's alerts are unread, for the bell."""
	return {"unread_count": _unread()}


@frappe.whitelist(methods=["POST"])
def mark_read(id):
	"""Mark one of the caller's alerts read. Marking it again changes nothing."""
	name = frappe.db.get_value(LOG, {"name": id, **_mine()}, "name") if id else None
	if not name:
		frappe.throw(_("That notification is not one of yours."), frappe.PermissionError)
	frappe.db.set_value(LOG, name, "read", 1, update_modified=False)
	return {"unread_count": _unread()}


@frappe.whitelist(methods=["POST"])
def mark_all_read():
	"""Mark every one of the caller's alerts read. `marked` is how many were unread."""
	names = frappe.get_all(LOG, filters={**_mine(), "read": 0}, pluck="name")
	if names:
		frappe.db.set_value(LOG, {"name": ("in", names)}, "read", 1, update_modified=False)
	return {"marked": len(names), "unread_count": _unread()}


def _mine():
	return {"for_user": frappe.session.user, EVENT_FIELD: ("is", "set")}


def _unread():
	return frappe.db.count(LOG, {**_mine(), "read": 0})


def _row(row):
	try:
		data = json.loads(row[DATA_FIELD] or "{}")
	except ValueError:
		# Only this code writes it; a row edited by hand still lists, with nothing to route by.
		data = {}
	return {
		"id": row.name,
		"event": row[EVENT_FIELD],
		"title": data.get("title", ""),
		"body": data.get("body", ""),
		"created": get_datetime(row.creation).strftime("%Y-%m-%d %H:%M:%S"),
		"read": bool(row.read),
		"data": data,
	}
