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
