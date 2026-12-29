"""The Sales Person API (`nhk.api.sales_person`), the login behind it and how
`whoami` tells the app a Sales Person has signed in (V3 ticket 02).

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_sales_person.py

Needs the fixtures synced (`NHK Sales` role profile, `NHK Sales Person` role
without desk access) and the order form patches, as `test_order_form` does.
Logins made here are made the way the office makes them, through NHK User, and
everything they create is deleted afterwards.
"""

import contextlib
import inspect
import sys
import uuid

import frappe

from nhk.api.order_form import POSSIBLE_DUPLICATE, TOKEN_FIELD

sys.path.insert(0, __file__.rsplit("/", 1)[0])

# Importing it also captures the order form's mail, as its own tests do.
from test_order_form import _as, _mobile, _sales_users, _submit
from test_ops import _people, office_only, technician_only

SALES_PROFILE = "NHK Sales"
SALES_ROLE = "NHK Sales Person"


def _sales_login(cleanup):
	"""A new Sales Person login, made as the office makes one: an NHK User with
	the `NHK Sales` role profile, submitted. Returns (login, Sales Person)."""
	email = "v3-sales-%s@example.com" % uuid.uuid4().hex[:10]
	nhk_user = frappe.get_doc({
		"doctype": "NHK User",
		"email": email,
		"first_name": "V3 Sales Test",
		"last_name": uuid.uuid4().hex[:6],
		"enabled": 1,
		"send_welcome_email": 0,
		"password": "Nhk-" + uuid.uuid4().hex,
		"role": [{"role_profile": SALES_PROFILE}],
	})
	nhk_user.insert(ignore_permissions=True)
	nhk_user.submit()

	employee = frappe.db.get_value("Employee", {"user_id": email}, "name")
	sales_person = frappe.db.get_value("Sales Person", {"employee": employee}, "name") if employee else None
	# Submitted records cannot be deleted; nothing in NHK User runs on cancel.
	frappe.db.set_value("NHK User", nhk_user.name, "docstatus", 2, update_modified=False)
	# Deleted newest first, so the NHK User goes last. Its `on_trash` deletes the
	# login it made, which fails on links while the Employee still exists; by then
	# the records below are gone and it has nothing left to do.
	cleanup.add("NHK User", nhk_user.name)
	for doctype, name in (
		*(("Contact", c) for c in frappe.get_all("Contact", filters={"user": email}, pluck="name")),
		("User", email),
		("Employee", employee),
		("Sales Person", sales_person),
	):
		if name:
			cleanup.add(doctype, name)
	frappe.db.commit()

	assert employee and sales_person, "NHK User made no Employee or Sales Person for %s" % email
	return email, sales_person


def _sales_logins():
	"""Every login that resolves to exactly one enabled Sales Person."""
	from nhk.api.sales_person import sales_person_of

	return [u for u in frappe.get_all("User", filters={"enabled": 1}, pluck="name") if sales_person_of(u)]


def _no_sales_person(users):
	from nhk.api.sales_person import sales_person_of

	for user in sorted(users):
		if not sales_person_of(user):
			return user
	raise AssertionError("no such login on this site that is not a sales person")


def _endpoints():
	"""Every whitelisted function in the Sales Person API, with arguments to call it."""
	from nhk.api import sales_person

	found = []
	for name, fn in vars(sales_person).items():
		if inspect.isfunction(fn) and fn.__module__ == sales_person.__name__ and fn in frappe.whitelisted:
			params = inspect.signature(fn).parameters.values()
			args = {p.name: "SAL-ORD-NO-SUCH-ORDER" for p in params if p.default is inspect.Parameter.empty}
			found.append((name, fn, args))
	return found


# --------------------------------------------------------------------------
# the login
# --------------------------------------------------------------------------

def test_the_nhk_sales_profile_carries_only_the_sales_person_role_which_opens_no_desk(cleanup):
	roles = [r.role for r in frappe.get_doc("Role Profile", SALES_PROFILE).roles]
	assert roles == [SALES_ROLE], roles
	assert frappe.db.get_value("Role", SALES_ROLE, "desk_access") == 0


def test_a_login_made_through_nhk_user_is_a_website_user_and_a_sales_person(cleanup):
	from nhk.api import ops

	user, sales_person = _sales_login(cleanup)

	# A Website User is what keeps the desk shut: Frappe sends them away from /app.
	assert frappe.db.get_value("User", user, "user_type") == "Website User"
	assert not frappe.get_doc("User", user).has_desk_access()
	assert SALES_ROLE in frappe.get_roles(user), frappe.get_roles(user)
	assert _as(user, ops.whoami) == {
		"is_technician": False, "is_office": False, "technician_id": None,
		"is_sales_person": True, "sales_person": sales_person,
	}


# --------------------------------------------------------------------------
# whoami
# --------------------------------------------------------------------------

def test_whoami_names_the_sales_person_of_a_real_login(cleanup):
	from nhk.api import ops
	from nhk.api.sales_person import current_sales_person

	user = _sales_users(1)[0]
	me = _as(user, ops.whoami)
	assert me["is_sales_person"] is True, me
	assert me["sales_person"] == current_sales_person(user), me


def test_whoami_for_logins_that_are_no_sales_person(cleanup):
	from nhk.api import ops

	for user in (_no_sales_person({technician_only()} | {office_only()} | _people()), "Administrator"):
		me = _as(user, ops.whoami)
		assert me["is_sales_person"] is False and me["sales_person"] is None, (user, me)


def test_whoami_for_sales_persons_who_are_also_office_staff_or_technicians(cleanup):
	"""Every mix the app draws tabs for (app ADR-0006), except the Office tab, which a Sales Person never gets
	(V3 ticket 35). Real logins: on the snapshot every Sales Person with a login is one of these."""
	from nhk.api import ops
	from test_ops import _holders, _technician_logins

	# Lower case, as `test_ops` compares logins.
	sales = {u.lower() for u in _sales_logins()}
	for others, what in ((_holders("NHK Admin"), "office"), (_technician_logins(), "technician")):
		users = sorted(sales & others)
		assert users, "no sales person on this site who is also %s" % what
		me = _as(users[0], ops.whoami)
		assert me["is_sales_person"] is True, (users[0], me)
		if what == "office":
			# A Sales Person (PCC) holding NHK Admin gets no Office tab (V3 ticket 35).
			assert me["is_office"] is False, (users[0], me)
		else:
			assert me["is_technician"] is True, (users[0], me)


def test_the_role_alone_does_not_make_a_sales_person(cleanup):
	from nhk.api import ops, sales_person

	user, name = _sales_login(cleanup)
	frappe.db.set_value("Sales Person", name, "enabled", 0)

	assert SALES_ROLE in frappe.get_roles(user)
	assert _as(user, ops.whoami)["is_sales_person"] is False
	try:
		_as(user, sales_person.my_orders)
	except sales_person.NotASalesPerson:
		return
	raise AssertionError("a disabled sales person's login reached the API")


def test_a_login_with_two_sales_persons_is_neither(cleanup):
	from nhk.api import ops, sales_person

	user, name = _sales_login(cleanup)
	employee = frappe.db.get_value("Sales Person", name, "employee")
	# ERPNext refuses a second Sales Person on one Employee when it validates, but
	# records imported or edited in the database can still pair them, and identity
	# must then fail closed. Skip validation to make that pair.
	twin = frappe.get_doc({"doctype": "Sales Person", "sales_person_name": "V3 twin " + uuid.uuid4().hex[:8],
		"employee": employee, "is_group": 0,
		"parent_sales_person": frappe.db.get_value("Sales Person", name, "parent_sales_person")})
	twin.flags.ignore_validate = True
	twin.insert(ignore_permissions=True)
	# Before the login's own records, which still link to the Employee.
	cleanup.add("Sales Person", twin.name)
	frappe.db.commit()

	me = _as(user, ops.whoami)
	assert me["is_sales_person"] is False and me["sales_person"] is None, me
	try:
		_as(user, sales_person.my_orders)
	except sales_person.NotASalesPerson:
		return
	raise AssertionError("a login with two sales persons reached the API")


# --------------------------------------------------------------------------
# the API refuses everyone else
# --------------------------------------------------------------------------

def test_the_api_has_the_order_endpoints_it_took_from_the_order_form(cleanup):
	from nhk.api import order_form

	assert {"my_orders", "order", "comment"} <= {name for name, _, _ in _endpoints()}
	for name in ("my_orders", "order", "comment", "current_sales_person", "NotASalesPerson"):
		assert not hasattr(order_form, name), "order_form still has %s" % name


def test_every_endpoint_refuses_a_caller_who_is_not_a_sales_person(cleanup):
	from nhk.api.sales_person import NotASalesPerson

	outsider = _no_sales_person({office_only(), technician_only()} | _people())
	for user in ("Guest", "Administrator", outsider):
		for name, fn, args in _endpoints():
			try:
				_as(user, fn, **args)
			except NotASalesPerson:
				continue
			raise AssertionError("%s reached %s" % (user, name))


def test_a_sales_person_sees_and_comments_on_their_own_drafts_only(cleanup):
	from nhk.api import sales_person

	mine, theirs = _sales_users(2)
	name = _submit(cleanup, mine)

	assert name in [o.name for o in _as(mine, sales_person.my_orders, drafts_only=1)]
	assert name not in [o.name for o in _as(theirs, sales_person.my_orders)]

	_as(mine, sales_person.comment, name, "<b>Patient prefers morning</b>")
	last = _as(mine, sales_person.order, name)["timeline"][-1]
	assert last["text"] == "&lt;b&gt;Patient prefers morning&lt;/b&gt;", last

	for fn, args in ((sales_person.order, (name,)), (sales_person.comment, (name, "hello"))):
		try:
			_as(theirs, fn, *args)
		except frappe.PermissionError:
			continue
		raise AssertionError("another sales person reached %s" % fn.__name__)


# --------------------------------------------------------------------------
# My Orders, stage shortcuts and search (V3 ticket 04)
# --------------------------------------------------------------------------

def _order_in(cleanup, user, status, **overrides):
	"""A Sales Order of `user`'s, put in `status` the way the desk would have left it."""
	name = _submit(cleanup, user, **overrides)
	frappe.db.set_value("Sales Order", name, "status", status, update_modified=False)
	return name


def _count(page, stage):
	return next(s["count"] for s in page["stages"] if s["key"] == stage)


def _all_rows(user, **kwargs):
	"""Every row `orders` gives, page by page, and the pages' sizes."""
	from nhk.api import sales_person

	rows, sizes, cursor = [], [], None
	while True:
		page = _as(user, sales_person.orders, cursor=cursor, **kwargs)
		rows += page["rows"]
		sizes.append(len(page["rows"]))
		cursor = page["next_cursor"]
		if not cursor:
			return rows, sizes


def test_every_sales_order_status_is_in_exactly_one_stage(cleanup):
	from nhk.api.sales_person import STAGES, stage_of

	options = [o for o in frappe.get_meta("Sales Order").get_field("status").options.split("\n") if o]
	assert len(options) == 28, options
	placed = [s for _key, _label, statuses in STAGES for s in statuses]
	assert sorted(placed) == sorted(options), (set(placed) ^ set(options), len(placed), len(options))
	assert len(set(placed)) == len(placed), "a status is in two stages"
	assert [key for key, _l, _s in STAGES] == ["draft", "open", "active", "completed"]
	assert [stage_of(s) for s in ("Draft", "Approved", "Active", "Closed")] == ["draft", "open", "active", "completed"]
	assert stage_of("No Such Status") is None


def test_orders_lists_each_stage_and_the_counts_match(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	before = _as(mine, sales_person.home)
	assert [s["key"] for s in before["stages"]] == ["draft", "open", "active", "completed"]

	names = {stage: _order_in(cleanup, mine, status) for stage, status in
		(("draft", "Draft"), ("open", "Approved"), ("active", "Active"), ("completed", "Completed"))}

	after = _as(mine, sales_person.home)
	all_orders = _as(mine, sales_person.orders)
	for stage in names:
		assert _count(after, stage) == _count(before, stage) + 1, (stage, before, after)
		rows, _ = _all_rows(mine, stage=stage)
		assert names[stage] in [r.name for r in rows], stage
		assert {r.stage for r in rows} == {stage}, stage
		assert len(rows) == _count(all_orders, stage), (stage, len(rows), all_orders)
		# Only the other stages' new orders stay out of this one.
		assert not {n for s, n in names.items() if s != stage} & {r.name for r in rows}

	everything, _ = _all_rows(mine)
	assert {r.name for r in everything} >= set(names.values())
	assert len(everything) == sum(s["count"] for s in all_orders["stages"])


def test_orders_come_newest_first_and_page_by_keyset(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	made = [_order_in(cleanup, mine, "Draft") for _i in range(5)]

	rows, sizes = _all_rows(mine, stage="draft", limit=2)
	names = [r.name for r in rows]
	assert len(names) == len(set(names)), "a page repeated an order"
	assert all(size <= 2 for size in sizes) and sizes[0] == 2 and len(sizes) >= 3, sizes
	keys = [(str(r.creation), r.name) for r in rows]
	assert keys == sorted(keys, reverse=True), "not newest first"
	assert set(made) <= set(names)
	# An order created mid-scroll does not shift the next page.
	first = _as(mine, sales_person.orders, stage="draft", limit=2)
	newer = _order_in(cleanup, mine, "Draft")
	second = _as(mine, sales_person.orders, stage="draft", limit=2, cursor=first["next_cursor"])
	assert newer not in [r.name for r in second["rows"]]
	assert not {r.name for r in first["rows"]} & {r.name for r in second["rows"]}

	try:
		_as(mine, sales_person.orders, cursor="garbage")
	except frappe.ValidationError:
		return
	raise AssertionError("a bad cursor was accepted")


def test_search_finds_my_orders_by_patient_name_mobile_and_id(cleanup):
	from nhk.api import sales_person
	from test_order_form import _mobile

	mine = _sales_users(1)[0]
	tag = uuid.uuid4().hex[:8]
	mobile = _mobile()
	name = _order_in(cleanup, mine, "Approved", patient_name="Searchable " + tag, mobile=mobile)
	other = _order_in(cleanup, mine, "Active", patient_name="Someone Else", mobile=_mobile())

	def found(text, **kw):
		return [r.name for r in _as(mine, sales_person.orders, search=text, **kw)["rows"]]

	assert found("searchable " + tag) == [name]
	assert found(mobile) == [name]
	assert found("+91 " + mobile) == [name]
	assert found(name) == [name]
	assert found(name, stage="open") == [name] and found(name, stage="active") == []
	assert other not in found("Searchable")
	assert found("%") == [] and found("_") == []
	# Counts follow the search, whichever stage is listed.
	page = _as(mine, sales_person.orders, search=mobile, stage="active")
	assert page["rows"] == [] and _count(page, "open") == 1 and _count(page, "active") == 0, page["stages"]
	assert _count(_as(mine, sales_person.home, search=mobile), "open") == 1


def test_another_sales_persons_orders_never_appear_in_list_counts_or_search(cleanup):
	from nhk.api import sales_person
	from test_order_form import _a_day_ago, _mobile

	mine, theirs = _sales_users(2)
	tag = uuid.uuid4().hex[:8]
	mobile = _mobile()
	before = {u: _as(u, sales_person.home) for u in (mine, theirs)}
	secrets = []
	for status in ("Draft", "Approved", "Active", "Completed"):
		secrets.append(_order_in(cleanup, theirs, status, patient_name="Theirs " + tag, mobile=mobile))
		_a_day_ago(secrets[-1])  # the form takes one submission a day per mobile and link

	after_mine = _as(mine, sales_person.home)
	assert after_mine == before[mine], (before[mine], after_mine)
	assert [_count(_as(theirs, sales_person.home), s) for s in ("draft", "open", "active", "completed")] == [
		_count(before[theirs], s) + 1 for s in ("draft", "open", "active", "completed")]

	for text in ("Theirs " + tag, mobile, secrets[0], ""):
		for stage in (None, "draft", "open", "active", "completed"):
			page = _as(mine, sales_person.orders, search=text, stage=stage, limit=200)
			assert not set(secrets) & {r.name for r in page["rows"]}, (text, stage)
		assert _as(mine, sales_person.home, search=text)["stages"] != [], text
	assert all(s["count"] == 0 for s in _as(mine, sales_person.home, search=mobile)["stages"])
	# A cursor pointing into their orders gives nothing of theirs either.
	row = frappe.db.get_value("Sales Order", secrets[0], ["creation", "name"], as_dict=True)
	page = _as(mine, sales_person.orders, cursor="%s|%s" % (row.creation, row.name), limit=200)
	assert not set(secrets) & {r.name for r in page["rows"]}
	owners = {frappe.db.get_value("Sales Order", r.name, "sales_person") for r in page["rows"]}
	assert owners <= {sales_person.current_sales_person(mine)}, owners


def test_cancelled_orders_are_not_listed_or_counted_and_a_bad_stage_is_refused(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	before = _as(mine, sales_person.home)
	name = _order_in(cleanup, mine, "Cancelled")
	frappe.db.set_value("Sales Order", name, "docstatus", 2, update_modified=False)

	assert _as(mine, sales_person.home) == before
	assert name not in [r.name for r in _all_rows(mine, stage="completed")[0]]
	assert name not in [r.name for r in _all_rows(mine)[0]]
	try:
		_as(mine, sales_person.orders, stage="nonsense")
	except frappe.ValidationError:
		return
	raise AssertionError("an unknown stage was accepted")


def test_include_cancelled_adds_them_to_list_counts_and_search_and_only_the_callers(cleanup):
	from nhk.api import sales_person
	from test_order_form import _mobile

	mine, theirs = _sales_users(2)
	mobile = _mobile()
	before = _as(mine, sales_person.home)
	before_with = _as(mine, sales_person.home, include_cancelled=1)
	mine_cancelled = _order_in(cleanup, mine, "Cancelled", patient_name="Cancelled Mine", mobile=mobile)
	theirs_cancelled = _order_in(cleanup, theirs, "Cancelled", patient_name="Cancelled Theirs", mobile=mobile)
	for name in (mine_cancelled, theirs_cancelled):
		frappe.db.set_value("Sales Order", name, "docstatus", 2, update_modified=False)

	# Off by default: lists and counts are as they were, and an explicit 0 is the same.
	assert _as(mine, sales_person.home) == before
	assert _as(mine, sales_person.home, include_cancelled=0) == before
	assert _as(mine, sales_person.home, include_cancelled="false") == before
	assert _count(_as(mine, sales_person.home, include_cancelled="true"), "completed") == _count(before_with, "completed") + 1
	assert _as(mine, sales_person.orders, search=mobile)["rows"] == []

	# On: the cancelled order is in the Completed stage, its count and the search.
	home = _as(mine, sales_person.home, include_cancelled=1)
	assert _count(home, "completed") == _count(before_with, "completed") + 1, (before_with, home)
	assert [_count(home, s) for s in ("draft", "open", "active")] == [_count(before_with, s) for s in ("draft", "open", "active")]
	rows, _ = _all_rows(mine, stage="completed", include_cancelled=1)
	assert mine_cancelled in [r.name for r in rows]
	orders_with = _as(mine, sales_person.orders, include_cancelled=1)
	assert len(rows) == _count(orders_with, "completed")
	assert [r.name for r in _all_rows(mine, search=mobile, include_cancelled=1)[0]] == [mine_cancelled]
	assert [r.docstatus for r in _all_rows(mine, search=mobile, include_cancelled=1)[0]] == [2]
	page = _as(mine, sales_person.orders, search=mobile, include_cancelled=1)
	assert _count(page, "completed") == 1
	# Never the other Sales Person's.
	everything = {r.name for r in _all_rows(mine, include_cancelled=1)[0]}
	assert theirs_cancelled not in everything


# --------------------------------------------------------------------------
# order details and PCC Remarks (V3 ticket 05)
# --------------------------------------------------------------------------

PCC = "custom_pcc_remarks"


def _versions_of(cleanup, name):
	"""The Version rows on the order, oldest first; the clean-up deletes them."""
	rows = frappe.get_all("Version", filters={"ref_doctype": "Sales Order", "docname": name},
		fields=["name", "data", "owner"], order_by="creation asc")
	for row in rows:
		if ("Version", row.name) not in cleanup._records:
			cleanup.add("Version", row.name)
	return rows


def _submitted(cleanup, name):
	"""Mark the test's draft submitted, as the office would leave it. The clean-up makes it a draft again
	first, since a submitted order cannot be deleted."""
	cleanup.restore("Sales Order", name, "docstatus")
	frappe.db.set_value("Sales Order", name, "docstatus", 1, update_modified=False)


def _pcc_changes(cleanup, name):
	"""[(old, new)] for every PCC Remarks change in the order's version log."""
	return [(old, new) for v in _versions_of(cleanup, name)
		for field, old, new in (frappe.parse_json(v.data) or {}).get("changed", []) if field == PCC]


def test_pcc_remarks_is_a_change_tracked_field_on_the_sales_order_editable_after_submit(cleanup):
	assert frappe.get_meta("Sales Order").track_changes
	field = frappe.get_meta("Sales Order").get_field(PCC)
	assert field, "no %s on Sales Order: migrate the fixture" % PCC
	assert field.label == "PCC Remarks", field.label
	# Text Editor and Code fields are left out of the version log by Frappe.
	assert field.fieldtype in ("Small Text", "Text", "Long Text"), field.fieldtype
	assert field.allow_on_submit, "Operations must be able to edit it on a submitted order"
	assert not field.read_only and not field.hidden
	assert not field.no_copy, "copies of the order (Duplicate) must keep the remarks"
	assert frappe.db.exists("Custom Field", "Sales Order-" + PCC)


def test_a_sales_person_sets_pcc_remarks_and_the_old_text_stays_in_the_version_log(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	name = _submit(cleanup, mine)

	first = _as(mine, sales_person.set_pcc_remarks, name, "  Patient wants delivery after 5 pm  ")
	assert first["pcc_remarks"] == "Patient wants delivery after 5 pm", first
	assert frappe.db.get_value("Sales Order", name, PCC) == "Patient wants delivery after 5 pm"

	_as(mine, sales_person.set_pcc_remarks, name, "Delivery after 6 pm; call the son first")
	assert frappe.db.get_value("Sales Order", name, PCC) == "Delivery after 6 pm; call the son first"
	assert _pcc_changes(cleanup, name) == [
		(None, "Patient wants delivery after 5 pm"),
		("Patient wants delivery after 5 pm", "Delivery after 6 pm; call the son first"),
	], _pcc_changes(cleanup, name)
	assert {v.owner for v in _versions_of(cleanup, name)} == {mine}
	# Desk users see who changed it and when.
	assert frappe.db.get_value("Sales Order", name, "modified_by") == mine

	# The same text again changes nothing and adds no version.
	again = _as(mine, sales_person.set_pcc_remarks, name, "Delivery after 6 pm; call the son first")
	assert again["changed"] is False, again
	assert len(_pcc_changes(cleanup, name)) == 2

	# Markup is cleaned as a desk save would clean it.
	_as(mine, sales_person.set_pcc_remarks, name, "<script>alert(1)</script>Call the son first")
	stored = frappe.db.get_value("Sales Order", name, PCC)
	assert "<script" not in stored and "Call the son first" in stored, stored
	_as(mine, sales_person.set_pcc_remarks, name, "Delivery after 6 pm; call the son first")
	assert len(_pcc_changes(cleanup, name)) == 4

	# Clearing them is an edit too.
	_as(mine, sales_person.set_pcc_remarks, name, "")
	assert not frappe.db.get_value("Sales Order", name, PCC), frappe.db.get_value("Sales Order", name, PCC)
	assert len(_pcc_changes(cleanup, name)) == 5


def test_pcc_remarks_on_a_submitted_order_and_too_long_remarks_are_refused(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	name = _order_in(cleanup, mine, "Active")
	_submitted(cleanup, name)

	_as(mine, sales_person.set_pcc_remarks, name, "Pickup on Sunday morning only")
	assert frappe.db.get_value("Sales Order", name, PCC) == "Pickup on Sunday morning only"
	assert frappe.db.get_value("Sales Order", name, ["status", "docstatus"]) == ("Active", 1)

	try:
		_as(mine, sales_person.set_pcc_remarks, name, "x" * (sales_person.MAX_PCC_REMARKS + 1))
	except frappe.ValidationError:
		pass
	else:
		raise AssertionError("over-long PCC Remarks were taken")
	assert frappe.db.get_value("Sales Order", name, PCC) == "Pickup on Sunday morning only"
	_versions_of(cleanup, name)


def test_pcc_remarks_are_refused_on_another_sales_persons_order(cleanup):
	from nhk.api import sales_person

	mine, theirs = _sales_users(2)
	name = _submit(cleanup, mine)
	try:
		_as(theirs, sales_person.set_pcc_remarks, name, "Not my patient")
	except frappe.PermissionError:
		pass
	else:
		raise AssertionError("another sales person set PCC Remarks")
	assert not frappe.db.get_value("Sales Order", name, PCC), frappe.db.get_value("Sales Order", name, PCC)
	assert _pcc_changes(cleanup, name) == [], _pcc_changes(cleanup, name)


def test_pcc_remarks_carry_over_when_an_order_is_copied(cleanup):
	"""The patient's requirements go with every copy of the order (owner, 2026-12-10).

	A desk Duplicate copies all but the `no_copy` fields; `ignore_no_copy=False`
	is that rule on the server. A renewal (`create_renewal_order` in the fork,
	plain `frappe.copy_doc`) and a desk Amend copy `no_copy` fields too, so they
	kept the remarks already; the plain copy stays here as a guard.
	"""
	from nhk.api import sales_person

	remarks = "Oxygen at night only; call the daughter"
	mine = _sales_users(1)[0]
	name = _submit(cleanup, mine)
	_as(mine, sales_person.set_pcc_remarks, name, remarks)
	_versions_of(cleanup, name)
	order = frappe.get_doc("Sales Order", name)

	duplicate = frappe.copy_doc(order, ignore_no_copy=False)
	assert duplicate.get(PCC) == remarks, duplicate.get(PCC)
	renewal = frappe.copy_doc(order)
	assert renewal.get(PCC) == remarks, renewal.get(PCC)


def test_operations_edit_pcc_remarks_in_the_desk_and_the_old_text_is_versioned(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	name = _submit(cleanup, mine)
	_as(mine, sales_person.set_pcc_remarks, name, "Needs a wheelchair at delivery")

	def desk_edit():
		doc = frappe.get_doc("Sales Order", name)
		# A form's draft cannot be saved in the desk until the office links the Referrer.
		doc.custom_referrer = frappe.get_all("Referrer", limit=1, pluck="name")[0]
		doc.set(PCC, "Needs a wheelchair at delivery (arranged)")
		doc.save()

	_as(office_only(), desk_edit)
	assert _pcc_changes(cleanup, name)[-1] == (
		"Needs a wheelchair at delivery", "Needs a wheelchair at delivery (arranged)")


def test_order_details_show_pcc_remarks_payment_and_history(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	name = _submit(cleanup, mine, patient_name="Details Test Patient")
	_as(mine, sales_person.comment, name, "Called the patient")
	_as(mine, sales_person.set_pcc_remarks, name, "First note")
	_as(mine, sales_person.set_pcc_remarks, name, "Second note")

	details = _as(mine, sales_person.order, name)
	assert details["pcc_remarks"] == "Second note", details
	assert details["customer_name"] == "Details Test Patient", details
	# A form's draft is in status Pending until the office submits it.
	assert details["is_draft"] is True and details["status"] == "Pending", details
	assert details["order_type"] and details["transaction_date"], details
	assert details["items"] and details["items"][0]["qty"], details["items"]
	assert details["form"]["patient_name"] == "Details Test Patient", details["form"]
	# A draft is not billed yet: no payment status until the office submits it.
	assert details["payment"] is None, details["payment"]
	# Nothing here offers the Sales Person a way to change the order.
	assert "actions" not in details

	kinds = [(e["kind"], e.get("text") or e.get("to")) for e in details["timeline"]]
	assert ("comment", "Called the patient") in kinds, kinds
	remarks = [e for e in details["timeline"] if e["kind"] == "pcc_remarks"]
	assert [(e["from"], e["to"]) for e in remarks] == [(None, "First note"), ("First note", "Second note")], remarks
	assert all(e["by"] for e in remarks)
	assert [e["at"] for e in details["timeline"]] == sorted(e["at"] for e in details["timeline"])
	_versions_of(cleanup, name)


def test_order_details_give_the_payment_status_of_a_submitted_order(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	name = _order_in(cleanup, mine, "Active")
	_submitted(cleanup, name)
	frappe.db.set_value("Sales Order", name, {"rounded_total": 1500, "grand_total": 1500, "security_deposit": "0"},
		update_modified=False)

	payment = _as(mine, sales_person.order, name)["payment"]
	assert payment == {
		"status": "Pending", "total": 1500, "paid": 0, "unpaid": 1500, "rental_status": "Unpaid",
		"deposit": 0, "deposit_paid": 0, "deposit_unpaid": 0, "deposit_status": "Not Applicable",
	}, payment

	# A payment the office has recorded against the order (draft or submitted counts, as in the desk).
	entry = "TEST-PE-" + uuid.uuid4().hex[:10]
	frappe.db.sql("""insert into `tabPayment Entry` (name, sales_order_id, paid_amount, docstatus, creation,
		modified, owner, modified_by) values (%s, %s, 1500, 0, now(), now(), 'Administrator', 'Administrator')""",
		(entry, name))
	cleanup.add_row("Payment Entry", entry)

	payment = _as(mine, sales_person.order, name)["payment"]
	assert (payment["status"], payment["paid"], payment["unpaid"], payment["rental_status"]) == (
		"Paid", 1500, 0, "Fully Paid"), payment


def test_order_details_of_a_cancelled_order_say_so_and_give_no_payment(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	name = _order_in(cleanup, mine, "Cancelled")
	frappe.db.set_value("Sales Order", name, "docstatus", 2, update_modified=False)

	details = _as(mine, sales_person.order, name)
	assert (details["is_cancelled"], details["is_draft"], details["payment"]) == (True, False, None), details

	draft = _as(mine, sales_person.order, _submit(cleanup, mine))
	assert draft["is_cancelled"] is False, draft


# --------------------------------------------------------------------------
# the Order Form and Sleep Study Form links (V3 ticket 07)
# --------------------------------------------------------------------------


def test_form_links_give_a_sales_person_their_own_two_links_and_not_anothers(cleanup):
	from nhk.api import order_form, sales_person

	mine, theirs = _sales_users(2)
	my_sp, their_sp = (sales_person.current_sales_person(u) for u in (mine, theirs))
	my_token = frappe.db.get_value("Sales Person", my_sp, TOKEN_FIELD)
	assert my_token, "%s has no order form token: run the patch" % my_sp

	links = _as(mine, sales_person.form_links)
	# The very links the office copies from the desk's Order Form buttons.
	assert links == {
		"order_form": order_form.form_link(my_sp),
		"sleep_study_form": order_form.form_link(my_sp, form=order_form.SLEEP_STUDY_FORM),
	}, links
	assert links["order_form"].endswith("/order-form?token=" + my_token), links
	assert links["sleep_study_form"].endswith("/order-form?token=%s&form=sleep-study" % my_token), links

	theirs_links = _as(theirs, sales_person.form_links)
	assert theirs_links["order_form"] == order_form.form_link(their_sp), theirs_links
	assert my_token not in str(theirs_links), theirs_links
	# Nothing to ask for: the caller's own links are the only ones it can give.
	assert not inspect.signature(sales_person.form_links).parameters


def test_form_links_never_make_or_replace_a_token(cleanup):
	from nhk.api import sales_person

	user = _sales_users(1)[0]
	sp = sales_person.current_sales_person(user)
	token = frappe.db.get_value("Sales Person", sp, TOKEN_FIELD)
	_as(user, sales_person.form_links)
	_as(user, sales_person.form_links)
	assert frappe.db.get_value("Sales Person", sp, TOKEN_FIELD) == token

	# A Sales Person without a token has no links yet; reading does not make one.
	cleanup.restore("Sales Person", sp, TOKEN_FIELD)
	frappe.db.set_value("Sales Person", sp, TOKEN_FIELD, None, update_modified=False)
	assert _as(user, sales_person.form_links) == {"order_form": None, "sleep_study_form": None}
	assert not frappe.db.get_value("Sales Person", sp, TOKEN_FIELD)


def test_a_sales_person_cannot_make_a_new_link_and_an_admin_can(cleanup):
	from nhk.api import order_form, sales_person

	# Made as V3 makes Sales Person logins: most of the snapshot's older ones
	# are office staff holding NHK Admin, who may make new links as admins.
	user, sp = _sales_login(cleanup)
	token = frappe.db.get_value("Sales Person", sp, TOKEN_FIELD)
	assert token, "a new Sales Person got no token"

	for fn in (order_form.new_form_link, order_form.form_link):
		try:
			_as(user, fn, sp)
		except frappe.PermissionError:
			continue
		raise AssertionError("a Sales Person reached %s" % fn.__name__)
	assert frappe.db.get_value("Sales Person", sp, TOKEN_FIELD) == token
	# No endpoint makes or replaces a link (`new_order_from` makes an order, V3 ticket 19).
	assert not [n for n, fn, _ in _endpoints() if ("new" in n and "link" in n) or "regenerat" in n], _endpoints()

	since = frappe.utils.now_datetime()
	admin = office_only()
	new = _as(admin, order_form.new_form_link, sp)
	for name in frappe.get_all("Comment", filters={"reference_doctype": "Sales Person", "reference_name": sp,
			"creation": (">=", since)}, pluck="name"):
		cleanup.add("Comment", name)
	fresh = frappe.db.get_value("Sales Person", sp, TOKEN_FIELD)
	assert fresh != token and new.endswith("token=" + fresh), new
	assert _as(user, sales_person.form_links)["order_form"] == new


# --------------------------------------------------------------------------
# the Technician on an order, and their number (V3 ticket 17)
# --------------------------------------------------------------------------

def _visit_on(cleanup, order, technician, user, type_, status="Assigned", response="Accepted", minutes_ago=0):
	"""A visit on `order` by `technician`, created `minutes_ago`, so the newest-first order is certain."""
	from test_staff_api import _visit

	name = _visit(cleanup, technician=technician, user=user, status=status, type_=type_, response=response,
		sales_order=order)
	frappe.db.set_value("Technician Visit Entry", name, "creation",
		frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-minutes_ago), update_modified=False)
	return name


def _expected_visit(technician_id, type_, status):
	"""What the API should say about a visit by `technician_id`, read from the Technician's own record."""
	name, mobile = frappe.db.get_value("Technician Details", technician_id, ["name1", "mobile_number"])
	assert mobile, "the fixture technician %s has no mobile number" % technician_id
	return {"type": type_, "status": status, "technician_name": name.strip(), "technician_mobile_no": mobile}


def test_my_orders_and_the_details_name_each_visits_technician_and_number_done_visits_included(cleanup):
	from test_staff_api import OTHER_TECH, OTHER_USER, PILOT_TECH, PILOT_USER

	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	name = _order_in(cleanup, mine, "Active")
	# Delivered an hour ago, the Pickup given out since, a Service visit the technician handed back and a
	# Replacement called off (closed unpaid, as `nhk.api.replacement.cancel_replacement` leaves it).
	_visit_on(cleanup, name, PILOT_TECH, PILOT_USER, "Delivery", status="Delivered", minutes_ago=60)
	_visit_on(cleanup, name, OTHER_TECH, OTHER_USER, "Pickup", response="Pending", minutes_ago=30)
	_visit_on(cleanup, name, OTHER_TECH, OTHER_USER, "Service", response="Rejected", minutes_ago=10)
	_visit_on(cleanup, name, PILOT_TECH, PILOT_USER, "Replacement", status="Closed", minutes_ago=5)

	expected = [_expected_visit(OTHER_TECH, "Pickup", "Assigned"), _expected_visit(PILOT_TECH, "Delivery", "Delivered")]
	row = next(r for r in _as(mine, sales_person.orders, search=name)["rows"] if r["name"] == name)
	assert row["visits"] == expected, row["visits"]
	assert _as(mine, sales_person.order, name)["visits"] == expected


def test_the_card_names_the_latest_visit_of_each_type_and_the_details_name_every_one(cleanup):
	from test_staff_api import OTHER_TECH, OTHER_USER, PILOT_TECH, PILOT_USER

	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	name = _order_in(cleanup, mine, "Active")
	_visit_on(cleanup, name, PILOT_TECH, PILOT_USER, "Service", status="Service Done", minutes_ago=60)
	_visit_on(cleanup, name, OTHER_TECH, OTHER_USER, "Service", minutes_ago=5)

	row = next(r for r in _as(mine, sales_person.orders, search=name)["rows"] if r["name"] == name)
	assert row["visits"] == [_expected_visit(OTHER_TECH, "Service", "Assigned")], row["visits"]
	assert _as(mine, sales_person.order, name)["visits"] == [
		_expected_visit(OTHER_TECH, "Service", "Assigned"), _expected_visit(PILOT_TECH, "Service", "Service Done")]


def test_the_number_is_the_technicians_own_when_the_visit_kept_none(cleanup):
	from test_staff_api import PILOT_TECH, PILOT_USER

	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	name = _order_in(cleanup, mine, "Ready for Delivery")
	visit = _visit_on(cleanup, name, PILOT_TECH, PILOT_USER, "Delivery")
	frappe.db.set_value("Technician Visit Entry", visit, "technician_mobile_no", "", update_modified=False)

	assert _as(mine, sales_person.order, name)["visits"] == [_expected_visit(PILOT_TECH, "Delivery", "Assigned")]


def test_an_order_with_no_technician_yet_has_no_visits_and_another_sales_person_gets_none(cleanup):
	from test_staff_api import PILOT_TECH, PILOT_USER

	from nhk.api import sales_person

	mine, theirs = _sales_users(2)
	empty = _order_in(cleanup, mine, "Approved")
	assert _as(mine, sales_person.order, empty)["visits"] == []
	row = next(r for r in _as(mine, sales_person.orders, search=empty)["rows"] if r["name"] == empty)
	assert row["visits"] == [], row

	name = _order_in(cleanup, mine, "DISPATCHED")
	_visit_on(cleanup, name, PILOT_TECH, PILOT_USER, "Delivery")
	assert name not in [r["name"] for r in _all_rows(theirs, search=name)[0]]
	try:
		_as(theirs, sales_person.order, name)
	except frappe.PermissionError:
		pass
	else:
		raise AssertionError("another sales person read the technician on %s" % name)


# --------------------------------------------------------------------------
# push devices
# --------------------------------------------------------------------------

def test_a_sales_person_login_registers_its_phone(cleanup):
	from nhk.api import devices

	user, _ = _sales_login(cleanup)
	token = ("test-token-" + uuid.uuid4().hex * 5)[:160]

	result = _as(user, devices.register_device, token, platform="Android", device_name="Test phone")
	cleanup.add_row("NHK User Device", result["name"])

	assert result["user"] == user, result
	assert frappe.db.get_value("NHK User Device", result["name"], "parent") == devices.nhk_user_of(user)
	assert token in devices.tokens_for(user)
	assert _as(user, devices.unregister_device, token)["removed"] is True



# --------------------------------------------------------------------------
# demo bug fixes before go-live (V3 ticket 18)
# --------------------------------------------------------------------------

@contextlib.contextmanager
def _request_to(base_url, forwarded_proto=None):
	"""A request reaching this site at `base_url`, as nginx hands it on: the Host header kept, the scheme in
	X-Forwarded-Proto. The site's real config stays as it is (no host_name; webserver_port 8000, no
	supervisor flag on office1), which is what made `get_url` add the bench port."""
	from werkzeug.test import EnvironBuilder
	from werkzeug.wrappers import Request

	headers = {"X-Forwarded-Proto": forwarded_proto} if forwarded_proto else {}
	before = getattr(frappe.local, "request", None)
	frappe.local.request = Request(EnvironBuilder(base_url=base_url, headers=headers).get_environ())
	try:
		yield
	finally:
		frappe.local.request = before


def test_form_links_on_live_are_the_public_https_address_without_the_bench_port(cleanup):
	from nhk.api import sales_person

	assert not (frappe.conf.host_name or frappe.conf.hostname), "this test is about a site with no host_name"
	user = _sales_users(1)[0]
	token = frappe.db.get_value("Sales Person", sales_person.current_sales_person(user), TOKEN_FIELD)

	with _request_to("http://online.nhkmedical.com", forwarded_proto="https"):
		links = _as(user, sales_person.form_links)
	assert links == {
		"order_form": "https://online.nhkmedical.com/order-form?token=" + token,
		"sleep_study_form": "https://online.nhkmedical.com/order-form?token=%s&form=sleep-study" % token,
	}, links

	# The address the request came in on, port and all: a phone talking to a dev server gets that one.
	with _request_to("http://localhost:8000"):
		assert _as(user, sales_person.form_links)["order_form"] == "http://localhost:8000/order-form?token=" + token


def test_orders_and_details_carry_the_revenue_reports_kind_and_a_sleep_study_is_not_a_rental(cleanup):
	from nhk.api import sales_person
	from test_order_form import _sleep_study

	mine = _sales_users(1)[0]
	study = _submit(cleanup, mine, **_sleep_study())
	rental = _submit(cleanup, mine)
	assert frappe.db.get_value("Sales Order", study, "order_type") == "Rental"

	rows = {r["name"]: r for r in _all_rows(mine, search="Order Form Test")[0]}
	assert (rows[study]["kind"], rows[rental]["kind"]) == ("Sleep Study", "Rental"), (rows[study], rows[rental])
	assert _as(mine, sales_person.order, study)["kind"] == "Sleep Study"
	assert _as(mine, sales_person.order, rental)["kind"] == "Rental"


def test_a_submitted_orders_kind_is_the_one_its_revenue_is_counted_under(cleanup):
	from nhk.api import sales_person
	from nhk.nhk.report.sales_person_doctor_monthly import sales_person_doctor_monthly as report

	mine = _sales_users(1)[0]
	# Submitted by the office with a sleep study item: the report calls it a Sleep Study by its item, whatever the
	# form said.
	name = _order_in(cleanup, mine, "Active")
	_submitted(cleanup, name)
	frappe.db.set_value("Sales Order", name, {"custom_of_kind": "Rent", "custom_of_test": None}, update_modified=False)
	for row in frappe.get_all("Sales Order Item", filters={"parent": name}, pluck="name"):
		frappe.db.set_value("Sales Order Item", row, "item_group", report.SLEEP_STUDY_GROUP, update_modified=False)
	assert _as(mine, sales_person.order, name)["kind"] == report.SLEEP_STUDY

	# A renewal is a Renewal first, as the report counts it.
	frappe.db.set_value("Sales Order", name, "previous_order_id", "SAL-ORD-NO-SUCH-ORDER", update_modified=False)
	assert _as(mine, sales_person.order, name)["kind"] == report.RENEWAL


def test_the_revenue_cards_kinds_add_up_to_its_total(cleanup):
	from nhk.api import sales_person

	for user in _sales_users(2):
		for month in (frappe.utils.today()[:7], "2026-11"):
			card = _as(user, sales_person.revenue, month)
			assert sum(k["count"] for k in card["kinds"]) == card["total_count"], card
			assert round(sum(k["amount"] for k in card["kinds"]), 2) == round(card["total_amount"], 2), card


def test_a_rentals_details_show_no_sleep_study_answers_even_when_stored(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	name = _submit(cleanup, mine)
	# What every form order stored before ticket 18: the submission's own time in both Time fields.
	frappe.db.set_value("Sales Order", name, {"custom_of_sleep_time": "14:42:45.961188",
		"custom_of_wake_time": "14:42:45.961237"}, update_modified=False)

	form = _as(mine, sales_person.order, name)["form"]
	assert not {"sleep_time", "wake_time", "study_date", "profession", "languages", "symptoms"} & set(form), form
	assert "14:42" not in str(form), form


def test_a_sleep_studys_times_and_date_are_formatted(cleanup):
	from nhk.api import sales_person
	from test_order_form import _sleep_study

	mine = _sales_users(1)[0]
	date = frappe.utils.add_days(frappe.utils.today(), 3)
	name = _submit(cleanup, mine, **_sleep_study(study_date=date))

	form = _as(mine, sales_person.order, name)["form"]
	assert (form["sleep_time"], form["wake_time"]) == ("11:00 PM", "6:30 AM"), form
	assert form["study_date"] == frappe.utils.formatdate(date), form
	assert form["profession"] == "Teacher" and form["kind"] == "Diagnostic Study", form


# --------------------------------------------------------------------------
# a new order from an existing order (V3 ticket 19)
# --------------------------------------------------------------------------

#: What a patient said on the form that every later order of theirs keeps: who they are, where, their phones and
#: their doctor. Not the products, the dates or the delivery time and remarks, which belong to one order.
PATIENT_ANSWERS = ("patient_name", "age", "gender", "mobile", "whatsapp", "alternate_mobile", "email",
	"delivery_address", "gps_location", "permanent_address", "doctor", "diagnosis", "height", "weight")


def _new_order(cleanup, user, source, **request):
	"""`user` starts a new order from `source`; the clean-up deletes it and both orders' comments."""
	from nhk.api import sales_person

	name = _as(user, sales_person.new_order_from, source, request)["name"]
	cleanup.add("Sales Order", name)
	for order in (source, name):
		for comment in frappe.get_all("Comment", filters={"reference_doctype": "Sales Order",
				"reference_name": order}, pluck="name"):
			if ("Comment", comment) not in cleanup._records:
				cleanup.add("Comment", comment)
	return name


def _orders_of(customer):
	return set(frappe.get_all("Sales Order", filters={"customer": customer}, pluck="name"))


def _comments_on(order):
	return set(frappe.get_all("Comment", filters={"reference_doctype": "Sales Order", "reference_name": order},
		pluck="name"))


def test_a_new_order_from_a_sleep_study_is_a_draft_for_the_same_patient_with_only_their_details(cleanup):
	"""The client's example (12 Dec demo): a patient who had a sleep study now needs a CPAP."""
	from nhk.api import sales_person
	from test_order_form import _sleep_study

	mine = _sales_users(1)[0]
	source = _submit(cleanup, mine, **_sleep_study(whatsapp=_mobile(), alternate_mobile=_mobile(),
		gps_location="12.97,77.59", permanent_address="2 Home Road", delivery_time="Morning",
		delivery_remarks="Ring twice"))
	_as(mine, sales_person.set_pcc_remarks, source, "Daughter handles payments")
	_versions_of(cleanup, source)
	referrer = frappe.get_all("Referrer", limit=1, pluck="name")[0]
	# What the order picked up once the office worked on it: none of it is the new order's.
	technician = frappe.get_all("Technician Details", limit=1, pluck="name")[0]
	worked = {"custom_referrer": referrer, "custom_technician_id_before_delivered": technician,
		"custom_technician_mobile_no_before_delivered": "9000000001", "security_deposit": "5000",
		"payment_status": "Paid", "status": "Active"}
	for field, value in worked.items():
		frappe.db.set_value("Sales Order", source, field, value, update_modified=False)
	_submitted(cleanup, source)
	date = frappe.utils.add_days(frappe.utils.today(), 2)

	name = _new_order(cleanup, mine, source, kind="Purchase", purchase=["Auto CPAP"], delivery_date=date)

	old, new = frappe.get_doc("Sales Order", source), frappe.get_doc("Sales Order", name)
	# A draft, in the status every new Sales Order starts in on the fork, as the form's drafts.
	assert (new.docstatus, new.status) == (0, frappe.get_meta("Sales Order").get_field("status").default), new.status
	assert (new.customer, new.sales_person) == (old.customer, old.sales_person)
	assert new.custom_referrer == referrer and new.get(PCC) == "Daughter handles payments"
	for answer in PATIENT_ANSWERS:
		assert new.get("custom_of_" + answer) == old.get("custom_of_" + answer), answer
	# Chosen fresh: what is asked for, the order type and the dates.
	assert (new.custom_of_kind, new.order_type, new.custom_of_products) == ("Purchase", "Sales", "Purchase: Auto CPAP")
	assert [(i.item_code, i.rate) for i in new.items] == [("ORDER FORM REQUEST", 0)], new.items
	assert str(new.transaction_date) == frappe.utils.today() and str(new.delivery_date) == date
	assert not (new.custom_of_test or new.custom_of_delivery_time or new.custom_of_delivery_remarks
		or new.custom_of_sleep_time or new.custom_of_wake_time or new.custom_of_study_date
		or new.custom_of_profession or new.custom_of_symptoms), new.as_dict()
	# Never copied: the technician, payments and billing, or the order's place in a renewal chain. Each is what
	# any new order starts with.
	fresh = frappe.new_doc("Sales Order")
	for field in ("custom_technician_id_before_delivered", "custom_technician_mobile_no_before_delivered",
			"security_deposit", "payment_status", "previous_order_id", "master_order_id", POSSIBLE_DUPLICATE):
		assert new.get(field) == fresh.get(field), (field, new.get(field))
	assert new.payment_status != "Paid"
	assert not frappe.get_all("Technician Visit Entry", filters={"sales_order_id": name})
	assert not new.custom_from_order_form, "the patient did not fill the form for this one"

	# Operations see where it came from, on both orders; so does the Sales Person.
	details = _as(mine, sales_person.order, name)
	assert details["is_draft"] and details["kind"] == "Order" and details["payment"] is None, details
	assert details["visits"] == [] and "sleep_time" not in details["form"], details
	assert details["new_order"]["kinds"][0] == "Rent" and "Auto CPAP" in details["new_order"]["purchase_products"]
	assert source in details["timeline"][-1]["text"], details["timeline"]
	assert name in _as(mine, sales_person.order, source)["timeline"][-1]["text"]
	assert name in [o.name for o in _as(mine, sales_person.my_orders, drafts_only=1)]


def test_a_new_order_from_another_sales_persons_order_is_refused_and_makes_nothing(cleanup):
	from nhk.api import sales_person

	mine, theirs = _sales_users(2)
	source = _submit(cleanup, mine)
	customer = frappe.db.get_value("Sales Order", source, "customer")
	before = _orders_of(customer), _comments_on(source)
	for user in (theirs, office_only(), technician_only(), "Guest"):
		try:
			_as(user, sales_person.new_order_from, source, {"kind": "Rent",
				"rent": [{"product": "Oxygen Concentrator", "duration": "7 days"}]})
		except frappe.PermissionError:
			continue
		raise AssertionError("%s started an order from another sales person's order" % user)
	assert (_orders_of(customer), _comments_on(source)) == before


def test_a_new_order_must_ask_for_something_on_a_date_not_past_and_otherwise_makes_nothing(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	source = _submit(cleanup, mine)
	customer = frappe.db.get_value("Sales Order", source, "customer")
	before = _orders_of(customer)
	yesterday = frappe.utils.add_days(frappe.utils.today(), -1)
	for request in ({}, {"kind": "Haircut"}, {"kind": "Purchase", "purchase": []},
			{"kind": "Rent", "rent": [{"product": "Oxygen Concentrator", "duration": "1 year"}]},
			{"kind": "Diagnostic Study", "test": ""},
			{"kind": "Purchase", "purchase": ["Bipap"], "delivery_date": yesterday}):
		try:
			_as(mine, sales_person.new_order_from, source, request)
		except frappe.ValidationError:
			continue
		raise AssertionError("made an order from %s" % request)
	assert _orders_of(customer) == before


def test_a_new_sleep_study_from_a_rental_takes_the_date_as_the_study_date(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	source = _submit(cleanup, mine)
	date = frappe.utils.add_days(frappe.utils.today(), 5)
	name = _new_order(cleanup, mine, source, kind="Diagnostic Study", test="Sleep Study Test", delivery_date=date)

	new = frappe.get_doc("Sales Order", name)
	assert (new.order_type, str(new.delivery_date), str(new.custom_of_study_date)) == ("Rental", date, date)
	assert _as(mine, sales_person.order, name)["kind"] == "Sleep Study"
	# No date: today, as the form's own drafts.
	name = _new_order(cleanup, mine, source, kind="Nursing / Caretaker")
	assert str(frappe.db.get_value("Sales Order", name, "delivery_date")) == frappe.utils.today()


def test_a_new_order_from_a_desk_order_takes_the_patient_from_the_order_and_its_customer(cleanup):
	"""An order the office keyed in the desk has no form answers: the patient's details come from the order."""
	mine = _sales_users(1)[0]
	source = _submit(cleanup, mine)
	answers = [f.fieldname for f in frappe.get_meta("Sales Order").fields
		if f.fieldname.startswith("custom_of_") and f.fieldtype not in ("Section Break", "Column Break", "Tab Break")]
	frappe.db.set_value("Sales Order", source, {"custom_from_order_form": 0, **dict.fromkeys(answers)},
		update_modified=False)
	old = frappe.get_doc("Sales Order", source)

	new = frappe.get_doc("Sales Order", _new_order(cleanup, mine, source, kind="Purchase", purchase=["Bipap"]))
	assert new.customer == old.customer
	assert (new.custom_of_patient_name, new.custom_of_mobile) == (old.customer_name, old.customer_mobile_no)
	assert new.custom_of_delivery_address == old.delivery_address == "1 Test Street", new.custom_of_delivery_address


# --------------------------------------------------------------------------
# the Sales Person picks the doctor (V3 ticket 26)
# --------------------------------------------------------------------------

REFERRER_FIELDS = ("custom_referrer", "custom_referrer_name", "custom_referrer_hospital")


def _doctor(cleanup, name, status="Active", hospital=None, hospital_text=None, mobile=None):
	"""A test doctor in the Referrer master; the clean-up deletes it."""
	doc = frappe.get_doc({"doctype": "Referrer", "doctor_name": name, "status": status, "hospital": hospital,
		"hospital_name": hospital_text, "mobile_number": mobile or _mobile(), "speciality": "Pulmonology"}).insert(
		ignore_permissions=True)
	cleanup.add("Referrer", doc.name)
	return doc.name


def _hospital(cleanup):
	"""A test Hospital; the clean-up deletes it."""
	doc = frappe.get_doc({"doctype": "Hospital", "name1": "Test Hospital %s" % uuid.uuid4().hex[:8]}).insert(
		ignore_permissions=True)
	cleanup.add("Hospital", doc.name)
	return doc.name


def _as_the_desk_fills(order, doctor):
	"""The Referrer fields a desk save of `order` with Referrer `doctor` would store: Frappe's own fetch."""
	doc = frappe.get_doc("Sales Order", order)
	doc.custom_referrer = doctor
	doc.get_invalid_links()
	return {f: doc.get(f) for f in REFERRER_FIELDS}


def _referrer_of(order):
	return frappe.db.get_value("Sales Order", order, REFERRER_FIELDS, as_dict=True)


def _with_comments(cleanup, order):
	for comment in _comments_on(order):
		if ("Comment", comment) not in cleanup._records:
			cleanup.add("Comment", comment)


def test_doctors_finds_doctors_by_name_mobile_hospital_or_id_with_their_hospital(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	tag = uuid.uuid4().hex[:8]
	hospital = _hospital(cleanup)
	mobile = _mobile()
	linked = _doctor(cleanup, "Dr Linked %s" % tag, hospital=hospital, hospital_text="Old Clinic %s" % tag,
		mobile=mobile)
	typed = _doctor(cleanup, "  Dr Typed %s" % tag, hospital_text="Typed Clinic %s" % tag)
	# The status is not a filter: Operations link Inactive doctors on new orders every week (evidence/26).
	inactive = _doctor(cleanup, "Dr Inactive %s" % tag, status="Inactive")

	page = _as(mine, sales_person.doctors, tag)
	assert [r["id"] for r in page["rows"]] == [linked, typed, inactive], page
	assert page["next_start"] is None, page
	by_id = {r["id"]: r for r in page["rows"]}
	# Only the linked Hospital, never the free-text one (the owner, 17 Dec).
	assert by_id[linked] == {"id": linked, "doctor_name": "Dr Linked %s" % tag, "hospital": hospital,
		"speciality": "Pulmonology", "status": "Active"}, by_id[linked]
	# The name as a person reads it; no Hospital when none is linked, whatever was typed.
	assert (by_id[typed]["doctor_name"], by_id[typed]["hospital"]) == ("Dr Typed %s" % tag, None), by_id[typed]
	assert by_id[inactive]["status"] == "Inactive"
	# Nothing confidential: no commission, balance or the doctor's own phone.
	assert not {"mobile_number", "balance", "sales_commision", "rental_commision"} & set(by_id[linked])

	def found(search):
		return [r["id"] for r in _as(mine, sales_person.doctors, search)["rows"]]

	assert found("+91 " + mobile[:5] + " " + mobile[5:]) == [linked]
	assert found(hospital) == [linked] and found(hospital.lower()) == [linked]
	# The free-text hospital is not searched.
	assert found("old clinic " + tag) == [] and found("Typed Clinic " + tag) == []
	# An ID's digits may also be in someone's mobile number.
	assert linked in found(linked)
	assert found("dr linked " + tag.upper()) == [linked]
	# `%` and `_` are text, not wildcards.
	assert found("%" + tag) == [] and found("Dr_Linked " + tag) == []


def test_doctors_pages_by_start_and_limit(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	tag = uuid.uuid4().hex[:8]
	ids = [_doctor(cleanup, "Dr Page %s %s" % (tag, n)) for n in range(5)]

	first = _as(mine, sales_person.doctors, tag, limit=2)
	assert [r["id"] for r in first["rows"]] == ids[:2] and first["next_start"] == 2, first
	second = _as(mine, sales_person.doctors, tag, limit=2, start=first["next_start"])
	assert [r["id"] for r in second["rows"]] == ids[2:4] and second["next_start"] == 4, second
	last = _as(mine, sales_person.doctors, tag, limit=2, start=4)
	assert [r["id"] for r in last["rows"]] == ids[4:] and last["next_start"] is None, last
	# No search lists every doctor, a page at a time; the limit is capped.
	everyone = _as(mine, sales_person.doctors, limit=1000)
	assert len(everyone["rows"]) == sales_person.MAX_DOCTORS and everyone["next_start"] == sales_person.MAX_DOCTORS
	assert len(_as(mine, sales_person.doctors)["rows"]) == sales_person.DEFAULT_DOCTORS


def test_doctors_lists_active_doctors_first_then_the_rest_each_by_name_page_by_page(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	tag = uuid.uuid4().hex[:8]
	# Made out of order; the status empty on one, as on four of the site's doctors.
	statuses = {"E": "", "A": "Inactive", "D": "Active", "C": "Inactive", "B": "Active"}
	ids = {letter: _doctor(cleanup, "Dr %s %s" % (letter, tag), status=status) for letter, status in statuses.items()}
	expected = [ids[letter] for letter in ("B", "D", "A", "C", "E")]

	assert [r["id"] for r in _as(mine, sales_person.doctors, tag)["rows"]] == expected
	# Paging keeps that order: every doctor once, none skipped.
	seen, start = [], 0
	while start is not None:
		page = _as(mine, sales_person.doctors, tag, limit=2, start=start)
		seen += [r["id"] for r in page["rows"]]
		start = page["next_start"]
	assert seen == expected, seen
	# Without a search too, the Active doctors come before every other.
	active = [r["status"] == "Active" for r in _as(mine, sales_person.doctors, limit=100)["rows"]]
	assert active[0] and active == sorted(active, reverse=True), active


def test_a_sales_person_sets_the_doctor_of_their_draft_as_the_desk_would(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	hospital = _hospital(cleanup)
	first = _doctor(cleanup, "Dr First %s" % uuid.uuid4().hex[:6], hospital=hospital)
	second = _doctor(cleanup, "Dr Second %s" % uuid.uuid4().hex[:6], hospital_text="Only Typed Hospital")
	name = _submit(cleanup, mine)
	typed = frappe.db.get_value("Sales Order", name, "custom_of_doctor")

	done = _as(mine, sales_person.set_doctor, name, first)
	_with_comments(cleanup, name)
	_versions_of(cleanup, name)
	expected = _as_the_desk_fills(name, first)
	assert expected == {"custom_referrer": first, "custom_referrer_name": frappe.db.get_value("Referrer", first,
		"doctor_name"), "custom_referrer_hospital": hospital}, expected
	assert _referrer_of(name) == expected, _referrer_of(name)
	assert done == {"changed": True, "doctor": {"id": first, "doctor_name": expected["custom_referrer_name"],
		"hospital": hospital}}, done
	# Still a draft, the form's typed doctor kept as the patient's answer.
	assert frappe.db.get_value("Sales Order", name, ["docstatus", "custom_of_doctor"]) == (0, typed)

	# History says who set it; the desk's version log has the change.
	details = _as(mine, sales_person.order, name)
	who = sales_person.current_sales_person(mine)
	assert details["timeline"][-1]["text"] == "Doctor set to %s by %s." % (expected["custom_referrer_name"], who), \
		details["timeline"]
	assert details["doctor"] == done["doctor"], details["doctor"]
	assert any(field == "custom_referrer" and new == first for v in _versions_of(cleanup, name)
		for field, old, new in (frappe.parse_json(v.data) or {}).get("changed", []))

	# Another doctor: the hospital follows the doctor, empty when the doctor has none linked.
	_as(mine, sales_person.set_doctor, name, second)
	_with_comments(cleanup, name)
	_versions_of(cleanup, name)
	assert _referrer_of(name) == _as_the_desk_fills(name, second) == {"custom_referrer": second,
		"custom_referrer_name": frappe.db.get_value("Referrer", second, "doctor_name"),
		"custom_referrer_hospital": None}, _referrer_of(name)
	row = next(r for r in _as(mine, sales_person.orders, search=name)["rows"] if r.name == name)
	assert row["doctor"] == {"id": second, "doctor_name": _referrer_of(name).custom_referrer_name,
		"hospital": None}, row

	# The same doctor again changes nothing and says nothing.
	comments = _comments_on(name)
	assert _as(mine, sales_person.set_doctor, name, second)["changed"] is False
	assert _comments_on(name) == comments


def test_an_order_without_a_doctor_carries_none(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	name = _submit(cleanup, mine)
	assert not frappe.db.get_value("Sales Order", name, "custom_referrer")
	assert _as(mine, sales_person.order, name)["doctor"] is None
	row = next(r for r in _as(mine, sales_person.orders, search=name)["rows"] if r.name == name)
	assert row["doctor"] is None, row


def test_the_doctor_is_refused_on_submitted_cancelled_and_other_peoples_orders_and_unknown_doctors(cleanup):
	from nhk.api import sales_person

	mine, theirs = _sales_users(2)
	doctor = _doctor(cleanup, "Dr Refused %s" % uuid.uuid4().hex[:6])
	draft, submitted, cancelled = (_submit(cleanup, mine) for _ in range(3))
	_submitted(cleanup, submitted)
	cleanup.restore("Sales Order", cancelled, "docstatus")
	frappe.db.set_value("Sales Order", cancelled, "docstatus", 2, update_modified=False)
	before = {n: (_referrer_of(n), _comments_on(n)) for n in (draft, submitted, cancelled)}

	def refused(user, order, doc, error, message):
		try:
			_as(user, sales_person.set_doctor, order, doc)
		except error as e:
			frappe.clear_messages()
			assert message in str(e), (message, str(e))
			return
		raise AssertionError("%s set the doctor of %s to %s" % (user, order, doc))

	refused(mine, submitted, doctor, frappe.ValidationError,
		"Sales Order %s is already submitted. Ask Operations to change its doctor." % submitted)
	refused(mine, cancelled, doctor, frappe.ValidationError,
		"Sales Order %s is cancelled. Its doctor cannot be changed." % cancelled)
	refused(theirs, draft, doctor, frappe.PermissionError, "Sales Order %s is not one of yours." % draft)
	refused(mine, draft, "DOC-NO-SUCH-DOCTOR", frappe.DoesNotExistError, "Doctor DOC-NO-SUCH-DOCTOR not found.")
	refused(mine, draft, "  ", frappe.ValidationError, "Choose a doctor.")
	for user in (office_only(), technician_only(), "Guest"):
		refused(user, draft, doctor, frappe.PermissionError, "")
	assert {n: (_referrer_of(n), _comments_on(n)) for n in (draft, submitted, cancelled)} == before


def test_a_new_order_can_take_another_doctor_than_the_one_it_copies(cleanup):
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	hospital = _hospital(cleanup)
	old_doctor = _doctor(cleanup, "Dr Old %s" % uuid.uuid4().hex[:6])
	new_doctor = _doctor(cleanup, "Dr New %s" % uuid.uuid4().hex[:6], hospital=hospital)
	source = _submit(cleanup, mine)
	_as(mine, sales_person.set_doctor, source, old_doctor)
	_with_comments(cleanup, source)
	_versions_of(cleanup, source)
	kept = _referrer_of(source)

	copied = _new_order(cleanup, mine, source, kind="Purchase", purchase=["Bipap"])
	assert _referrer_of(copied) == kept, _referrer_of(copied)

	name = _as(mine, sales_person.new_order_from, source, {"kind": "Purchase", "purchase": ["Bipap"]}, doctor=new_doctor)["name"]
	cleanup.add("Sales Order", name)
	_with_comments(cleanup, name)
	_with_comments(cleanup, source)
	new = frappe.get_doc("Sales Order", name)
	assert _referrer_of(name) == {"custom_referrer": new_doctor, "custom_referrer_name": frappe.db.get_value(
		"Referrer", new_doctor, "doctor_name"), "custom_referrer_hospital": hospital}, _referrer_of(name)
	# The doctor answer names the doctor chosen, not the copied one.
	assert new.custom_of_doctor == "%s, %s" % (_referrer_of(name).custom_referrer_name, hospital), new.custom_of_doctor
	assert _referrer_of(source) == kept

	# An unknown doctor makes nothing.
	customer = frappe.db.get_value("Sales Order", source, "customer")
	before = _orders_of(customer)
	try:
		_as(mine, sales_person.new_order_from, source, {"kind": "Purchase", "purchase": ["Bipap"]}, doctor="DOC-NO-SUCH")
	except frappe.DoesNotExistError:
		pass
	else:
		raise AssertionError("made an order with an unknown doctor")
	assert _orders_of(customer) == before



# --------------------------------------------------------------------------
# PCC Home this-month counts & My Orders "Today's Order" filter (V3 ticket 45)
# --------------------------------------------------------------------------

def test_home_counts_only_this_month_matching_revenue_month(cleanup):
	from frappe.utils import add_months, getdate, today
	from nhk.api import sales_person

	mine = _sales_users(1)[0]
	now = getdate(today())
	this_month = "%s-%02d" % (now.year, now.month)
	prev = add_months(now.replace(day=1), -1)
	prev_month = "%s-%02d" % (prev.year, prev.month)
	prev_day = prev.replace(day=15)
	next_day = add_months(now.replace(day=1), 1).replace(day=5)

	before = _as(mine, sales_person.home)
	before_prev = _as(mine, sales_person.home, month=prev_month)
	assert before.get("month") == this_month, before

	this_month_names = {}
	prev_month_names = {}
	for stage, status in (("draft", "Draft"), ("open", "Approved"), ("active", "Active"), ("completed", "Completed")):
		name = _order_in(cleanup, mine, status)
		frappe.db.set_value("Sales Order", name, "transaction_date", now, update_modified=False)
		this_month_names[stage] = name

		old = _order_in(cleanup, mine, status)
		frappe.db.set_value("Sales Order", old, "transaction_date", prev_day, update_modified=False)
		prev_month_names[stage] = old

	future = _order_in(cleanup, mine, "Approved")
	frappe.db.set_value("Sales Order", future, "transaction_date", next_day, update_modified=False)

	after = _as(mine, sales_person.home)
	assert after.get("month") == this_month, after
	for stage in ("draft", "open", "active", "completed"):
		assert _count(after, stage) == _count(before, stage) + 1, (stage, before, after)

	after_prev = _as(mine, sales_person.home, month=prev_month)
	assert after_prev.get("month") == prev_month, after_prev
	for stage in ("draft", "open", "active", "completed"):
		assert _count(after_prev, stage) == _count(before_prev, stage) + 1, (stage, before_prev, after_prev)

	# My Orders without today_only still returns orders from every month.
	all_names = {r.name for r in _all_rows(mine)[0]}
	assert set(this_month_names.values()) <= all_names
	assert set(prev_month_names.values()) <= all_names

	try:
		_as(mine, sales_person.home, month="2026-13")
	except frappe.ValidationError:
		return
	raise AssertionError("an invalid month was accepted by home()")


def test_orders_today_only_filters_rows_counts_and_pages_and_only_the_callers(cleanup):
	from frappe.utils import add_days, add_months, getdate, today
	from nhk.api import sales_person
	from test_order_form import _mobile

	mine, theirs = _sales_users(2)
	day = getdate(today())
	yesterday = add_days(day, -1)
	prev_day = add_months(day.replace(day=1), -1).replace(day=10)
	tag = "TodayFilter-" + uuid.uuid4().hex[:8]
	mobile = _mobile()

	today_draft = _order_in(cleanup, mine, "Draft", patient_name=tag + " Draft")
	today_open = _order_in(cleanup, mine, "Approved", patient_name=tag + " Open", mobile=mobile)
	today_active = _order_in(cleanup, mine, "Active", patient_name=tag + " Active")
	today_cancelled = _order_in(cleanup, mine, "Cancelled", patient_name=tag + " Cancelled")
	frappe.db.set_value("Sales Order", today_cancelled, "docstatus", 2, update_modified=False)
	yesterday_open = _order_in(cleanup, mine, "Approved", patient_name=tag + " Yesterday")
	prev_month_done = _order_in(cleanup, mine, "Completed", patient_name=tag + " PrevMonth")
	theirs_today = _order_in(cleanup, theirs, "Approved", patient_name=tag + " Theirs")

	for name in (today_draft, today_open, today_active, today_cancelled, theirs_today):
		frappe.db.set_value("Sales Order", name, "transaction_date", day, update_modified=False)
	frappe.db.set_value("Sales Order", yesterday_open, "transaction_date", yesterday, update_modified=False)
	frappe.db.set_value("Sales Order", prev_month_done, "transaction_date", prev_day, update_modified=False)

	# Default / off: includes yesterday and previous month.
	for flag in (0, "false"):
		rows, _ = _all_rows(mine, search=tag, today_only=flag)
		assert {r.name for r in rows} == {today_draft, today_open, today_active, yesterday_open, prev_month_done}, (flag, rows)

	# On: only today's non-cancelled orders, across pages, never another Sales Person's.
	rows, sizes = _all_rows(mine, search=tag, today_only=1, limit=2)
	assert {r.name for r in rows} == {today_draft, today_open, today_active}, rows
	assert sizes == [2, 1], sizes
	assert theirs_today not in {r.name for r in _all_rows(mine, today_only="true")[0]}

	# Stage counts returned with today_only reflect only today's orders.
	page = _as(mine, sales_person.orders, search=tag, today_only=1)
	assert [_count(page, s) for s in ("draft", "open", "active", "completed")] == [1, 1, 1, 0], page["stages"]

	# Combines with stage and search and include_cancelled.
	open_today = _as(mine, sales_person.orders, stage="open", search=mobile, today_only=1)
	assert [r.name for r in open_today["rows"]] == [today_open]

	with_cancelled = _as(mine, sales_person.orders, search=tag, today_only=1, include_cancelled=1)
	assert {r.name for r in with_cancelled["rows"]} == {today_draft, today_open, today_active, today_cancelled}
	assert _count(with_cancelled, "completed") == 1


def test_orders_month_filters_rows_counts_and_pages_and_today_takes_precedence(cleanup):
	from frappe.utils import add_months, getdate, today
	from nhk.api import sales_person
	from test_order_form import _mobile

	mine, theirs = _sales_users(2)
	day = getdate(today())
	this_month = "%s-%02d" % (day.year, day.month)
	prev = add_months(day.replace(day=1), -1)
	prev_month = "%s-%02d" % (prev.year, prev.month)
	earlier_this_month = day.replace(day=1)
	prev_day_1 = prev.replace(day=5)
	prev_day_2 = prev.replace(day=18)
	tag = "MonthFilter-" + uuid.uuid4().hex[:8]
	mobile = _mobile()

	this_today = _order_in(cleanup, mine, "Draft", patient_name=tag + " Today")
	this_open = _order_in(cleanup, mine, "Approved", patient_name=tag + " ThisOpen", mobile=mobile)
	this_active = _order_in(cleanup, mine, "Active", patient_name=tag + " ThisActive")
	this_cancelled = _order_in(cleanup, mine, "Cancelled", patient_name=tag + " ThisCancelled")
	frappe.db.set_value("Sales Order", this_cancelled, "docstatus", 2, update_modified=False)
	prev_open = _order_in(cleanup, mine, "Approved", patient_name=tag + " PrevOpen")
	prev_done = _order_in(cleanup, mine, "Completed", patient_name=tag + " PrevDone")
	theirs_this = _order_in(cleanup, theirs, "Approved", patient_name=tag + " TheirsThis")

	frappe.db.set_value("Sales Order", this_today, "transaction_date", day, update_modified=False)
	for name in (this_open, this_active, this_cancelled, theirs_this):
		frappe.db.set_value("Sales Order", name, "transaction_date", earlier_this_month, update_modified=False)
	frappe.db.set_value("Sales Order", prev_open, "transaction_date", prev_day_1, update_modified=False)
	frappe.db.set_value("Sales Order", prev_done, "transaction_date", prev_day_2, update_modified=False)

	# This month: only mine's non-cancelled orders in this_month, paged by keyset.
	rows, sizes = _all_rows(mine, search=tag, month=this_month, limit=2)
	assert {r.name for r in rows} == {this_today, this_open, this_active}, rows
	assert sizes == [2, 1], sizes
	assert theirs_this not in {r.name for r in _all_rows(mine, month=this_month)[0]}

	page = _as(mine, sales_person.orders, search=tag, month=this_month)
	assert [_count(page, s) for s in ("draft", "open", "active", "completed")] == [1, 1, 1, 0], page["stages"]

	# Previous month: only prev_month's orders and stage counts.
	prev_rows, _ = _all_rows(mine, search=tag, month=prev_month)
	assert {r.name for r in prev_rows} == {prev_open, prev_done}, prev_rows
	prev_page = _as(mine, sales_person.orders, search=tag, month=prev_month)
	assert [_count(prev_page, s) for s in ("draft", "open", "active", "completed")] == [0, 1, 0, 1], prev_page["stages"]

	# Combines with stage, search and include_cancelled.
	open_this = _as(mine, sales_person.orders, stage="open", search=mobile, month=this_month)
	assert [r.name for r in open_this["rows"]] == [this_open]
	with_cancelled = _as(mine, sales_person.orders, search=tag, month=this_month, include_cancelled=1)
	assert {r.name for r in with_cancelled["rows"]} == {this_today, this_open, this_active, this_cancelled}
	assert _count(with_cancelled, "completed") == 1

	# today_only=1 takes precedence over month.
	today_over_month = _as(mine, sales_person.orders, search=tag, today_only=1, month=prev_month)
	assert [r.name for r in today_over_month["rows"]] == [this_today], today_over_month["rows"]

	# Invalid month is refused.
	try:
		_as(mine, sales_person.orders, month="2026-13")
	except frappe.ValidationError:
		return
	raise AssertionError("an invalid month was accepted by orders()")

def test_shared_form_answers_matches_sales_person_order(cleanup):
	from nhk.api import order_form, sales_person
	from test_order_form import _sleep_study

	mine = _sales_users(1)[0]
	date = frappe.utils.add_days(frappe.utils.today(), 3)
	name = _submit(cleanup, mine, **_sleep_study(study_date=date))
	doc = frappe.get_doc("Sales Order", name)
	assert order_form.form_answers(doc) == _as(mine, sales_person.order, name)["form"]

if __name__ == "__main__":
	import harness
	raise SystemExit(harness.run(sys.modules[__name__]))
