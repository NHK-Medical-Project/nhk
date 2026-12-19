"""Operations' workspace in the desk: every order stage in one window (V3 ticket 21, the client's item 6).

The "Operations" workspace (fixture) shows one counter per stage in `STAGES`, in the client's order. A
counter opens the Operations Orders report (`nhk.nhk.report.operations_orders`) for its stage, and both
read the stage's rule here, so a counter always says how many rows its report lists. The report has the
columns Operations asked to see up front (Referral ID, Doctor Name, Hospital Name) without changing the
Sales Order list everyone else uses (owner, 2026-12-15: the site's List View Settings stay as they are).

The stages overlap: a billed order waiting for its Technician is also billed but not delivered, and every
billed order is in Total Billed Orders.

A date filter above the counters (V3 ticket 36, owner 18 Dec) narrows every counter, and the report it opens, to
the orders whose order date (`transaction_date`) is in a range: one of `RANGES` (Frappe's quick ranges) or a
custom From-To. With no range every counter is as ticket 21 left it. With one, Billed, no Technician counts the
range instead of its last 30 days; Pickups due stays "due back this month or overdue", within the range.
"""

import datetime
import functools
import re
from collections import namedtuple
from urllib.parse import quote

import frappe
from frappe import _
from frappe.utils import (
	add_days,
	cint,
	cstr,
	get_first_day_of_week,
	get_last_day_of_week,
	get_timespan_date_range,
	getdate,
	today,
)

from nhk.api import ops
from nhk.api.renewal_cancel import CLOSED
from nhk.api.sales_order_lock import assert_operations
from nhk.api.sales_person import STAGES as SALES_PERSON_STAGES
from nhk.nhk.report.sales_person_doctor_monthly.sales_person_doctor_monthly import (
	SLEEP_STUDY_GROUP,
	SLEEP_STUDY_SERVICE_ITEM,
)

#: The report every counter opens.
REPORT = "Operations Orders"


def _sales_person_stage(key):
	return next(statuses for k, _label, statuses in SALES_PERSON_STAGES if k == key)


#: Submitted and not with the patient yet: the Sales Person's Open stage without Submitted to Office, which
#: ends a rental (`renewal_cancel.CLOSED`), and without To Bill, which ERPNext sets on a delivered order.
NOT_DELIVERED = tuple(s for s in _sales_person_stage("open") if s not in CLOSED and s != "To Bill")

#: With the patient, or the Technician's work done: the Sales Person's Active stage without RENEWED, which
#: ends the order it renewed (`renewal_cancel.CLOSED`).
ACTIVE = tuple(s for s in _sales_person_stage("active") if s not in CLOSED)

#: Finished: the Sales Person's Completed stage and every status that ends an order.
FINISHED = tuple(sorted(set(_sales_person_stage("completed")) | set(CLOSED)))

#: A rental before its delivery is given out: booked (Pending), approved, or its device picked.
RENTAL_BEFORE_DELIVERY = ("Pending", "Approved", "Rental Device Assigned")

#: Billed, and no Technician ever put on it, so it is in neither Draft Orders nor NHK Technician (the client,
#: 12 Dec): a Sales or Service order waiting for its first Technician (`ops.FIRST_TECHNICIAN_DUE`), or a rental
#: not yet given out for delivery with no delivery visit that its Technician took or has yet to answer. A
#: rental due back with nobody on its pickup had its Technician; it is under Pickups due.
_NO_TECHNICIAN = f"""({ops.FIRST_TECHNICIAN_DUE} or (so.order_type = 'Rental'
	and so.status in %(rental_before_delivery)s
	and not exists(select 1 from `tabTechnician Visit Entry` d where d.sales_order_id = so.name
		and d.type = 'Delivery' and ifnull(d.technician_response, '') != 'Rejected')))"""

#: How far back Billed, no Technician looks, by the order's transaction date (owner, 2026-12-15): the last this
#: many days, today included. Older orders still waiting are left to the other counters and the Office tab.
NO_TECHNICIAN_DAYS = 30

#: A sleep study by its items, as the revenue report counts one (`order_kinds`): an item in the sleep study
#: item group or under it (`sleep_study_groups`), or the sleep study service item.
#: Written so MariaDB gathers the sleep study orders' names once, before it reads the orders (V3 ticket
#: 39): the lines with the service item through their item code index, the lines in the groups in one pass
#: over the lines (a fifth of all lines are in the group, too many for an index to help). Asked per order
#: instead, as an `exists` or a plain `in`, it read each open order's lines one by one: about 7 times the
#: pages with every date, which live's small buffer pool must fetch from disk.
_SLEEP_STUDY = """so.name in (select sleep.parent from (
	select soi.parent from `tabSales Order Item` soi
		where soi.parenttype = 'Sales Order' and soi.item_code = %(sleep_study_item)s
	union select soi.parent from `tabSales Order Item` soi
		where soi.parenttype = 'Sales Order' and soi.item_group in %(sleep_groups)s) sleep)"""

#: One counter: its key, label and what it holds (translated when sent; `{0}` in a hint is NO_TECHNICIAN_DAYS), its `where` on `tabSales Order` so
#: (a function when it needs today's date), and its report's sort. `undated` is a condition it adds only when no
#: order-date range is chosen, and `dated_hint` its hint when one is.
Stage = namedtuple("Stage", "key label hint where sort undated dated_hint", defaults=(None, None))

#: The counters, in the client's order.
STAGES = (
	Stage("draft", "Draft Orders", "Waiting for Operations to check and bill.",
		"so.docstatus = 0", "so.creation desc"),
	Stage("not_delivered", "Billed, not delivered", "Billed; the product has not reached the patient yet.",
		"so.docstatus = 1 and so.status in %(not_delivered)s", "so.transaction_date desc"),
	Stage("no_technician", "Billed, no Technician",
		"Billed in the last {0} days and waiting for a Technician: in neither Draft Orders nor NHK Technician.",
		f"so.docstatus = 1 and {_NO_TECHNICIAN}", "so.transaction_date desc",
		undated="so.transaction_date >= %(no_technician_since)s",
		dated_hint="Billed in the chosen dates and waiting for a Technician: in neither Draft Orders nor NHK Technician."),
	Stage("active", "Active", "With the patient, or the Technician's work is done.",
		"so.docstatus = 1 and so.status in %(active)s", "so.transaction_date desc"),
	Stage("pickups_due", "Pickups due", "Rentals due back this month or overdue.",
		ops.pickups_due_scope, "so.end_date asc"),
	Stage("sleep_studies", "Sleep Studies", "Billed sleep studies not finished yet.",
		f"so.docstatus = 1 and so.status not in %(finished)s and {_SLEEP_STUDY}", "so.transaction_date desc"),
	Stage("total_billed", "Total Billed Orders", "Every billed order.",
		"so.docstatus = 1", "so.transaction_date desc"),
)


#: The order-date filter's quick ranges, as Frappe's Timespan filter offers them (owner, 18 Dec): key, label. The
#: weeks start on the System Settings' first day of the week, as Frappe's do. "Last N days" ends today.
RANGES = (
	("today", "Today"),
	("yesterday", "Yesterday"),
	("this_week", "This Week"),
	("last_week", "Last Week"),
	("this_month", "This Month"),
	("last_month", "Last Month"),
	("this_quarter", "This Quarter"),
	("last_quarter", "Last Quarter"),
	("this_year", "This Year"),
	("last_year", "Last Year"),
	("last_7_days", "Last 7 Days"),
	("last_30_days", "Last 30 Days"),
	("last_90_days", "Last 90 Days"),
)

#: The filter's other two choices: no range (every order, as ticket 21), and the From-To typed in.
ALL_DATES, CUSTOM = "", "custom"

#: The order-date range asked: its `RANGES` key (or ALL_DATES or CUSTOM) and its first and last day, either of
#: which may be open (None).
OrderDates = namedtuple("OrderDates", "key start end")

_LAST_DAYS = re.compile(r"last_(\d+)_days")


def _quick_range(key):
	"""(first day, last day) of quick range `key`, today's."""
	days = _LAST_DAYS.fullmatch(key)
	if days:
		return getdate(add_days(today(), 1 - int(days.group(1)))), getdate(today())
	if key in ("this_week", "last_week"):
		# Frappe's own weeks, read without its timespan's datetimes.
		day = getdate(today()) if key == "this_week" else getdate(add_days(today(), -7))
		return get_first_day_of_week(day), get_last_day_of_week(day)
	start, end = get_timespan_date_range(key.replace("_", " "))
	return getdate(start), getdate(end)


def _date(value, label):
	"""`value` (a date or `YYYY-MM-DD`) as a date, None if empty; anything else is refused."""
	if not value:
		return None
	if isinstance(value, datetime.date):
		return getdate(value)
	value = cstr(value).strip()
	if not value:
		return None
	try:
		# Checked by shape first: `getdate` reads "October-01" as a date.
		if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
			raise ValueError(value)
		return getdate(value)
	except Exception:
		frappe.throw(_("{0} must be a date like 2026-12-18, not {1}.").format(_(label), value))


def order_dates(date_range=None, from_date=None, to_date=None):
	"""The `OrderDates` asked: a quick range in `RANGES` (its own dates, `from_date` and `to_date` ignored), or
	From and To (inclusive, either may be left open). Nothing asked is ALL_DATES."""
	key = cstr(date_range).strip()
	if key and key != CUSTOM:
		if key not in dict(RANGES):
			frappe.throw(_("There is no date range called {0}.").format(key))
		return OrderDates(key, *_quick_range(key))
	start, end = _date(from_date, "From Date"), _date(to_date, "To Date")
	if start and end and start > end:
		frappe.throw(_("From Date {0} is after To Date {1}.").format(start, end))
	if not (start or end):
		return OrderDates(ALL_DATES, None, None)
	return OrderDates(CUSTOM, start, end)


MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _day(day, with_year):
	# English month names, as the desk's own; translated like any other word.
	return "%d %s%s" % (day.day, _(MONTHS[day.month - 1]), " %d" % day.year if with_year else "")


def describe(dates):
	"""`dates` in words, as the workspace shows them: "Order date: This Week (14 Dec - 20 Dec)"."""
	if dates.key == ALL_DATES:
		return _("Order date: {0}").format(_("All dates"))
	this_year = getdate(today()).year
	with_year = any(d and d.year != this_year for d in (dates.start, dates.end))
	if dates.start and dates.end:
		days = _day(dates.start, with_year) if dates.start == dates.end else "%s - %s" % (
			_day(dates.start, with_year), _day(dates.end, with_year))
	elif dates.start:
		days = _("from {0}").format(_day(dates.start, with_year))
	else:
		days = _("up to {0}").format(_day(dates.end, with_year))
	if dates.key == CUSTOM:
		return _("Order date: {0}").format(days)
	return _("Order date: {0} ({1})").format(_(dict(RANGES)[dates.key]), days)


def _date_where(dates):
	"""The order-date condition for `dates` (empty for ALL_DATES), and its values."""
	clauses, values = [], {}
	if dates.start:
		clauses.append("so.transaction_date >= %(order_from)s")
		values["order_from"] = dates.start
	if dates.end:
		clauses.append("so.transaction_date <= %(order_to)s")
		values["order_to"] = dates.end
	return " and ".join(clauses), values


def sleep_study_groups():
	"""The sleep study item group and every group under it, by name; none when there is no such group."""
	sleep = frappe.db.get_value("Item Group", SLEEP_STUDY_GROUP, ["lft", "rgt"], as_dict=True)
	if not sleep:
		return []
	return frappe.db.sql_list("select name from `tabItem Group` where lft >= %s and lft < %s",
		(sleep.lft, sleep.rgt))


def _values():
	"""The values every stage's `where` may name."""
	return {
		"not_delivered": NOT_DELIVERED,
		"active": ACTIVE,
		"rental_before_delivery": RENTAL_BEFORE_DELIVERY,
		"no_technician_since": add_days(today(), 1 - NO_TECHNICIAN_DAYS),
		"finished": FINISHED,
		"sleep_study_item": SLEEP_STUDY_SERVICE_ITEM,
		# No such group: `in (NULL)`, which no order line is in (an empty list is not SQL).
		"sleep_groups": tuple(sleep_study_groups()) or (None,),
	}


def _scope(stage, values, dates):
	"""(`where`, values) for `stage` within order `dates`, adding to `values` what a built `where` needs."""
	if callable(stage.where):
		where, more = stage.where()
		values = {**values, **more}
	else:
		where, values = stage.where, dict(values)
	date_where, date_values = _date_where(dates)
	if date_where:
		return "%s and %s" % (where, date_where), {**values, **date_values}
	if stage.undated:
		where = "%s and %s" % (where, stage.undated)
	return where, values


def _stage(key):
	"""The stage called `key`; an unknown key is refused."""
	stage = next((s for s in STAGES if s.key == key), None)
	if not stage:
		frappe.throw(_("There is no stage called {0}.").format(key))
	return stage


def route(key, dates=None):
	"""Where a counter takes the desk: the report, filtered to its stage and order `dates`."""
	out = "/app/query-report/%s?stage=%s" % (quote(REPORT), quote(key))
	if dates and dates.key != ALL_DATES:
		out += "&date_range=" + quote(dates.key)
		for field, day in (("from_date", dates.start), ("to_date", dates.end)):
			if day:
				out += "&%s=%s" % (field, day.isoformat())
	return out


def _card(stage, dates):
	"""`stage`'s counter for order `dates` without its count: `key`, `label`, `hint` and the `route` it
	opens."""
	hint = stage.dated_hint if dates.key != ALL_DATES and stage.dated_hint else stage.hint
	return {"key": stage.key, "label": _(stage.label), "hint": _(hint).format(NO_TECHNICIAN_DAYS),
		"route": route(stage.key, dates)}


@frappe.whitelist()
def date_range(date_range=None, from_date=None, to_date=None):
	"""The order-date range asked (see `order_dates`): its `date_range` key, `from_date`, `to_date`
	(`YYYY-MM-DD` or None), `label`, the range in words, and `stages`, every counter's card for it without its
	count (`_card`), in `STAGES`' order, for the block to show while the counts load (V3 ticket 39)."""
	assert_operations()
	dates = order_dates(date_range, from_date, to_date)
	return {"date_range": dates.key, "from_date": dates.start and dates.start.isoformat(),
		"to_date": dates.end and dates.end.isoformat(), "label": describe(dates),
		"stages": [_card(stage, dates) for stage in STAGES]}


#: How long a count is kept (V3 ticket 39, owner 19 Dec): the workspace opens without counting again, and
#: Refresh counts again. So a counter may be up to this many seconds behind its report.
CACHE_SECONDS = 60


def _cache_key(stage, dates):
	"""Where `stage`'s count for order `dates` is kept: by its first and last day, and today, which the
	undated Billed, no Technician and Pickups due count from."""
	return "nhk:operations_desk:count:%s:%s:%s:%s" % (stage.key, dates.start or "", dates.end or "", today())


def _count(stage, values, dates, refresh=False):
	"""How many orders `stage` holds within order `dates`: kept for CACHE_SECONDS, counted again when
	`refresh`. `values` gives `_values()`, asked only when counting."""
	key = _cache_key(stage, dates)
	count = None if refresh else frappe.cache.get_value(key)
	if count is None:
		where, stage_values = _scope(stage, values(), dates)
		count = frappe.db.sql(f"select count(*) from `tabSales Order` so where {where}", stage_values)[0][0]
		frappe.cache.set_value(key, count, expires_in_sec=CACHE_SECONDS)
	return count


@frappe.whitelist()
def counters(date_range=None, from_date=None, to_date=None, stage=None, refresh=None):
	"""Each stage in `STAGES`, in order, or only `stage` when given: its card (`_card`) with its `count`,
	for the orders dated in the range asked (`order_dates`; every order when none is). A count is kept for
	CACHE_SECONDS (`_count`); `refresh` counts again."""
	assert_operations()
	dates = order_dates(date_range, from_date, to_date)
	stages = [_stage(cstr(stage))] if stage else STAGES
	refresh = cint(refresh)
	# Read once per call, and not at all when every count is kept.
	values = functools.cache(_values)
	return [{**_card(s, dates), "count": _count(s, values, dates, refresh)} for s in stages]


#: The report's columns: the order, then the three Operations asked to see up front.
FIELDS = ("name", "customer_name", "customer_mobile_no", "status", "order_type", "end_date", "payment_status",
	"custom_referrer", "custom_referrer_name", "custom_referrer_hospital")

#: The report's own filters: the argument, and the condition it adds.
_NARROWING = (
	("referrer", "so.custom_referrer = %(referrer)s"),
	("doctor_name", "so.custom_referrer_name like %(doctor_name)s"),
	("hospital", "so.custom_referrer_hospital = %(hospital)s"),
	("sales_order", "so.name = %(sales_order)s"),
)


@frappe.whitelist()
def orders(stage, referrer=None, doctor_name=None, hospital=None, sales_order=None, from_date=None, to_date=None):
	"""The orders in one stage, with `FIELDS`, as the stage's counter counts them for the same order dates (From
	and To, inclusive, either may be open; none is every order); narrowed to a Referrer, a doctor's name (any part
	of it), a Hospital or one Sales Order when given."""
	assert_operations()
	stage = _stage(cstr(stage))
	where, values = _scope(stage, _values(), order_dates(CUSTOM, from_date, to_date))
	given = {"referrer": referrer, "doctor_name": doctor_name, "hospital": hospital, "sales_order": sales_order}
	for field, clause in _NARROWING:
		value = cstr(given[field]).strip()
		if value:
			where += " and " + clause
			values[field] = ops.like_pattern(value) if field == "doctor_name" else value
	columns = ", ".join("so.%s" % f for f in FIELDS)
	return frappe.db.sql(
		f"select {columns} from `tabSales Order` so where {where} order by {stage.sort}, so.name desc",
		values, as_dict=True)
