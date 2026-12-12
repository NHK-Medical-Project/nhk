"""The Sales Order actions that check no role, locked to Operations (V3 ticket 03).

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_sales_order_lock.py

The actions are reached the way the desk and the phone reach them, through
`frappe.handler.execute_cmd` with the dotted path of the fork's function, so
the `override_whitelisted_methods` hooks are part of what is tested. A refused
call has to be refused before the action looks at its arguments: the tests
pass names that exist nowhere. Users who are let through never run the real
action (a payment, a dispatch, a bulk status update): the fork's functions are
swapped for recorders while they call.
"""

import importlib
import inspect
import sys

import frappe
import frappe.handler

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from test_ops import _holders, _people, _technician_logins, office_only
from test_sales_person import _sales_login

FORK = "erpnext.selling.doctype.sales_order.sales_order"
OPERATIONS = {"NHK Admin", "Sales User", "Sales Manager"}


def _guarded_commands():
	"""Every command the lock covers: the new wrappers and the five older overrides."""
	from nhk.api.sales_order_lock import LOCKED

	hooks = frappe.get_hooks("override_whitelisted_methods")
	return sorted({"%s.%s" % (FORK, name) for name in LOCKED} | {c for c in hooks if c.startswith(FORK + ".")})


def _args(command):
	"""Made-up arguments for every argument `command` has to be given."""
	override = frappe.get_hooks("override_whitelisted_methods").get(command)
	function = frappe.get_attr(override[-1] if override else command)
	return {
		p.name: "SAL-ORD-NO-SUCH-ORDER"
		for p in inspect.signature(function).parameters.values()
		if p.default is inspect.Parameter.empty and p.kind is p.POSITIONAL_OR_KEYWORD
	}


def _call(user, command):
	"""POST `command` as `user` through the HTTP dispatcher."""
	args = _args(command)
	frappe.set_user(user)
	frappe.local.form_dict = frappe._dict({"cmd": command, **args})
	frappe.local.request = frappe._dict(method="POST")
	try:
		return frappe.handler.execute_cmd(command)
	finally:
		frappe.set_user("Administrator")
		frappe.local.form_dict = frappe._dict()
		frappe.local.request = None


def _refused(user, command):
	"""True when `user` is refused with a PermissionError."""
	try:
		_call(user, command)
	except frappe.PermissionError as exc:
		# Not the HTTP method check's "Not permitted": the lock's refusal, or the
		# Sales Order write check of the five older overrides.
		return str(exc) != "Not permitted"
	except Exception:
		return False
	finally:
		frappe.db.rollback()
	return False


class _stubbed:
	"""The fork's locked functions replaced by ones that only record the call."""

	def __enter__(self):
		from nhk.api import sales_order_lock
		from nhk.api.sales_order_lock import LOCKED

		# Built from the real functions, before they are swapped.
		for name in LOCKED:
			getattr(sales_order_lock, name)

		self.fork = importlib.import_module(FORK)
		self.saved = {name: getattr(self.fork, name) for name in LOCKED}
		self.calls = []
		for name in LOCKED:
			setattr(self.fork, name, lambda *a, _n=name, **kw: self.calls.append(_n) or ("stub", _n))
		return self

	def __exit__(self, *exc):
		for name, fn in self.saved.items():
			setattr(self.fork, name, fn)


def _refused_commands(user):
	"""The guarded commands `user` is refused. Each new wrapper that does not
	refuse must also have reached the fork's function."""
	from nhk.api.sales_order_lock import LOCKED

	refused = []
	with _stubbed() as stub:
		for command in _guarded_commands():
			if _refused(user, command):
				refused.append(command)
	not_reached = sorted(set(LOCKED) - set(stub.calls) - {c.rsplit(".", 1)[1] for c in refused})
	assert not not_reached, "let through but never reached the fork's function: %s" % not_reached
	return refused


def _assert_all_refused(user):
	got_through = sorted(set(_guarded_commands()) - set(_refused_commands(user)))
	assert not got_through, "%s got past: %s" % (user, [c.rsplit(".", 1)[1] for c in got_through])


def _without_operations_role():
	return [u for u in sorted(_people()) if not OPERATIONS & set(frappe.get_roles(u))]


# --------------------------------------------------------------------------
# what is covered
# --------------------------------------------------------------------------

def test_the_guarded_actions_include_the_ones_the_spec_names(cleanup):
	commands = {c.rsplit(".", 1)[1] for c in _guarded_commands()}
	for name in (
		"make_approved", "make_sales_approved", "make_ready_for_delivery", "make_ready_for_pickup",
		"assign_technician", "process_payment", "submit_payment_entry", "update_status_to_active",
	):
		assert name in commands, name
	assert len(commands) >= 70, len(commands)


def test_every_whitelisted_sales_order_function_is_locked_or_has_a_stated_reason(cleanup):
	"""A function added to the fork later shows up here instead of staying open."""
	from nhk.api.sales_order_lock import EXEMPT

	fork = importlib.import_module(FORK)
	whitelisted = {
		name for name, fn in vars(fork).items()
		if inspect.isfunction(fn) and fn.__module__ == FORK and fn in frappe.whitelisted
	}
	covered = {c.rsplit(".", 1)[1] for c in _guarded_commands()} | set(EXEMPT)
	assert not whitelisted - covered, "whitelisted, neither locked nor exempt: %s" % sorted(whitelisted - covered)
	assert not set(EXEMPT) - whitelisted, "exempt but not whitelisted: %s" % sorted(set(EXEMPT) - whitelisted)


def test_the_operations_roles_are_the_three_the_spec_names(cleanup):
	from nhk.api.sales_order_lock import OPERATIONS_ROLES

	assert set(OPERATIONS_ROLES) == OPERATIONS


def test_the_guest_payment_page_is_left_open_and_still_answers_a_guest(cleanup):
	from nhk.api.sales_order_lock import EXEMPT

	assert "get_razorpay_payment_details" in EXEMPT
	assert frappe.get_attr("%s.get_razorpay_payment_details" % FORK) in frappe.guest_methods


# --------------------------------------------------------------------------
# who is refused
# --------------------------------------------------------------------------

def test_a_sales_person_login_is_refused_every_guarded_action(cleanup):
	user, _sales_person = _sales_login(cleanup)
	_assert_all_refused(user)


def test_a_login_with_no_operations_role_is_refused_every_guarded_action(cleanup):
	users = _without_operations_role()
	assert users, "every login on this site holds an Operations role"
	for user in users[:5]:
		_assert_all_refused(user)


def test_a_technician_without_an_operations_role_is_refused_on_the_desk_path(cleanup):
	"""Technicians do their work through the staff API, which calls Python and not
	these commands, so they lose nothing in the app. The desk form of a visit calls
	some of these by HTTP; a technician opening it there is refused."""
	user = next((u for u in _without_operations_role() if u in _technician_logins()), None)
	assert user, "no technician without an Operations role on this site"
	_assert_all_refused(user)


# --------------------------------------------------------------------------
# who is let through
# --------------------------------------------------------------------------

def test_an_nhk_admin_is_let_through_every_guarded_action(cleanup):
	user = office_only()
	assert _refused_commands(user) == [], user


def test_administrator_is_let_through(cleanup):
	assert _refused_commands("Administrator") == []


def test_an_office_user_who_is_also_a_sales_person_is_let_through(cleanup):
	"""Most Sales Persons with a login are office staff: their office work stays open."""
	from nhk.api.sales_person import sales_person_of

	user = next((u for u in sorted(_holders("NHK Admin") & _people()) if sales_person_of(u)), None)
	assert user, "no NHK Admin on this site is also a Sales Person"
	assert _refused_commands(user) == [], user


def test_sales_user_and_sales_manager_are_let_through(cleanup):
	for role in ("Sales User", "Sales Manager"):
		holders = sorted(_holders(role) & _people())
		assert holders, "no enabled login holds %s on this site" % role
		assert _refused_commands(holders[0]) == [], (role, holders[0])


if __name__ == "__main__":
	import harness
	raise SystemExit(harness.run(sys.modules[__name__]))
