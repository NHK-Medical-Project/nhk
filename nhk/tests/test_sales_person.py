"""The Sales Person API (`nhk.api.sales_person`), the login behind it and how
`whoami` tells the app a Sales Person has signed in (V3 ticket 02).

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_sales_person.py

Needs the fixtures synced (`NHK Sales` role profile, `NHK Sales Person` role
without desk access) and the order form patches, as `test_order_form` does.
Logins made here are made the way the office makes them, through NHK User, and
everything they create is deleted afterwards.
"""

import inspect
import sys
import uuid

import frappe

sys.path.insert(0, __file__.rsplit("/", 1)[0])

# Importing it also captures the order form's mail, as its own tests do.
from test_order_form import _as, _sales_users, _submit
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
	"""Every mix the app draws tabs for: the flags are independent (app ADR-0006).
	Real logins: on the snapshot every Sales Person with a login is one of these."""
	from nhk.api import ops
	from test_ops import _holders, _technician_logins

	# Lower case, as `test_ops` compares logins.
	sales = {u.lower() for u in _sales_logins()}
	for others, what in ((_holders("NHK Admin"), "office"), (_technician_logins(), "technician")):
		users = sorted(sales & others)
		assert users, "no sales person on this site who is also %s" % what
		me = _as(users[0], ops.whoami)
		assert me["is_sales_person"] is True, (users[0], me)
		assert me["is_office" if what == "office" else "is_technician"] is True, (users[0], me)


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
	for stage in names:
		assert _count(after, stage) == _count(before, stage) + 1, (stage, before, after)
		rows, _ = _all_rows(mine, stage=stage)
		assert names[stage] in [r.name for r in rows], stage
		assert {r.stage for r in rows} == {stage}, stage
		assert len(rows) == _count(after, stage), (stage, len(rows), after)
		# Only the other stages' new orders stay out of this one.
		assert not {n for s, n in names.items() if s != stage} & {r.name for r in rows}

	everything, _ = _all_rows(mine)
	assert {r.name for r in everything} >= set(names.values())
	assert len(everything) == sum(s["count"] for s in after["stages"])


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
	from test_order_form import _mobile

	mine, theirs = _sales_users(2)
	tag = uuid.uuid4().hex[:8]
	mobile = _mobile()
	before = {u: _as(u, sales_person.home) for u in (mine, theirs)}
	secrets = [_order_in(cleanup, theirs, status, patient_name="Theirs " + tag, mobile=mobile)
		for status in ("Draft", "Approved", "Active", "Completed")]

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
	assert len(rows) == _count(home, "completed")
	assert [r.name for r in _all_rows(mine, search=mobile, include_cancelled=1)[0]] == [mine_cancelled]
	assert [r.docstatus for r in _all_rows(mine, search=mobile, include_cancelled=1)[0]] == [2]
	page = _as(mine, sales_person.orders, search=mobile, include_cancelled=1)
	assert _count(page, "completed") == 1
	# Never the other Sales Person's.
	everything = {r.name for r in _all_rows(mine, include_cancelled=1)[0]}
	assert theirs_cancelled not in everything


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


if __name__ == "__main__":
	import harness
	raise SystemExit(harness.run(sys.modules[__name__]))
