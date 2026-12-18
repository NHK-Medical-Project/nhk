"""The Technician Planner: patients waiting for a technician, on a map (V3 ticket 34, prototype).

Operations sits in Tamil Nadu and does not know Bangalore. The page `technician-planner` puts a pin on an
OpenStreetMap map for every patient job, so nearby patients can go to the same technician in one trip. Pins and
straight-line km only, never routes (the client, 12 Dec; owner, 18 Dec: OpenStreetMap, not Google).

**Jobs.** One per thing a technician has to go and do, in three kinds: *Technician visit*, *Pickup*, *Service*
(NHK never says "Delivery" on screen, owner 16 Dec). Each job is in one state:

* **waiting** -- nobody has it. The order-level rules are the ones the desk offers a button on:
  * a Sales or Service order in `Order` waiting for its first technician (`ops.FIRST_TECHNICIAN_DUE`, the desk's
    Assign Technician), with no open visit made by hand;
  * a Rental `Approved` with no open visit (the desk's Ready for Delivery, which names the technician);
  * a Rental `Ready for Pickup` with no open Pickup visit (the desk's Assign Pickup).
* **rejected** -- an open visit its technician handed back. Waiting again.
* **assigned** -- an open visit a technician has (Pending or Accepted), not done. Shown muted, with the name.
* **draft** (owner, 18 Dec) -- a draft Sales Order, from the order form, the Sales Person app or the desk, as Draft
  Orders lists it: kind *To plan*. It can go into a trip for planning and km, but it is never assigned: there is
  no order or visit yet.

Also waiting (owner, 18 Dec): an Active rental whose end date is in the chosen dates, with no pickup out -- "Due back
<date>". On live the office types an order and its visit together, so few orders sit Ready for Pickup (3) while
many rentals come due (70 within 3 days on 18 Dec). It is given out as the desk does it: the order's Ready for Pickup
step, then Assign Pickup Technician.

**Dates** (owner, 18 Dec), each with its name in the popup: a new technician visit goes by the order's Start Date,
else its order date; a pickup by its Pickup Date, else its end date (Due back), else its order date; a draft by its
sleep study date, else its requested date (`delivery_date`, which the order form fills), else its order date; an open
visit by its scheduled date, else when it was given out.

Open visits on finished orders (`office.FINISHED_ORDER_STATUSES`) are leftovers, not work, as on the office's
other boards. A Rental still `Pending` is waiting for approval, not a technician, and is not on the map.

**Assigning.** `assign` gives a group of jobs to one technician through the paths the desk already uses, one job
at a time, each committed on its own as if Operations had pressed the button on each order in turn: the fork's
`assign_technician` / `assign_technician_service` / `make_ready_for_delivery`, `pickup.assign_pickup_for_order`,
and `assignment.reassign_visit` for a visit (never `force`: a visit someone has arrived at is moved from the desk).

**Where a patient is** (Lily, 18 Dec), best first, the source shown in the popup:

1. `gps` -- the technician's phone at an earlier visit of the same order, else of the same patient (the latest
   one; arrival or completion point, `Technician Visit Entry.start_/complete_latitude`).
2. `exact` -- the Customer's saved coordinates (244 of 17,275 customers on live).
3. `pluscode` -- a Plus Code in the order's address ("VHJC+W8R, Srinidhi Layout"), decoded here, no lookup.
4. `link` -- a Google Maps link in the order's address or the Customer's GPS Location, followed once to read the
   coordinates it leads to.
5. `address` -- the order's address (`addresses.text_of`, as `addresses.for_order` shows it) looked up on
   OpenStreetMap Nominatim; then, approximate, its locality (`area`), the PIN code (`pincode`), the city (`city`).

Links and addresses are looked up only by "Locate missing", a capped background run at one request a second
(Nominatim's usage policy), never while the page loads. Each one is kept in `Geocode Cache`, found or not, so
nothing is looked up twice. The Customer's own coordinate fields are left alone: `nhk.api.distance` pays
technicians from them.
"""

import hashlib
import json
import re
import time
from collections import namedtuple
from urllib.parse import unquote

import frappe
import requests
from frappe import _
from frappe.utils import add_days, cint, cstr, flt, getdate, now_datetime, today

from nhk.api import addresses, ops
from nhk.api.distance import _is_place, office_location, straight_line_km
from nhk.api.office import FINISHED_ORDER_STATUSES

# ---------------------------------------------------------------------------
# kinds and states
# ---------------------------------------------------------------------------

TECHNICIAN_VISIT, PICKUP, SERVICE, TO_PLAN = "Technician visit", "Pickup", "Service", "To plan"
KINDS = (TECHNICIAN_VISIT, PICKUP, SERVICE, TO_PLAN)

#: The kind of an open visit, by its `type`. A Replacement is a service call at the patient's home.
VISIT_KINDS = {
	"Delivery": TECHNICIAN_VISIT,
	"Technician Assignment For Sales": TECHNICIAN_VISIT,
	"Pickup": PICKUP,
	"Service": SERVICE,
	"Technician Assignment For Service": SERVICE,
	"Replacement": SERVICE,
}

WAITING, REJECTED, ASSIGNED, DRAFT = "waiting", "rejected", "assigned", "draft"

#: How a job is given out, and the existing path that does it (`_ASSIGNERS`). A draft has none.
FIRST_TECHNICIAN, DELIVERY, PICKUP_ORDER, DUE_BACK, REASSIGN = (
	"first_technician", "delivery", "pickup", "due_back", "reassign")

#: The window the page opens on: the last 30 days to 30 days ahead, by the job's date.
DEFAULT_DAYS_BACK, DEFAULT_DAYS_AHEAD = 30, 30


def _require_office():
	"""`share` on Technician Visit Entry: what "the office" means on the desk (`assignment.reassign_visit`).
	NHK Admin and System Manager hold it; a technician does not."""
	frappe.has_permission("Technician Visit Entry", "share", throw=True)


# ---------------------------------------------------------------------------
# the jobs
# ---------------------------------------------------------------------------

_OPEN_VISIT_ON = "exists(select 1 from `tabTechnician Visit Entry` ov where ov.sales_order_id = so.name and ov.status = 'Assigned'{0})"

_ORDER_COLUMNS = """so.name as sales_order, so.order_type, so.status as order_status, so.customer, so.customer_name,
	so.customer_mobile_no as mobile, so.permanent_address_link, so.permanent_address, so.delivery_address,
	so.sales_person, so.custom_of_patient_name, so.custom_of_mobile, so.custom_of_delivery_address,
	so.custom_of_permanent_address, so.custom_of_gps_location, so.custom_of_kind, so.custom_of_test,
	so.custom_of_products"""

#: The date a job goes by, and which date it is (owner, 18 Dec), as SQL: (date, label key).
_NEW_VISIT_DAY = ("coalesce(so.start_date, so.transaction_date)",
				  "if(so.start_date is null, 'order_date', 'start_date')")
_PICKUP_DAY = ("date(coalesce(so.pickup_date, so.end_date, so.transaction_date))",
			   "case when so.pickup_date is not null then 'pickup_date' when so.end_date is not null then 'due_back'"
			   " else 'order_date' end")
_DRAFT_DAY = ("coalesce(so.custom_of_study_date, so.delivery_date, so.transaction_date)",
			  "case when so.custom_of_study_date is not null then 'study_date'"
			  " when so.delivery_date is not null then 'requested_date' else 'order_date' end")
_VISIT_DAY = ("date(coalesce(v.scheduled_datetime, v.creation))",
			  "if(v.scheduled_datetime is null, 'assigned_on', 'scheduled')")

#: What each date label key reads in the popup.
DATE_LABELS = {"start_date": "Start date", "order_date": "Order date", "pickup_date": "Pickup date",
			   "due_back": "Due back", "study_date": "Study date", "requested_date": "Requested date",
			   "scheduled": "Scheduled", "assigned_on": "Assigned on"}

#: A draft is a sleep study when it asks for the study or books an item in the sleep study group, as the
#: Draft Orders block decides (V3 ticket 31).
SLEEP_TEST, SLEEP_GROUP = "Sleep Study Test", "PSG (Sleep Diagnostic Test)"
_DRAFT_IS_SLEEP = """(so.custom_of_test = %(sleep_test)s or exists(select 1 from `tabSales Order Item` i
	where i.parent = so.name and i.item_group like %(sleep_group)s))"""

#: The order-level jobs: (id prefix, how it is assigned, docstatus, where, (date, label)).
_ORDER_JOBS = (
	("order", FIRST_TECHNICIAN, 1, f"{ops.FIRST_TECHNICIAN_DUE} and not {_OPEN_VISIT_ON.format('')}",
	 _NEW_VISIT_DAY),
	("order", DELIVERY, 1, f"so.order_type = 'Rental' and so.status = 'Approved' and not {_OPEN_VISIT_ON.format('')}",
	 _NEW_VISIT_DAY),
	("pickup", PICKUP_ORDER, 1,
	 f"so.order_type = 'Rental' and so.status = 'Ready for Pickup' and not {_OPEN_VISIT_ON.format(' and ov.type = %(pickup)s')}",
	 _PICKUP_DAY),
	# Live, 18 Dec: 3 orders Ready for Pickup, 70 Active rentals due back within 3 days. An Active rental due back
	# in the window, with no pickup out, is an upcoming pickup.
	("pickup", DUE_BACK, 1,
	 f"so.order_type = 'Rental' and so.status = 'Active' and so.end_date is not null and not {_OPEN_VISIT_ON.format(' and ov.type = %(pickup)s')}",
	 ("so.end_date", "'due_back'")),
	# Drafts from the order form, the Sales Person app and the desk, as Draft Orders lists them: to plan only.
	("draft", None, 0, "1 = 1", _DRAFT_DAY),
)


def _window(date_from, date_to):
	return (getdate(date_from or add_days(today(), -DEFAULT_DAYS_BACK)),
			getdate(date_to or add_days(today(), DEFAULT_DAYS_AHEAD)))


def _list(value):
	if not value:
		return []
	if isinstance(value, str):
		value = json.loads(value) if value.strip().startswith("[") else [value]
	return [cstr(v) for v in value if cstr(v)]


def _rows(date_from, date_to, ids=None):
	"""Every job row, from SQL, before kinds, places and filters. `ids` reads just those jobs, at any date."""
	start, end = _window(date_from, date_to)
	orders = sorted({i.split(":", 1)[1] for i in ids or () if i.split(":", 1)[0] in ("order", "pickup", "draft")})
	visits = sorted({i.split(":", 1)[1] for i in ids or () if i.startswith("visit:")})
	values = {"start": start, "end": end, "pickup": "Pickup", "finished": FINISHED_ORDER_STATUSES,
			  "orders": orders or [""], "visits": visits or [""], "sleep_test": SLEEP_TEST,
			  "sleep_group": SLEEP_GROUP + "%"}
	rows = []

	for prefix, assign_by, docstatus, where, (day, label) in _ORDER_JOBS:
		scope = "so.name in %(orders)s" if ids is not None else f"{day} between %(start)s and %(end)s"
		is_sleep = _DRAFT_IS_SLEEP if prefix == "draft" else "0"
		for row in frappe.db.sql(
			f"""select {_ORDER_COLUMNS}, {day} as date, {label} as date_label, {is_sleep} as is_sleep
			from `tabSales Order` so where so.docstatus = {docstatus} and {where} and {scope}""", values, as_dict=True,
		):
			row.update(id="%s:%s" % (prefix, row.sales_order), assign_by=assign_by, visit=None, area=None,
					   visit_type=None, technician_id=None, technician_name=None, technician_response=None,
					   started=False, state=DRAFT if prefix == "draft" else WAITING)
			if ids is None or row.id in ids:
				rows.append(row)

	day, label = _VISIT_DAY
	scope = "v.name in %(visits)s" if ids is not None else f"{day} between %(start)s and %(end)s"
	for row in frappe.db.sql(
		f"""select v.name as visit, v.type as visit_type, v.technician_id, v.technician_name, v.area,
			ifnull(nullif(v.technician_response, ''), 'Pending') as technician_response,
			v.started_at is not null as started, {day} as date, {label} as date_label, so.sales_person,
			so.name as sales_order, so.order_type, so.status as order_status,
			coalesce(so.customer, v.patient_id) as customer, coalesce(so.customer_name, v.patient_name) as customer_name,
			so.customer_mobile_no as mobile, so.permanent_address_link, so.permanent_address, so.delivery_address
		from `tabTechnician Visit Entry` v
		left join `tabSales Order` so on so.name = v.sales_order_id
		where v.status = 'Assigned' and ifnull(so.status, '') not in %(finished)s and {scope}""",
		values, as_dict=True,
	):
		row.update(id="visit:" + row.visit, assign_by=REASSIGN, started=bool(row.started),
				   state=REJECTED if row.technician_response == "Rejected" else ASSIGNED)
		rows.append(row)
	return rows


def _kind(row):
	if row.state == DRAFT:
		return TO_PLAN
	if row.visit_type:
		return VISIT_KINDS.get(row.visit_type, TECHNICIAN_VISIT)
	if row.assign_by in (PICKUP_ORDER, DUE_BACK):
		return PICKUP
	return SERVICE if row.order_type == "Service" else TECHNICIAN_VISIT


def _stage(row):
	"""What the job is waiting for, in Operations' words."""
	name = cstr(row.technician_name).strip() or row.technician_id
	if row.state == DRAFT:
		return _("Draft order: to plan; it can be assigned once it is submitted")
	if row.assign_by == DUE_BACK:
		return _("Due back {0}").format(_short_date(row.date))
	if row.state == WAITING:
		return _("Waiting for a technician")
	if row.state == REJECTED:
		return _("Rejected by {0}").format(name)
	if row.started:
		return _("{0} has arrived").format(name)
	return _("With {0} ({1})").format(name, _(row.technician_response))


def _short_date(day):
	"""3 Dec"""
	day = getdate(day)
	return "%d %s" % (day.day, _(day.strftime("%b")))


def _draft_category(row):
	"""A draft's category, as the Draft Orders block shows it (V3 ticket 31): Sleep Study, else its kind of
	request, else its Order Type with Rental read as Rent and Sales as Purchase, else Other."""
	if cint(row.is_sleep):
		return "Sleep Study"
	if row.custom_of_kind:
		return row.custom_of_kind
	return {"Rental": "Rent", "Sales": "Purchase"}.get(row.order_type) or row.order_type or "Other"


_CUSTOMER_FIELDS = ("name", "customer_name", "mobile_number", "mobile_no", "custom_gps_location",
					"city", "pincode", "deli_city", "deli_pincode", "custom_google_map_latitude",
					"custom_google_map_longitude", "custom_latitude", "custom_longitude", "deli_latitude", "deli_longitude")

#: The Customer's own coordinates, best first: the office's Google Maps pin, then the older fields.
_SAVED_COORDINATES = (("custom_google_map_latitude", "custom_google_map_longitude"),
					  ("custom_latitude", "custom_longitude"), ("deli_latitude", "deli_longitude"))


def _customers(names):
	if not names:
		return {}
	columns = ", ".join("`%s`" % f for f in _CUSTOMER_FIELDS)
	return {c.name: c for c in frappe.db.sql(
		f"select {columns} from `tabCustomer` where name in %(names)s", {"names": sorted(names)}, as_dict=True)}


#: India, roughly: (south, north) latitude and (west, east) longitude. NHK's patients are all in it.
INDIA = ((6.0, 37.5), (68.0, 97.5))


def _in_india(lat, lng):
	return INDIA[0][0] <= lat <= INDIA[0][1] and INDIA[1][0] <= lng <= INDIA[1][1]


def _saved_place(customer):
	"""The Customer's saved coordinates, if they are in India. A pair typed the wrong way round (latitude 77.8,
	longitude 12.7: one real patient) is read the right way round; anything else outside India is ignored."""
	return next(filter(None, (_point(customer.get(lat), customer.get(lng)) for lat, lng in _SAVED_COORDINATES)), None)


def _point(lat, lng):
	"""(lat, lng) if it is in India, the right way round; else None."""
	lat, lng = flt(lat), flt(lng)
	if _in_india(lat, lng):
		return lat, lng
	if _in_india(lng, lat):
		return lng, lat
	return None


def _visit_gps(orders, customers):
	"""The technician's GPS at the latest visit with one: ({order: (lat, lng)}, {customer: (lat, lng)}).
	The completion point first, else the arrival point: both are taken at the patient's home."""
	by_order, by_customer = {}, {}
	if not orders and not customers:
		return by_order, by_customer
	for row in frappe.db.sql(
		"""select v.sales_order_id, coalesce(v.patient_id, so.customer) as customer,
			v.complete_latitude, v.complete_longitude, v.start_latitude, v.start_longitude,
			coalesce(v.completed_at, v.started_at, v.modified) as at
		from `tabTechnician Visit Entry` v left join `tabSales Order` so on so.name = v.sales_order_id
		where (ifnull(v.complete_latitude, 0) != 0 or ifnull(v.start_latitude, 0) != 0)
			and (v.sales_order_id in %(orders)s or v.patient_id in %(customers)s or so.customer in %(customers)s)
		order by at asc, v.creation asc""",
		{"orders": sorted(orders) or [""], "customers": sorted(customers) or [""]}, as_dict=True,
	):
		point = _point(row.complete_latitude, row.complete_longitude) or _point(row.start_latitude, row.start_longitude)
		if point:  # oldest first, so the latest wins
			if row.sales_order_id:
				by_order[row.sales_order_id] = point
			if row.customer:
				by_customer[row.customer] = point
	return by_order, by_customer


def _maps_links(*texts):
	"""Every Google Maps link in `texts`, once each, as `addresses.for_order` cuts them out."""
	found = (m.group(0).rstrip(".,)") for text in texts for m in addresses.MAPS_URL.finditer(cstr(text)))
	return list(dict.fromkeys(found))


def _jobs(date_from=None, date_to=None, kinds=None, area=None, ids=None):
	"""The jobs, each a dict the page draws as it is (see `jobs`)."""
	rows = _rows(date_from, date_to, ids=set(ids) if ids is not None else None)
	customers = _customers({r.customer for r in rows if r.customer})
	gps_by_order, gps_by_customer = _visit_gps({r.sales_order for r in rows if r.sales_order}, set(customers))
	office = office_location()
	kinds = set(_list(kinds)) or set(KINDS)
	needle = cstr(area).strip().lower()

	found = []
	for row in rows:
		customer = customers.get(row.customer) or frappe._dict()
		kind = _kind(row)
		address = addresses.text_of(row, row.area) or next((t for t in (
			addresses._plain(addresses.MAPS_URL.sub("", cstr(row.get(f))))
			for f in ("custom_of_delivery_address", "custom_of_permanent_address")) if t), "")
		if kind not in kinds or (needle and needle not in (address + " " + cstr(row.area)).lower()):
			continue
		info = {"address": address, "pincode": customer.get("pincode") or customer.get("deli_pincode"),
				"city": customer.get("city") or customer.get("deli_city"),
				"links": _maps_links(row.permanent_address, row.get("custom_of_gps_location"), row.get("custom_of_delivery_address"),
									 customer.get("custom_gps_location"))}
		gps = gps_by_order.get(row.sales_order) or gps_by_customer.get(row.customer)
		saved = _saved_place(customer)
		plus = plus_code_in(address, reference=office)
		known = (gps and (*gps, "gps")) or (saved and (*saved, "exact")) or (plus and (*plus, "pluscode")) or None
		found.append({
			"id": row.id, "kind": kind, "state": row.state, "stage": _stage(row), "assign_by": row.assign_by,
			"assignable": not row.started and row.state != DRAFT, "started": row.started,
			"sales_order": row.sales_order, "visit": row.visit, "customer": row.customer,
			# A draft names the patient as the order form was answered (the Draft Orders block does the same); a
			# submitted order by its Customer, which the office has checked.
			"patient_name": cstr((row.state == DRAFT and row.get("custom_of_patient_name")) or row.customer_name
								 or customer.get("customer_name")).strip(),
			"mobile": cstr((row.state == DRAFT and row.get("custom_of_mobile")) or row.mobile
						   or customer.get("mobile_number") or customer.get("mobile_no")).strip(),
			"address": address, "date": str(row.date) if row.date else None,
			"date_label": _(DATE_LABELS.get(row.date_label, "Date")),
			"category": _draft_category(row) if row.state == DRAFT else None,
			"requested": cstr(row.get("custom_of_products")).strip() or None if row.state == DRAFT else None,
			"pcc": row.get("sales_person"),
			"technician_id": row.technician_id, "technician_name": cstr(row.technician_name).strip() or None,
			"technician_response": row.technician_response if row.visit else None,
			"known": known, "candidates": candidates(info),
		})

	_place(found)
	found.sort(key=lambda j: (j["date"] or "", j["id"]))
	return found


def _pickup_reasons():
	from nhk.api.pickup import pickup_reasons

	return pickup_reasons()


@frappe.whitelist()
def jobs(date_from=None, date_to=None, kinds=None, area=None):
	"""Everything the page draws.

	* `jobs`: one per job -- `id` (`order:<SO>`, `pickup:<SO>` or `visit:<visit>`), `kind`, `state`, `stage`,
	  `assign_by`, `assignable`, the order, the patient (`patient_name`, `mobile`, `address`), `date`, the
	  technician on it, and its place: `lat`, `lng`, `precision` (where it came from: gps, exact, pluscode, link,
	  address, area, pincode, city, or None),
	  `approximate`, `needs_lookup`.
	* `technicians`: every technician with an app login, with their last known position.
	* `office`: NHK's office, where every distance is measured from (`distance.office_location`).

	Filters: `date_from`/`date_to` (the last 30 days to 30 ahead by default), `kinds` (a JSON list), `area` (any
	part of the address).
	"""
	_require_office()
	start, end = _window(date_from, date_to)
	office = office_location()
	return {
		"date_from": str(start), "date_to": str(end), "kinds": list(KINDS),
		"jobs": _jobs(start, end, kinds, area),
		"technicians": _technicians(),
		"office": {"lat": office[0], "lng": office[1]} if office else None,
		"locate": _status(),
		"pickup_reasons": _pickup_reasons(),
	}


# ---------------------------------------------------------------------------
# where a patient is: saved coordinates, else OpenStreetMap Nominatim, cached
# ---------------------------------------------------------------------------

CACHE_DOCTYPE = "Geocode Cache"

Candidate = namedtuple("Candidate", "precision query")

#: Precisions known without any lookup: the job never waits for "Locate missing".
KNOWN = ("gps", "exact", "pluscode")

#: Precisions that put the pin near, not at, the patient's door.
APPROXIMATE = ("area", "pincode", "city")

#: An Indian PIN code: six digits, the first not 0, sometimes written "560 037". Not part of a phone number.
_PIN = re.compile(r"(?<!\d)([1-9]\d{2})\s?(\d{3})(?!\d)")

#: City names as patients write them, and the name looked up. The last one in the address wins.
CITY_WORDS = {"bangalore": "Bengaluru", "bengaluru": "Bengaluru", "banglore": "Bengaluru", "hosur": "Hosur",
			  "mysore": "Mysuru", "mysuru": "Mysuru", "tumkur": "Tumakuru", "tumakuru": "Tumakuru",
			  "chennai": "Chennai", "krishnagiri": "Krishnagiri"}
_CITY = re.compile(r"\b(%s)\b" % "|".join(CITY_WORDS), re.I)

#: Words that end an address but are no locality: looked up alone they put the pin in the middle of a state.
REGION_WORDS = {"karnataka", "tamil nadu", "tamilnadu", "andhra pradesh", "kerala", "telangana", "india"}


def _clean(text):
	return re.sub(r"\s+", " ", cstr(text)).strip(" ,.-")


def candidates(info):
	"""What to look up for one patient, best first: the address; its last two parts, and its last part that is
	not a city (the locality), never a state or country and never the PIN code; the PIN code; the city.
	`info`: `address`, `pincode`, `city`."""
	text = addresses.MAPS_URL.sub("", cstr(info.get("address")))
	parts = [p for p in (_clean(p) for p in re.split(r"[\n,|]+", text)) if p]
	bare = [p for p in (_clean(_PIN.sub("", p)) for p in parts) if p]

	pin = re.sub(r"\D", "", cstr(info.get("pincode")))
	if not _PIN.fullmatch(pin):
		found = _PIN.findall(text)
		pin = "".join(found[-1]) if found else ""
	city = _clean(info.get("city"))
	if not city:
		words = _CITY.findall(text)
		city = CITY_WORDS[words[-1].lower()] if words else ""

	out = [Candidate("link", url) for url in info.get("links") or ()]
	if parts:
		out.append(Candidate("address", ", ".join(parts)))
	core = _without_trailing(bare, REGION_WORDS)
	locality = _without_trailing(core, CITY_WORDS)
	if len(core) > 2:
		out.append(Candidate("area", ", ".join(core[-2:])))
	if len(locality) > 1:
		out.append(Candidate("area", locality[-1]))
	if pin:
		out.append(Candidate("pincode", pin))
	if city:
		out.append(Candidate("city", city))

	seen, unique = set(), []
	for c in out:
		if c.query.lower() not in seen:
			seen.add(c.query.lower())
			unique.append(c)
	return unique


def _without_trailing(parts, words):
	parts = list(parts)
	while parts and parts[-1].lower() in words:
		parts.pop()
	return parts


def cache_key(query):
	"""The cache row's name: the query text, case and spacing aside."""
	return hashlib.sha1(_clean(query).lower().encode()).hexdigest()


# -- Plus Codes (Open Location Code) and Maps URLs, read here without any lookup ----------------------------

_OLC = "23456789CFGHJMPQRVWX"
_OLC_PAIRS = (20.0, 1.0, 0.05, 0.0025, 0.000125)
_PLUS = re.compile(r"(?<![0-9A-Z])((?:[%s]{2}){2,4}\+[%s]{2,3})(?![0-9A-Z])" % (_OLC, _OLC), re.I)


def encode_plus_code(lat, lng):
	"""The 10-digit Plus Code of (lat, lng), e.g. "7J4VXX5V+3J"."""
	lat, lng = min(max(flt(lat), -90), 89.9999999) + 90, (flt(lng) + 180) % 360
	digits = ""
	for size in _OLC_PAIRS:
		a, b = int(lat // size), int(lng // size)
		digits += _OLC[a] + _OLC[b]
		lat, lng = lat - a * size, lng - b * size
	return digits[:8] + "+" + digits[8:]


def decode_plus_code(code, reference=None):
	"""The centre (lat, lng) of a Plus Code, or None. A short code ("VHJC+W8R") needs `reference`, a nearby
	(lat, lng): the nearest place with that code is taken, as Google does."""
	code = cstr(code).strip().upper()
	if not _PLUS.fullmatch(code):
		return None
	head, tail = code.split("+")
	padding = 8 - len(head)
	if padding:
		if not reference:
			return None
		head = encode_plus_code(*reference)[:padding] + head
	digits = head + tail
	pairs, grid = digits[:10], digits[10:]
	lat, lng = -90.0, -180.0
	for i in range(0, len(pairs), 2):
		size = _OLC_PAIRS[i // 2]
		lat, lng = lat + _OLC.index(pairs[i]) * size, lng + _OLC.index(pairs[i + 1]) * size
	lat_size = lng_size = _OLC_PAIRS[len(pairs) // 2 - 1]
	for char in grid:
		lat_size, lng_size = lat_size / 5, lng_size / 4
		row, col = divmod(_OLC.index(char), 4)
		lat, lng = lat + row * lat_size, lng + col * lng_size
	lat, lng = lat + lat_size / 2, lng + lng_size / 2
	if padding:
		span = 20.0 ** (2 - padding / 2)
		for axis, ref in ((0, reference[0]), (1, reference[1])):
			value = (lat, lng)[axis]
			if value > ref + span / 2:
				value -= span
			elif value < ref - span / 2:
				value += span
			lat, lng = (value, lng) if axis == 0 else (lat, value)
	return round(lat, 7), round(lng, 7)


def plus_code_in(text, reference=None):
	"""The place of the first Plus Code in `text` that decodes to a place in India, or None."""
	for match in _PLUS.finditer(cstr(text)):
		point = decode_plus_code(match.group(1), reference=reference or office_location())
		if point and _in_india(*point):
			return point
	return None


#: Coordinates in a Google Maps URL, most exact first: the place's own pin, the map's centre, a query.
_URL_POINTS = (re.compile(r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)"), re.compile(r"@(-?\d+\.\d+),(-?\d+\.\d+)"),
			   re.compile(r"(-?\d{1,2}\.\d+),\s*\+?\s*(-?\d{1,3}\.\d+)"))


def coordinates_in_url(url):
	"""(lat, lng) read from a Google Maps URL -- coordinates or a Plus Code in it -- or None."""
	text = unquote(unquote(cstr(url)))
	for pattern in _URL_POINTS:
		match = pattern.search(text)
		if match and _point(match.group(1), match.group(2)):
			return _point(match.group(1), match.group(2))
	return plus_code_in(text)


def _cached(queries):
	"""The cache rows for `queries`, by `cache_key`: two spellings of one text share a row."""
	keys = list({cache_key(q) for q in queries})
	if not keys:
		return {}
	return {r.name: r for r in frappe.get_all(
		CACHE_DOCTYPE, filters={"name": ("in", keys)}, fields=["name", "found", "latitude", "longitude"])}


def _place(jobs):
	"""Set each job's place: saved coordinates, else the best cached candidate. Never calls Nominatim.

	`needs_lookup` is set while a better candidate than the one used has not been looked up yet."""
	cache = _cached({c.query for job in jobs for c in job["candidates"]})
	for job in jobs:
		known, cands = job.pop("known"), job.pop("candidates")
		job["candidates"] = [list(c) for c in cands]
		job.update(lat=None, lng=None, precision=None, approximate=False, needs_lookup=False)
		if known:
			job.update(lat=known[0], lng=known[1], precision=known[2])
			continue
		for c in cands:
			row = cache.get(cache_key(c.query))
			if not row:
				job["needs_lookup"] = True
			elif row.found:
				job.update(lat=flt(row.latitude), lng=flt(row.longitude), precision=c.precision,
						   approximate=c.precision in APPROXIMATE)
				break


NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"

#: Nominatim's usage policy asks every application to identify itself.
USER_AGENT = "NHK Technician Planner (Frappe app nhk; low volume, cached)"

#: At most one request a second (Nominatim's usage policy), with a margin.
SECONDS_BETWEEN_REQUESTS = 1.1

#: A run of "Locate missing" stops after this many requests: about five minutes, never a bulk job.
MAX_LOOKUPS_PER_RUN = 250

#: How far around the office a result is preferred (degrees, about 110 km). A preference, not a limit.
_NEAR_OFFICE = 1.0

#: An answer further than this from the office is another place of the same name: kept as not found.
MAX_KM_FROM_OFFICE = 150


def nominatim_request(candidate):
	"""(url, params, headers) for one lookup. A PIN code and a city are structured queries."""
	params = {"format": "jsonv2", "limit": 1, "countrycodes": "in"}
	field = {"pincode": "postalcode", "city": "city"}.get(candidate.precision, "q")
	params[field] = candidate.query
	office = office_location()
	if office:
		lat, lng = office
		params["viewbox"] = "%s,%s,%s,%s" % (lng - _NEAR_OFFICE, lat + _NEAR_OFFICE, lng + _NEAR_OFFICE, lat - _NEAR_OFFICE)
	return NOMINATIM_URL, params, {"User-Agent": USER_AGENT, "Accept-Language": "en"}


def _call_nominatim(params):
	"""The one place this module reaches Nominatim; tests replace it."""
	url, _params, headers = nominatim_request(Candidate("address", ""))
	response = requests.get(url, params=params, headers=headers, timeout=15)
	response.raise_for_status()
	return response.json()


def _sleep(seconds):
	"""Waiting between requests; tests replace it."""
	time.sleep(seconds)


def _follow_link(url):
	"""Where a Google Maps link leads: the final URL after its redirects, or None. Tests replace it."""
	response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15, allow_redirects=True, stream=True)
	response.close()
	return response.url


def _look_up(candidate):
	"""Look one candidate up once -- Nominatim, or where a Maps link leads -- and keep the answer, found or not.
	Returns the cache row."""
	if candidate.precision == "link":
		final = _follow_link(candidate.query)
		point = coordinates_in_url(final) or coordinates_in_url(candidate.query)
		best = {"lat": point[0], "lon": point[1], "display_name": final} if point else {}
	else:
		_url, params, _headers = nominatim_request(candidate)
		answer = _call_nominatim(params) or []
		best = answer[0] if answer else {}
	office = office_location()
	if best and office and straight_line_km(office, (flt(best.get("lat")), flt(best.get("lon")))) > MAX_KM_FROM_OFFICE:
		best = {**best, "display_name": "%s (%s)" % (best.get("display_name") or "", _("too far from the office")),
				"too_far": True}
	row = frappe.get_doc({
		"doctype": CACHE_DOCTYPE, "query_key": cache_key(candidate.query), "query": candidate.query,
		"match_level": candidate.precision, "found": 1 if best and not best.get("too_far") else 0,
		"latitude": flt(best.get("lat")) if best else None, "longitude": flt(best.get("lon")) if best else None,
		"display_name": cstr(best.get("display_name"))[:1000] or None, "looked_up_at": now_datetime(),
	}).insert(ignore_permissions=True, ignore_if_duplicate=True)
	frappe.db.commit()
	return row


def locate(jobs, max_lookups=MAX_LOOKUPS_PER_RUN, progress=None):
	"""Look up what `jobs` still need, best candidate first, until each is found or out of candidates.

	At most `max_lookups` requests, one every `SECONDS_BETWEEN_REQUESTS`; whatever is cached is never asked
	again. `progress(summary)` is called after each job. Returns the summary: `jobs`, `done`, `located`,
	`lookups`, `stopped_at_cap`, `error`.
	"""
	summary = {"jobs": len(jobs), "done": 0, "located": 0, "lookups": 0, "stopped_at_cap": False, "error": None}
	for job in jobs:
		if job.get("precision") in KNOWN:
			summary["done"] += 1
			continue
		located = False
		for precision, query in job.get("candidates") or ():
			candidate = Candidate(precision, query)
			row = _cached([query]).get(cache_key(query))
			if not row:
				if summary["lookups"] >= max_lookups:
					summary["stopped_at_cap"] = True
					return summary
				if summary["lookups"]:
					_sleep(SECONDS_BETWEEN_REQUESTS)
				summary["lookups"] += 1
				try:
					row = _look_up(candidate)
				except Exception:
					# Not cached: a request that failed is asked again next time. Stop: Nominatim may be
					# refusing us, and hammering it would break its policy.
					frappe.log_error(title="Technician Planner: lookup failed", message=frappe.get_traceback())
					summary["error"] = _("A lookup failed (see the Error Log). Try again later.")
					return summary
			if row.found:
				located = True
				break
		summary["done"] += 1
		summary["located"] += located
		if progress:
			progress(summary)
	return summary


# -- "Locate missing": one background run at a time, its progress in the cache ------------------------------

STATUS_KEY = "nhk:technician_planner:locate"
_JOB_ID = "nhk-technician-planner-locate"

#: A queued or running status older than this is a run that died; another may start.
_STALE_AFTER_SECONDS = 15 * 60


def _status():
	return frappe.cache.get_value(STATUS_KEY) or {"state": "idle"}


def _set_status(**status):
	status["updated_at"] = time.time()
	frappe.cache.set_value(STATUS_KEY, status, expires_in_sec=6 * 3600)
	return status


def _enqueue(**kwargs):
	frappe.enqueue(**kwargs)


@frappe.whitelist()
def locate_missing(date_from=None, date_to=None, kinds=None, area=None):
	"""Queue one background run that looks up the patients the map cannot place yet (the page's filters).
	While one is queued or running, says so instead of queueing another."""
	_require_office()
	status = _status()
	if status.get("state") in ("queued", "running") and time.time() - flt(status.get("updated_at")) < _STALE_AFTER_SECONDS:
		return status
	status = _set_status(state="queued", done=0, jobs=0, located=0, lookups=0, by=frappe.session.user)
	# Time for every request to take its whole timeout, so a slow Nominatim ends the run by the cap, not the clock.
	_enqueue(method="nhk.api.planner.run_locate", queue="long", timeout=MAX_LOOKUPS_PER_RUN * 17, job_id=_JOB_ID,
			 deduplicate=True, filters={"date_from": date_from, "date_to": date_to, "kinds": kinds, "area": area})
	return status


@frappe.whitelist()
def locate_status():
	"""Where the "Locate missing" run is: `state` (idle, queued, running, done, failed) and its counts."""
	_require_office()
	return _status()


def run_locate(filters=None):
	"""The background run behind `locate_missing`: patients with no pin first, then approximate ones."""
	try:
		pending = [j for j in _jobs(**(filters or {})) if j["needs_lookup"]]
		pending.sort(key=lambda j: j["lat"] is not None)
		_set_status(state="running", jobs=len(pending), done=0, located=0, lookups=0)
		summary = locate(pending, progress=lambda s: _set_status(state="running", **s))
		_set_status(state="failed" if summary["error"] else "done", **summary)
	except Exception:
		frappe.log_error(title="Technician Planner: Locate missing failed", message=frappe.get_traceback())
		_set_status(state="failed", error=_("Locate missing stopped with an error; see the Error Log."))
		raise


# ---------------------------------------------------------------------------
# technicians and km
# ---------------------------------------------------------------------------

def _technicians():
	"""Every technician with an enabled app login, with their last known position: the latest point from a
	check-in or a check-out (`Technician Check In`), whichever is later. `lat`/`lng` None when there is none."""
	rows = frappe.db.sql(
		"""select td.name as technician_id, trim(td.name1) as technician_name, td.mobile_number
		from `tabTechnician Details` td join `tabUser` u on u.name = td.user_mail_id and u.enabled = 1
		order by td.name1""", as_dict=True)
	last = {}
	for technician, at, lat, lng in frappe.db.sql(
		"""select technician_id, checked_in_at, latitude, longitude from `tabTechnician Check In`
			where checked_in_at is not null and (ifnull(latitude, 0) != 0 or ifnull(longitude, 0) != 0)
		union all
		select technician_id, closed_at, closed_latitude, closed_longitude from `tabTechnician Check In`
			where closed_at is not null and (ifnull(closed_latitude, 0) != 0 or ifnull(closed_longitude, 0) != 0)"""):
		if _is_place(flt(lat), flt(lng)) and (technician not in last or at > last[technician][0]):
			last[technician] = (at, flt(lat), flt(lng))
	on_duty = set(frappe.get_all("Technician Check In", filters={"kind": "Duty", "closed_at": ("is", "not set")},
								 pluck="technician_id"))
	for row in rows:
		at, lat, lng = last.get(row.technician_id, (None, None, None))
		row.update(at=str(at) if at else None, lat=lat, lng=lng, on_duty=row.technician_id in on_duty)
	return rows


@frappe.whitelist()
def nearest_technicians(lat, lng):
	"""Every technician, nearest first by straight-line km from their last known position to (lat, lng).
	Those with no position come last, by name."""
	_require_office()
	here = (flt(lat), flt(lng))
	rows = _technicians()
	for row in rows:
		row["km"] = round(straight_line_km(here, (row.lat, row.lng)), 1) if row.lat is not None else None
	rows.sort(key=lambda r: (r["km"] is None, r["km"] or 0, (r.technician_name or "").lower()))
	return rows


@frappe.whitelist()
def trip(points):
	"""Straight-line km between consecutive (lat, lng) `points` (a JSON list), and their total."""
	_require_office()
	points = json.loads(points) if isinstance(points, str) else points or []
	legs = [round(straight_line_km(points[i], points[i + 1]), 1) for i in range(len(points) - 1)]
	return {"legs": legs, "total_km": round(sum(legs), 1) if legs else 0}


# ---------------------------------------------------------------------------
# assigning a group, through the desk's own paths
# ---------------------------------------------------------------------------

class NotAssignable(frappe.ValidationError):
	"""The planner's own refusal of one job: expected, not logged."""


def _category(technician_category):
	if not technician_category or not frappe.db.exists("Technician Category", technician_category):
		frappe.throw(_("Pick the technician category. It sets what the technician is paid."), NotAssignable)
	return technician_category


def _first_technician(job, technician, technician_category=None, **_kwargs):
	"""The desk's Assign Technician (`sales_order.js` `assign_technician_prompt`), Sales or Service."""
	from erpnext.selling.doctype.sales_order import sales_order as fork

	from nhk.api.sales_order_lock import assert_operations

	assert_operations()
	assign = fork.assign_technician_service if job["kind"] == SERVICE else fork.assign_technician
	assign(job["sales_order"], technician.name, technician.mobile_number, _category(technician_category),
		   technician.name)
	return _("Technician {0} assigned to {1}.").format(technician.name1 or technician.name, job["sales_order"])


def _delivery(job, technician, technician_category=None, **_kwargs):
	"""The desk's Ready for Delivery on an Approved rental, which names the technician."""
	from erpnext.selling.doctype.sales_order import sales_order as fork

	from nhk.api.sales_order_lock import assert_operations

	assert_operations()
	fork.make_ready_for_delivery(job["sales_order"], technician.name, technician.mobile_number, technician.name,
								 _category(technician_category))
	return _("Technician {0} assigned to {1}.").format(technician.name1 or technician.name, job["sales_order"])


def _pickup(job, technician, pickup_category=None, pickup_date=None, slot=None, pickup_reason=None,
			pickup_remark=None, **_kwargs):
	"""The desk's Assign Pickup (`sales_order.js` `prompt_assign_pickup`). The reason and remark are passed only
	for a rental due back, whose Ready for Pickup step took them: a sleep study's would otherwise be replaced by
	the study's default remark."""
	from nhk.api.pickup import assign_pickup_for_order

	if not pickup_category and not frappe.db.exists("Technician Visit Entry",
													{"sales_order_id": job["sales_order"], "type": "Delivery"}):
		frappe.throw(_("{0} has no first technician visit to take the pickup's category from. Pick a Pickup "
					   "Category: it sets what the technician is paid.").format(job["sales_order"]), NotAssignable)
	result = assign_pickup_for_order(job["sales_order"], technician.name, pickup_date=pickup_date or None,
									 slot=slot or None, technician_category=pickup_category or None,
									 pickup_reason=pickup_reason or None, pickup_remark=pickup_remark or None)
	return _("Pickup {0} assigned to {1}.").format(result["name"], technician.name1 or technician.name)


def _due_back(job, technician, pickup_date=None, pickup_reason=None, pickup_remark=None, **kwargs):
	"""An Active rental due back: the desk's two steps, in one transaction. First the order's Ready for Pickup
	(`pickup.ready_order_for_pickup`, the desk's own dialog: date, reason, remark), then Assign Pickup Technician
	(`pickup.assign_pickup_for_order`), which the desk offers once the order is Ready for Pickup."""
	from nhk.api.pickup import ready_order_for_pickup

	if not pickup_reason:
		frappe.throw(_("Pick the pickup reason: the order's Ready for Pickup step asks for it, as on the desk."),
					 NotAssignable)
	if not pickup_date:
		frappe.throw(_("Pick the pickup date."), NotAssignable)
	remark = pickup_remark or _("Due back {0}; pickup planned on the Technician Planner.").format(
		_short_date(job["date"]))
	ready_order_for_pickup(job["sales_order"], pickup_date, pickup_reason, remark)
	return _pickup(job, technician, pickup_date=pickup_date, pickup_reason=pickup_reason, pickup_remark=remark, **kwargs)


def _reassign(job, technician, **_kwargs):
	"""The desk's Reassign on a visit (`nhk_desk.js`), without `force`."""
	from nhk.api.assignment import reassign_visit

	result = reassign_visit(job["visit"], technician.name)
	if not result["moved"]:
		frappe.throw(_("Visit {0} is already with {1}.").format(job["visit"], technician.name1 or technician.name),
					 NotAssignable)
	return _("Visit {0} moved to {1}.").format(job["visit"], technician.name1 or technician.name)


_ASSIGNERS = {FIRST_TECHNICIAN: _first_technician, DELIVERY: _delivery, PICKUP_ORDER: _pickup, DUE_BACK: _due_back,
			  REASSIGN: _reassign}


@frappe.whitelist()
def assign(job_ids, technician_id, technician_category=None, pickup_category=None, pickup_date=None, slot=None,
		   pickup_reason=None, pickup_remark=None):
	"""Give every job in `job_ids` (a JSON list of `jobs` ids) to one technician, in order.

	Each job goes through its own existing path (`_ASSIGNERS`) and is committed on its own, so one that is
	refused -- no longer waiting, someone already arrived, no category -- leaves the others alone. Each is read
	again just before it is given out: the fork's paths do not check the order's status themselves. Returns
	`results`: `id`, `ok`, `message` for each id, once.
	"""
	_require_office()
	ids = list(dict.fromkeys(_list(job_ids)))
	technician = ops._technician(technician_id)
	technician.mobile_number = frappe.db.get_value("Technician Details", technician.name, "mobile_number")
	options = {"technician_category": technician_category, "pickup_category": pickup_category,
			   "pickup_date": pickup_date, "slot": slot, "pickup_reason": pickup_reason, "pickup_remark": pickup_remark}

	# Each job is its own transaction: a refused one is rolled back alone, and the fork's paths start one with
	# `frappe.db.begin()`, which refuses to run over writes not yet committed.
	frappe.db.commit()
	results = []
	for job_id in ids:
		try:
			job = next(iter(_jobs(ids=[job_id])), None)
			if not job:
				frappe.throw(_("{0} is no longer waiting for a technician.").format(job_id.split(":", 1)[-1]),
							 NotAssignable)
			if job["state"] == DRAFT:
				frappe.throw(_("{0} is a draft order: there is no order or visit to give out yet. Submit it in the desk "
							   "first.").format(job["sales_order"]), NotAssignable)
			if not job["assignable"]:
				frappe.throw(_("{0} has already arrived at {1}. Move it from the desk.").format(
					job["technician_name"] or job["technician_id"], job["visit"]), NotAssignable)
			message = _ASSIGNERS[job["assign_by"]](job, technician, **options)
			frappe.db.commit()
			results.append({"id": job_id, "ok": True, "message": message})
		except Exception as exc:
			frappe.db.rollback()
			if not isinstance(exc, NotAssignable):
				# The fork reports everything as a plain ValidationError, and its own Error Log went with the
				# rollback: keep the trace, and commit it so the next job starts on a clean transaction.
				frappe.log_error(title="Technician Planner: assign failed", message=frappe.get_traceback())
				frappe.db.commit()
			results.append({"id": job_id, "ok": False, "message": frappe.utils.strip_html(cstr(exc)) or _("Not assigned.")})
		finally:
			# The fork's share and throw leave messages for the desk to pop up; the page shows `results`.
			frappe.clear_messages()
	return {"results": results}
