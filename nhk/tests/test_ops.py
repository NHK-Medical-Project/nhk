"""The Office tab's API (`nhk.api.ops`).

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_ops.py
"""

import sys

import frappe

sys.path.insert(0, __file__.rsplit("/", 1)[0])


# Logins are compared in lower case. MariaDB matches `user_mail_id` to the login
# without case, so `current_technician` finds a record typed `Name@...` for the
# login `name@...`; a Python set would not.

def _holders(role):
	return {u.lower() for u in frappe.get_all(
		"Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent")}


def _people():
	"""Enabled logins that are real people, not Administrator or Guest."""
	return {u.lower() for u in frappe.get_all("User", filters={"enabled": 1}, pluck="name")} - {
		"administrator", "guest"}


def _technician_logins():
	return {u.strip().lower() for u in frappe.get_all(
		"Technician Details", filters={"user_mail_id": ("is", "set")}, pluck="user_mail_id")}


def _one(users, what):
	"""A real login of the kind the test needs.

	Real people, as `test_visits._office_user` does: what matters is what the
	people pressing the buttons can do, and Administrator passes everything.
	"""
	if not users:
		raise AssertionError("no enabled user on this site who is %s" % what)
	return sorted(users)[0]


def _sales_person_logins():
	from test_sales_person import _sales_logins  # here: test_sales_person imports this module

	return {u.lower() for u in _sales_logins()}


def office_only():
	"""An NHK Admin who is neither a technician nor a Sales Person, so has the Office tab (V3 ticket 35)."""
	return _one((_holders("NHK Admin") & _people()) - _technician_logins() - _sales_person_logins(),
		"NHK Admin and not a technician or a sales person")


def technician_only():
	return _one((_technician_logins() & _people()) - _holders("NHK Admin"), "a technician without NHK Admin")


def technician_and_office():
	return _one(_holders("NHK Admin") & _people() & _technician_logins(), "both NHK Admin and a technician")


def _as(user, fn, *args, **kwargs):
	frappe.set_user(user)
	try:
		return fn(*args, **kwargs)
	finally:
		frappe.set_user("Administrator")


def _refused(user, fn, *args, **kwargs):
	"""True when `fn` refuses `user` with the Office gate's own exception."""
	from nhk.api.ops import NotOffice

	try:
		_as(user, fn, *args, **kwargs)
	except NotOffice:
		return True
	return False


# --------------------------------------------------------------------------
# whoami
# --------------------------------------------------------------------------

def test_whoami_for_an_office_user_who_is_not_a_technician(cleanup):
	from nhk.api import ops

	me = _as(office_only(), ops.whoami)
	# Whether they are also a sales person is `test_sales_person`'s.
	mine = {k: me[k] for k in ("is_technician", "is_office", "technician_id")}
	assert mine == {"is_technician": False, "is_office": True, "technician_id": None}, me


def test_whoami_for_a_technician_without_the_office_role(cleanup):
	from nhk.api import ops

	user = technician_only()
	me = _as(user, ops.whoami)
	assert me["is_technician"] is True and me["is_office"] is False, me
	assert me["technician_id"] == frappe.db.get_value("Technician Details", {"user_mail_id": user}, "name"), me


def test_whoami_for_someone_who_is_both(cleanup):
	from nhk.api import ops

	me = _as(technician_and_office(), ops.whoami)
	assert me["is_technician"] is True and me["is_office"] is True, me


def test_whoami_leaves_no_error_message_for_the_app_to_show(cleanup):
	"""`current_technician` throws for a non-technician, and `throw` queues its
	message first. The app shows `_server_messages` as an error snackbar."""
	from nhk.api import ops

	frappe.clear_messages()
	_as(office_only(), ops.whoami)
	assert not frappe.local.message_log, frappe.local.message_log


# --------------------------------------------------------------------------
# require_office
# --------------------------------------------------------------------------

def test_the_office_gate_lets_nhk_admin_through(cleanup):
	from nhk.api.ops import require_office

	_as(office_only(), require_office)
	_as(technician_and_office(), require_office)


def test_the_office_gate_refuses_a_technician(cleanup):
	from nhk.api.ops import require_office

	assert _refused(technician_only(), require_office)


def test_the_office_gate_refuses_a_system_manager_without_nhk_admin(cleanup):
	"""`share` on Technician Visit Entry is the desk's office gate, and System
	Manager holds it. The phone's gate is the role, so this is refused."""
	from nhk.api.ops import require_office

	user = _one((_holders("System Manager") & _people()) - _holders("NHK Admin"),
				"System Manager without NHK Admin")
	assert frappe.has_permission("Technician Visit Entry", "share", user=user), \
		"expected System Manager to hold share; the test no longer shows what it means to"
	assert _refused(user, require_office)


def test_the_office_gate_refuses_administrator(cleanup):
	from nhk.api.ops import require_office

	assert _refused("Administrator", require_office)


# --------------------------------------------------------------------------
# the Office tab is hidden from a Sales Person (PCC) who holds NHK Admin (V3 ticket 35)
# --------------------------------------------------------------------------
# Built logins, not real ones: on the live snapshot 11 of the 17 Sales Persons hold NHK Admin, and which real
# login is which kind changes as the office edits roles.

def _admin(cleanup):
	"""A new desk login holding NHK Admin and nothing else."""
	from test_operations_queue import _operations

	return _operations(cleanup)


def _pcc(cleanup, *roles):
	"""A new Sales Person login, made as the office makes one, holding `roles` as well."""
	from test_sales_person import _sales_login

	user, _sales_person = _sales_login(cleanup)
	_grant(user, *roles)
	return user


def _grant(user, *roles):
	"""Give `user` `roles` as rows, as the office ticks them on the desk. Not through `User.add_roles`: the
	login's role profile (NHK Sales) would put its roles back when the User is saved. Deleted with the User."""
	for role in roles:
		frappe.get_doc({"doctype": "Has Role", "parenttype": "User", "parentfield": "roles", "parent": user,
			"role": role}).db_insert()
	frappe.db.commit()
	frappe.clear_cache(user=user)


def _make_technician(cleanup, user):
	"""Link `user` to a new Technician Details record, so `current_technician` finds it. `user_mail_id` links
	to NHK User, which the built logins do not have; `current_technician` reads only the field."""
	doc = frappe.get_doc({"doctype": "Technician Details", "user_mail_id": user,
		"name1": "V3 t35 " + user.split("@")[0][-8:]})
	doc.flags.ignore_links = True
	doc.insert(ignore_permissions=True)
	cleanup.add("Technician Details", doc.name)
	frappe.db.commit()
	return user


def _tabs(user):
	from nhk.api import ops

	me = _as(user, ops.whoami)
	return {k: me[k] for k in ("is_technician", "is_office", "is_sales_person")}


def test_t35_whoami_an_nhk_admin_alone_gets_the_office_tab(cleanup):
	assert _tabs(_admin(cleanup)) == {"is_technician": False, "is_office": True, "is_sales_person": False}


def test_t35_whoami_an_nhk_admin_who_is_a_sales_person_gets_no_office_tab(cleanup):
	assert _tabs(_pcc(cleanup, "NHK Admin")) == {"is_technician": False, "is_office": False, "is_sales_person": True}


def test_t35_whoami_an_nhk_admin_who_is_a_technician_keeps_the_office_tab(cleanup):
	user = _make_technician(cleanup, _admin(cleanup))
	assert _tabs(user) == {"is_technician": True, "is_office": True, "is_sales_person": False}


def test_t35_whoami_an_nhk_admin_who_is_a_sales_person_and_a_technician_gets_no_office_tab(cleanup):
	user = _make_technician(cleanup, _pcc(cleanup, "NHK Admin"))
	assert _tabs(user) == {"is_technician": True, "is_office": False, "is_sales_person": True}


def test_t35_whoami_a_sales_person_alone_gets_no_office_tab(cleanup):
	assert _tabs(_pcc(cleanup)) == {"is_technician": False, "is_office": False, "is_sales_person": True}


def test_t35_whoami_administrator_is_unchanged(cleanup):
	"""Administrator was never given the Office tab (`is_office` refuses it), and still is not."""
	assert _tabs("Administrator") == {"is_technician": False, "is_office": False, "is_sales_person": False}


def test_t35_a_disabled_sales_person_record_does_not_hide_the_office_tab(cleanup):
	"""The same Sales Person test `is_sales_person` uses: a disabled record is no Sales Person."""
	from test_sales_person import _sales_login

	user, sales_person = _sales_login(cleanup)
	_grant(user, "NHK Admin")
	frappe.db.set_value("Sales Person", sales_person, "enabled", 0)
	frappe.db.commit()
	assert _tabs(user) == {"is_technician": False, "is_office": True, "is_sales_person": False}


def test_t35_the_office_gate_on_the_endpoints_still_lets_an_nhk_admin_who_is_a_sales_person_through(cleanup):
	"""Only what the app is told changes. The endpoints' gate stays the role: an NHK Admin's rights are the
	same as before, on the desk and through the API."""
	from nhk.api.ops import is_office, require_office

	user = _pcc(cleanup, "NHK Admin")
	_as(user, require_office)
	assert is_office(user) is False



# --------------------------------------------------------------------------
# sales_orders: the list
# --------------------------------------------------------------------------

def _list(**kwargs):
	from nhk.api import ops

	return _as(office_only(), ops.sales_orders, **kwargs)


def _every_page(**kwargs):
	names, cursor, pages = [], None, 0
	while True:
		page = _list(cursor=cursor, **kwargs)
		names += [r["name"] for r in page["rows"]]
		pages += 1
		cursor = page["next_cursor"]
		if not cursor:
			return names, pages


def _busy(min_orders, max_orders):
	"""An (Order Type, status) with between `min_orders` and `max_orders` submitted orders."""
	row = frappe.db.sql(
		"""select order_type, status from `tabSales Order` where docstatus = 1
		group by order_type, status having count(*) between %s and %s
		order by count(*) desc limit 1""", (min_orders, max_orders))
	if not row:
		raise AssertionError("no order type and status with %s-%s orders" % (min_orders, max_orders))
	return row[0]


def test_paging_returns_every_order_once_newest_first(cleanup):
	order_type, status = _busy(25, 200)
	names, pages = _every_page(order_type=order_type, status=status, since="all", limit=10)

	expected = frappe.get_all(
		"Sales Order", filters={"docstatus": 1, "order_type": order_type, "status": status},
		order_by="transaction_date desc, name desc", pluck="name")
	assert names == expected, (len(names), len(expected))
	assert pages > 1


def test_status_order_starts_at_the_window_unless_searched_or_all(cleanup):
	from nhk.api.ops import DEFAULT_WINDOW_DAYS

	start = frappe.utils.getdate(frappe.utils.add_days(frappe.utils.today(), -DEFAULT_WINDOW_DAYS))
	windowed = _list(status="Order")
	assert windowed["since"] == str(start), windowed["since"]
	assert all(r["transaction_date"] >= start for r in windowed["rows"])

	everything = _list(status="Order", since="all")
	assert everything["since"] is None
	assert sum(everything["counts"]["order_type"].values()) > sum(windowed["counts"]["order_type"].values())

	old = frappe.db.get_value("Sales Order", {"docstatus": 1, "status": "Order",
											  "transaction_date": ("<", start)}, "name")
	searched = _list(status="Order", search=old)
	assert searched["since"] is None and old in [r["name"] for r in searched["rows"]]


def test_other_lists_start_at_the_beginning(cleanup):
	assert _list()["since"] is None
	assert _list(status="Active")["since"] is None


def test_draft_and_cancelled_orders_are_never_listed(cleanup):
	for docstatus in (0, 2):
		name = frappe.db.get_value("Sales Order", {"docstatus": docstatus}, "name")
		if name:
			assert name not in [r["name"] for r in _list(search=name, since="all")["rows"]], name


def test_search_finds_an_order_by_its_customers_mobile_however_it_is_typed(cleanup):
	order, mobile = frappe.db.sql(
		"""select name, customer_mobile_no from `tabSales Order`
		where docstatus = 1 and customer_mobile_no regexp '^[0-9]{10}$' order by transaction_date desc limit 1""")[0]
	typed = "+91 %s %s" % (mobile[:5], mobile[5:])
	assert order in _every_page(search=typed)[0], typed


def test_search_finds_an_order_by_customer_name_and_by_name(cleanup):
	order, customer = frappe.db.sql(
		"""select name, customer_name from `tabSales Order` where docstatus = 1
		and char_length(trim(customer_name)) > 6 order by transaction_date desc limit 1""")[0]
	assert order in _every_page(search=customer.strip()[:6])[0]
	assert [r["name"] for r in _list(search=order)["rows"]][:1] == [order]


def test_a_percent_sign_in_the_search_is_text_not_a_wildcard(cleanup):
	rows = _list(search="%", since="all")["rows"]
	assert all("%" in r["name"] or "%" in r["customer_name"] for r in rows), [r["name"] for r in rows][:3]


def test_counts_say_what_each_filter_would_show(cleanup):
	order_type, status = _busy(5, 100)
	page = _list(order_type=order_type, since="all")
	assert page["counts"]["status"][status] == len(_every_page(order_type=order_type, status=status, since="all")[0])
	# The Order Type counts ignore the Order Type filter itself.
	assert set(page["counts"]["order_type"]) >= {"Sales", "Service", "Rental"}, page["counts"]["order_type"]


def test_a_row_says_who_has_the_open_visit_and_whether_they_answered(cleanup):
	from test_staff_api import _visit

	order = frappe.db.get_value("Sales Order", {"docstatus": 1, "status": "Active"}, "name")
	visit = _visit(cleanup, response="Pending", sales_order=order)

	row = next(r for r in _list(search=order)["rows"] if r["name"] == order)
	mine = next(v for v in row["open_visits"] if v["name"] == visit)
	assert mine["technician_response"] == "Pending" and mine["technician_id"], mine
	assert isinstance(row["items"], list)
	# Read from the ledger, order by order: the detail carries it, not the list.
	assert "payment_status" not in row


def test_a_rows_open_visit_carries_the_technicians_number(cleanup):
	"""The office taps it to call the technician from the list (V3 ticket 17)."""
	from test_staff_api import _visit

	order = frappe.db.get_value("Sales Order", {"docstatus": 1, "status": "Active"}, "name")
	visit = _visit(cleanup, response="Pending", sales_order=order)
	technician = frappe.db.get_value("Technician Visit Entry", visit, "technician_id")
	frappe.db.set_value("Technician Visit Entry", visit, "technician_mobile_no", "", update_modified=False)

	row = next(r for r in _list(search=order)["rows"] if r["name"] == order)
	mine = next(v for v in row["open_visits"] if v["name"] == visit)
	expected = frappe.db.get_value("Technician Details", technician, "mobile_number")
	assert expected and mine["technician_mobile_no"] == expected, mine


def test_an_expired_cursor_says_so(cleanup):
	try:
		_list(cursor="not a cursor")
	except frappe.ValidationError as exc:
		assert "refresh" in str(exc).lower(), exc
	else:
		raise AssertionError("a broken cursor was accepted")


# --------------------------------------------------------------------------
# sales_order: one order
# --------------------------------------------------------------------------

def test_one_order_has_its_customer_items_what_is_owed_and_its_visits(cleanup):
	from nhk.api import ops, visits

	order = frappe.db.sql(
		"""select sales_order_id from `tabTechnician Visit Entry` v
		join `tabSales Order` so on so.name = v.sales_order_id and so.docstatus = 1
		order by v.creation desc limit 1""")[0][0]
	result = _as(office_only(), ops.sales_order, order)

	o = result["order"]
	assert o["name"] == o["sales_order_id"] == order
	assert o["customer"] and o["items"] and o["order_type"], o
	assert o["payment_status"] in ("Pending", "Paid") and "map_url" in o and "address" in o
	assert not set(o) & {"payment_entries", "journal_entries", "docstatus"}, set(o)
	assert [v["name"] for v in result["visits"]] == [v["name"] for v in visits.for_sales_order(order)]
	assert not set(o) & {"per_billed", "per_delivered", "skip_delivery_note", "has_undelivered_item"}, set(o)


def test_sales_order_returns_pickup_remark_and_reason_when_set_and_none_when_blank(cleanup):
	from nhk.api import ops

	order = frappe.db.get_value("Sales Order", {"docstatus": 1}, "name")
	assert order
	orig = frappe.db.get_value(
		"Sales Order", order, ["pickup_remark", "pickup_reason"], as_dict=True
	)
	try:
		frappe.db.set_value(
			"Sales Order",
			order,
			{
				"pickup_remark": "  Call son before arriving\nBring CPAP bag  ",
				"pickup_reason": "Patient recovered",
			},
			update_modified=False,
		)
		o = _as(office_only(), ops.sales_order, order)["order"]
		assert o["pickup_remark"] == "Call son before arriving\nBring CPAP bag", o
		assert o["pickup_reason"] == "Patient recovered", o

		frappe.db.set_value(
			"Sales Order",
			order,
			{"pickup_remark": "   \n  ", "pickup_reason": ""},
			update_modified=False,
		)
		blank = _as(office_only(), ops.sales_order, order)["order"]
		assert blank["pickup_remark"] is None, blank
		assert blank["pickup_reason"] is None, blank
	finally:
		frappe.db.set_value("Sales Order", order, orig, update_modified=False)


def test_a_draft_order_cannot_be_opened(cleanup):
	from nhk.api import ops

	draft = frappe.db.get_value("Sales Order", {"docstatus": 0}, "name")
	if not draft:
		return
	try:
		_as(office_only(), ops.sales_order, draft)
	except frappe.DoesNotExistError:
		return
	raise AssertionError("a draft order was served")


def test_only_the_office_reads_orders(cleanup):
	from nhk.api import ops

	order = frappe.db.get_value("Sales Order", {"docstatus": 1}, "name")
	assert _refused(technician_only(), ops.sales_orders)
	assert _refused(technician_only(), ops.sales_order, order)


# --------------------------------------------------------------------------
# assign_technician: the first technician on a Sales or Service order
# --------------------------------------------------------------------------
#
# These write to real orders. `assign_technician` never commits -- the request
# does -- so each test rolls back, and `_unchanged` then proves nothing was
# committed part way through.

ASSIGNEE = "NHK-TEC-002"  # test_staff_api.PILOT_TECH


def _queued_pushes():
	"""The `event` of each push waiting for the commit (`nhk.api.notify._deliver`)."""
	from nhk.api import notify

	return [f.args[0] for f in frappe.db.after_commit._functions if getattr(f, "func", None) is notify._deliver]


def _unassigned(order_type):
	"""A recent submitted order the desk would offer Assign Technician on."""
	from nhk.api import ops

	for name in frappe.get_all(
		"Sales Order", filters={"docstatus": 1, "order_type": order_type, "status": "Order"},
		order_by="transaction_date desc", pluck="name", limit=50,
	):
		order = frappe.get_doc("Sales Order", name)
		order.has_undelivered_item = ops._has_undelivered_item(name)
		if not ops._why_not_assign_technician(order) and not frappe.db.exists(
				"Technician Visit Entry", {"sales_order_id": name, "status": "Assigned"}):
			return name
	raise AssertionError("no %s order to assign on this site" % order_type)


def _assign(order, **kwargs):
	from nhk.api import ops

	kwargs.setdefault("technician_id", ASSIGNEE)
	kwargs.setdefault("technician_category", "Visit")
	return _as(office_only(), ops.assign_technician, order, **kwargs)


def _unchanged(order):
	"""After the rollback: the order is as it was and has no new visit."""
	frappe.db.rollback()
	assert frappe.db.get_value("Sales Order", order, "status") == "Order", "an assignment was committed"
	assert not frappe.db.exists("Technician Visit Entry", {"sales_order_id": order, "status": "Assigned"})


def _refusal(order, **kwargs):
	try:
		_assign(order, **kwargs)
	except frappe.ValidationError as exc:
		return str(exc)
	finally:
		frappe.db.rollback()
	raise AssertionError("assign_technician accepted %s %s" % (order, kwargs))


def test_a_sales_order_gets_an_installation_visit_and_moves_to_technician_assigned(cleanup):
	order = _unassigned("Sales")
	office = office_only()
	technician_user = frappe.db.get_value("Technician Details", ASSIGNEE, "user_mail_id")
	try:
		result = _assign(order, technician_category="Order")

		assert frappe.db.get_value("Sales Order", order, ["status", "custom_technician_id_before_delivered"]) == (
			"Technician Assigned", ASSIGNEE)
		for item in frappe.get_all("Sales Order Item", filters={"parent": order},
								   fields=["child_status", "technician_id_before_deliverd"]):
			assert (item.child_status, item.technician_id_before_deliverd) == ("Technician Assigned", ASSIGNEE), item

		visit = frappe.get_doc("Technician Visit Entry", result["name"])
		assert (visit.type, visit.status, visit.technician_id, visit.technician_category, visit.technician_response) == (
			"Technician Assignment For Sales", "Assigned", ASSIGNEE, "Order", "Pending"), visit.as_dict()
		assert visit.patient_id == frappe.db.get_value("Sales Order", order, "customer")
		assert visit.owner == visit.assigned_by == office, (visit.owner, visit.assigned_by)
		assert visit.charges, "the slab did not price the visit"
		assert frappe.db.get_value("DocShare", {"share_doctype": "Technician Visit Entry", "share_name": visit.name,
												"user": technician_user}, "write") == 1
		for doctype, name in (("Technician Visit Entry", visit.name), ("Sales Order", order)):
			assert frappe.db.exists("Comment", {"reference_doctype": doctype, "reference_name": name,
												"content": ("like", "%assigned by%from the app%")}), doctype
		assert result["order_status"] == "Technician Assigned" and result["technician_response"] == "Pending"
	finally:
		_unchanged(order)


def test_a_service_order_gets_a_service_visit(cleanup):
	order = _unassigned("Service")
	try:
		result = _assign(order)
		assert result["type"] == "Technician Assignment For Service"
		assert frappe.db.get_value("Sales Order", order, "status") == "Technician Assigned"
	finally:
		_unchanged(order)


def test_a_date_and_slot_schedule_the_visit_and_none_leaves_it_unscheduled(cleanup):
	order = _unassigned("Sales")
	tomorrow = frappe.utils.add_days(frappe.utils.today(), 1)
	try:
		result = _assign(order, scheduled_date=tomorrow, slot="Evening")
		assert str(result["scheduled_datetime"]) == "%s 17:00:00" % tomorrow and result["slot"] == "Evening", result
	finally:
		_unchanged(order)
	try:
		result = _assign(order)
		assert result["scheduled_datetime"] is None and result["slot"] is None, result
	finally:
		_unchanged(order)


def test_the_technician_is_pushed_once_the_assignment_commits(cleanup):
	order = _unassigned("Sales")
	frappe.flags.nhk_mute_notifications = False
	try:
		_assign(order)
		queued = _queued_pushes()
		assert "assigned" in queued, queued
	finally:
		frappe.flags.nhk_mute_notifications = True
		_unchanged(order)  # the rollback drops the queued push with it


def test_assign_technician_is_refused_where_the_desk_does_not_offer_it(cleanup):
	rental = frappe.db.get_value("Sales Order", {"docstatus": 1, "order_type": "Rental", "status": "Active"}, "name")
	assert "Sales and Service" in _refusal(rental)

	assigned = frappe.db.get_value("Sales Order", {"docstatus": 1, "order_type": "Sales",
												   "status": "Technician Assigned"}, "name")
	assert "Reassign" in _refusal(assigned)


def test_assign_technician_needs_a_category_a_technician_with_a_login_and_no_past_date(cleanup):
	order = _unassigned("Sales")
	assert "category" in _refusal(order, technician_category="")
	assert "category" in _refusal(order, technician_category="No Such Category")

	no_login = frappe.db.get_value("Technician Details", {"user_mail_id": ("is", "not set")}, "name")
	if no_login:
		assert "app login" in _refusal(order, technician_id=no_login)
	assert "past" in _refusal(order, scheduled_date=frappe.utils.add_days(frappe.utils.today(), -1))
	_unchanged(order)


def test_an_order_with_an_open_visit_already_is_not_given_a_second(cleanup):
	from test_staff_api import _visit

	order = _unassigned("Sales")
	try:
		existing = _visit(cleanup, response="Pending", sales_order=order, type_="Technician Assignment For Sales")
		assert existing in _refusal(order)
	finally:
		frappe.db.rollback()


def test_only_the_office_assigns(cleanup):
	from nhk.api import ops

	order = _unassigned("Sales")
	assert _refused(technician_only(), ops.assign_technician, order, ASSIGNEE, "Visit")
	_unchanged(order)


def test_the_list_and_the_detail_offer_assign_technician_where_it_applies(cleanup):
	from nhk.api import ops

	order = _unassigned("Service")
	row = next(r for r in _list(search=order)["rows"] if r["name"] == order)
	assert row["actions"] == ["assign_technician"], row["actions"]
	assert not set(row) & {"per_billed", "has_undelivered_item"}, set(row)

	detail = _as(office_only(), ops.sales_order, order)
	choice = detail["assign"]["assign_technician"]
	assert detail["actions"] == ["assign_technician"]
	assert choice["visit_type"] == "Technician Assignment For Service"
	assert {"Order", "Visit"} <= set(choice["categories"]) and choice["slots"] == ["Morning", "Afternoon", "Evening"]

	finished = frappe.db.get_value("Sales Order", {"docstatus": 1, "order_type": "Rental",
												   "status": "Submitted to Office"}, "name")
	finished_detail = _as(office_only(), ops.sales_order, finished)
	assert finished_detail["actions"] == [] and finished_detail["assign"] == {}


def test_the_core_assign_functions_still_write_what_the_copy_writes(cleanup):
	"""`ops.assign_technician` copies the fork's `assign_technician` and
	`assign_technician_service` (`docs/core-modifications.md`). If an ERPNext merge
	changes what they write, the copy has to change too; this is the alarm."""
	import inspect

	from erpnext.selling.doctype.sales_order import sales_order as core

	for fn, visit_type in ((core.assign_technician, "Technician Assignment For Sales"),
						   (core.assign_technician_service, "Technician Assignment For Service")):
		source = inspect.getsource(fn)
		for written in ("custom_technician_id_before_delivered", "'Technician Assigned'", "child_status",
						"technician_id_before_deliverd", "create_technician_portal_entry", visit_type):
			assert written in source, "%s no longer writes %s" % (fn.__name__, written)


# --------------------------------------------------------------------------
# pickups and assign_pickup
# --------------------------------------------------------------------------
#
# Real rental orders, through `test_pickup`'s fixtures: `_order` snapshots the
# order and item fields a pickup writes and puts them back; `_forget_office_pickup`
# registers what `assign_pickup` created.

def _rental(cleanup, status="Active"):
	from test_pickup import _order

	return _order(cleanup, status=status)


def _delivered(cleanup, so, category="Order"):
	from test_pickup import _delivery

	return _delivery(cleanup, so, category=category)


def _forget_office_pickup(cleanup, so):
	"""Register the pickup visits `assign_pickup` made on `so`, and their comments.

	`_rental` picks an order with no open pickup, so every open one is the test's.
	"""
	frappe.set_user("Administrator")
	visits = frappe.get_all("Technician Visit Entry", filters={
		"sales_order_id": so, "type": "Pickup", "status": "Assigned"}, pluck="name")
	for doctype, names in (("Sales Order", [so]), ("Technician Visit Entry", visits)):
		if names:
			for name in frappe.get_all("Comment", filters={
					"reference_doctype": doctype, "reference_name": ("in", names),
					"content": ("like", "Pickup assigned%")}, pluck="name"):
				cleanup.add("Comment", name)
	for name in visits:
		cleanup.add("Technician Visit Entry", name)


def _assign_pickup(cleanup, so, **kwargs):
	from nhk.api import ops

	kwargs.setdefault("technician_id", ASSIGNEE)
	kwargs.setdefault("pickup_reason", "Patient recovered")
	try:
		return _as(office_only(), ops.assign_pickup, so, **kwargs)
	finally:
		_forget_office_pickup(cleanup, so)


def _pickup_refusal(cleanup, so, **kwargs):
	try:
		_assign_pickup(cleanup, so, **kwargs)
	except frappe.ValidationError as exc:
		return str(exc)
	raise AssertionError("assign_pickup accepted %s %s" % (so, kwargs))


def _board(group, **kwargs):
	from nhk.api import ops

	rows, cursor = [], None
	while True:
		page = _as(office_only(), ops.pickups, group=group, cursor=cursor, **kwargs)
		rows += page["rows"]
		cursor = page["next_cursor"]
		if not cursor:
			return rows, page["counts"]


def _tabs_of(so):
	"""Every Pickups tab that lists `so`, and its row on the first."""
	from nhk.api.ops import PICKUP_TABS

	tabs, found = [], None
	for tab in PICKUP_TABS:
		row = next((r for r in _board(tab, search=so)[0] if r["sales_order_id"] == so), None)
		if row:
			tabs.append(tab)
			found = found or row
	return tabs, found


def _tab_of(so):
	"""The tab of the pickup's own state that lists `so` (To Assign or Assigned), and its row: With Patient,
	which lists both, is left out."""
	tabs, row = _tabs_of(so)
	own = [tab for tab in tabs if tab != "With Patient"]
	assert len(own) <= 1, tabs
	return (own[0], row) if own else (None, None)


def _open_pickup_orders():
	return set(frappe.get_all("Technician Visit Entry", filters={"type": "Pickup", "status": "Assigned"},
							  pluck="sales_order_id"))


def test_with_patient_is_every_order_to_assign_or_assigned(cleanup):
	"""V3 ticket 38: With Patient is To Assign + Assigned. To Assign and Assigned share no order."""
	boards = {}
	for tab in ("To Assign", "With Patient", "Assigned"):
		rows, counts = _board(tab, limit=50)
		assert len(rows) == counts[tab], (tab, len(rows), counts[tab])
		boards[tab] = [r["sales_order_id"] for r in rows]
	assert not set(boards["To Assign"]) & set(boards["Assigned"])
	assert sorted(boards["With Patient"]) == sorted(boards["To Assign"] + boards["Assigned"]), (
		len(boards["With Patient"]), len(boards["To Assign"]), len(boards["Assigned"]))
	assert counts["With Patient"] == counts["To Assign"] + counts["Assigned"], counts


def test_every_order_ready_for_pickup_is_with_the_patient_and_no_other_unless_its_pickup_is_out(cleanup):
	"""V3 ticket 38: the board lists every rental marked Ready for Pickup, and of the others only those a
	technician has the pickup of."""
	from nhk.api.ops import PICKUP_ORDER_STATUSES

	rows, _counts = _board("With Patient", limit=50)
	shown = {r["sales_order_id"]: r for r in rows}
	ready = set(frappe.get_all("Sales Order", filters={
		"docstatus": 1, "order_type": "Rental", "status": "Ready for Pickup"}, pluck="name"))
	assert ready <= set(shown), sorted(ready - set(shown))
	out = _open_pickup_orders()
	strays = [so for so, r in shown.items() if r["order_status"] != "Ready for Pickup" and so not in out]
	assert not strays, strays
	assert all(r["order_status"] in PICKUP_ORDER_STATUSES for r in rows)


def test_with_patient_is_soonest_end_date_first(cleanup):
	rows, _counts = _board("With Patient", limit=100)
	ends = [str(r["end_date"]) for r in rows if r["end_date"]]
	assert ends == sorted(ends)


def test_an_active_rental_not_ready_for_pickup_is_on_no_tab(cleanup):
	"""V3 ticket 38: an Active rental nobody marked Ready for Pickup is off the board; the order still offers
	Assign Pickup."""
	from nhk.api import ops

	so = _rental(cleanup)
	_delivered(cleanup, so)
	assert _tabs_of(so) == ([], None)
	assert "assign_pickup" in _as(office_only(), ops.sales_order, so)["actions"]


def test_a_rental_ready_for_pickup_is_to_assign_and_with_the_patient(cleanup):
	so = _rental(cleanup, status="Ready for Pickup")
	_delivered(cleanup, so)
	tabs, row = _tabs_of(so)
	assert tabs == ["To Assign", "With Patient"], tabs
	assert row["group"] == "To Assign" and row["actions"] == ["assign_pickup"], row
	assert row["is_sleep_study"] is False


def test_assigning_a_pickup_readies_the_order_with_the_reason_the_office_picked(cleanup):
	so = _rental(cleanup)
	_delivered(cleanup, so, category="Order")
	office = office_only()

	result = _assign_pickup(cleanup, so, pickup_reason="Patient recovered", pickup_remark="Called, collect after 4pm",
							slot="Afternoon")

	assert frappe.db.get_value("Sales Order", so, ["status", "pickup_reason", "pickup_remark",
												   "custom_technician_id_pickup"]) == (
		"Ready for Pickup", "Patient recovered", "Called, collect after 4pm", ASSIGNEE)
	for item in frappe.get_all("Sales Order Item", filters={"parent": so},
							   fields=["child_status", "pickup_reason", "pickup_remark"]):
		assert (item.child_status, item.pickup_reason, item.pickup_remark) == (
			"Ready for Pickup", "Patient recovered", "Called, collect after 4pm"), item

	visit = frappe.get_doc("Technician Visit Entry", result["name"])
	assert (visit.type, visit.technician_id, visit.technician_category, visit.slot, visit.technician_response) == (
		"Pickup", ASSIGNEE, "Order", "Afternoon", "Pending"), visit.as_dict()
	assert visit.owner == visit.assigned_by == office
	assert result["order_status"] == "Ready for Pickup"
	assert _tabs_of(so)[0] == ["With Patient", "Assigned"]


def test_a_pickup_without_a_remark_says_who_assigned_it_from_the_app(cleanup):
	so = _rental(cleanup)
	_delivered(cleanup, so)
	_assign_pickup(cleanup, so)
	assert "from the app" in frappe.db.get_value("Sales Order", so, "pickup_remark")


def test_a_pickup_needs_a_reason_from_the_list(cleanup):
	so = _rental(cleanup)
	_delivered(cleanup, so)
	assert "picked up" in _pickup_refusal(cleanup, so, pickup_reason="")
	assert "picked up" in _pickup_refusal(cleanup, so, pickup_reason="Because")
	assert frappe.db.get_value("Sales Order", so, "status") == "Active"


def test_an_order_whose_pickup_is_out_is_not_given_another(cleanup):
	so = _rental(cleanup)
	_delivered(cleanup, so)
	first = _assign_pickup(cleanup, so)
	assert first["name"] in _pickup_refusal(cleanup, so, technician_id="NHK-TEC-003")
	assert "assign_pickup" not in _tab_of(so)[1]["actions"]


def test_a_rejected_pickup_goes_back_to_to_assign(cleanup):
	from nhk.api import staff
	from test_staff_api import OTHER_USER

	so = _rental(cleanup)
	_delivered(cleanup, so)
	result = _assign_pickup(cleanup, so, technician_id="NHK-TEC-003")
	frappe.set_user(OTHER_USER)
	try:
		staff.reject_job(result["name"], "Feeling unwell")
	finally:
		frappe.set_user("Administrator")

	tabs, row = _tabs_of(so)
	assert tabs == ["To Assign", "With Patient"] and row["pickup"]["technician_response"] == "Rejected", (
		tabs, row and row["pickup"])
	# The pickup visit still exists: it is reassigned (issue 05), not assigned again.
	assert "assign_pickup" not in row["actions"]


def test_an_order_with_no_delivery_needs_the_category_picked(cleanup):
	so = _rental(cleanup)
	if frappe.db.exists("Technician Visit Entry", {"sales_order_id": so, "type": "Delivery"}):
		return  # the borrowed order has a real delivery; nothing to show
	assert "category" in _pickup_refusal(cleanup, so)
	assert _assign_pickup(cleanup, so, technician_category="Visit")["name"]


def test_the_detail_offers_the_reasons_and_the_deliverys_category(cleanup):
	from nhk.api import ops

	so = _rental(cleanup)
	_delivered(cleanup, so, category="Sleep Study Level 1")
	detail = _as(office_only(), ops.sales_order, so)
	choice = detail["assign"]["assign_pickup"]
	assert "assign_pickup" in detail["actions"]
	assert "Patient recovered" in choice["reasons"] and "" not in choice["reasons"]
	assert choice["default_category"] == "Sleep Study Level 1"
	assert choice["reason_required"] is False, "the desk asks no reason for a sleep study"
	assert choice["default_date"] == str(frappe.utils.add_days(frappe.utils.today(), 1))


def test_only_the_office_sees_and_assigns_pickups(cleanup):
	from nhk.api import ops

	so = _rental(cleanup)
	assert _refused(technician_only(), ops.pickups)
	assert _refused(technician_only(), ops.assign_pickup, so, ASSIGNEE, "Patient recovered")
	assert frappe.db.get_value("Sales Order", so, "status") == "Active"


# --------------------------------------------------------------------------
# today, open_visits, attention, technicians, reassign_visit, reschedule
# --------------------------------------------------------------------------

OTHER = "NHK-TEC-003"  # test_staff_api.OTHER_TECH


def _open_visit(cleanup, response="Pending", type_="Delivery", hours_old=0):
	"""A visit on a real order that is still running, so the office's lists show it.

	Reassignment writes the technician onto the order; its fields are snapshot
	and handed back, as `test_assignment._visit` does.
	"""
	from test_office import _order
	from test_staff_api import _visit

	so = _order()
	for field in ("custom_technician_id_before_delivered", "custom_technician_id_pickup"):
		cleanup.restore("Sales Order", so, field)
	for item in frappe.get_all("Sales Order Item", filters={"parent": so}, pluck="name"):
		for field in ("technician_id_before_deliverd", "technician_id_after_delivered"):
			cleanup.restore("Sales Order Item", item, field)

	name = _visit(cleanup, response=response, type_=type_, sales_order=so)
	if response == "Rejected":
		frappe.db.set_value("Technician Visit Entry", name, "rejection_reason", "Bike Service")
	if hours_old:
		frappe.db.set_value("Technician Visit Entry", name, "creation",
							frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-hours_old),
							update_modified=False)
	return name


def _forget_comments(cleanup, visit):
	for name in frappe.get_all("Comment", filters={"reference_doctype": "Technician Visit Entry",
												   "reference_name": visit}, pluck="name"):
		cleanup.add("Comment", name)


def _office(fn, *args, **kwargs):
	return _as(office_only(), fn, *args, **kwargs)


def _row(rows, visit):
	return next((r for r in rows if r["name"] == visit), None)


def test_the_day_carries_the_phones_actions(cleanup):
	from nhk.api import ops

	open_visit = _open_visit(cleanup, response="Pending")
	done = _open_visit(cleanup, response="Accepted")
	frappe.db.set_value("Technician Visit Entry", done, {"status": "Delivered",
														 "completed_at": frappe.utils.now_datetime()})
	rows = _office(ops.today)["rows"]
	assert _row(rows, open_visit)["actions"] == ["reassign", "reschedule"]
	assert _row(rows, done)["actions"] == []


def test_reassigning_hands_the_visit_over_unanswered_and_pushes_the_new_technician(cleanup):
	from nhk.api import ops

	visit = _open_visit(cleanup, response="Rejected")
	frappe.flags.nhk_mute_notifications = False
	try:
		result = _office(ops.reassign_visit, visit, OTHER)
		queued = _queued_pushes()
	finally:
		# Clear the push before anything commits: OTHER is a real person.
		frappe.db.after_commit.reset()
		frappe.flags.nhk_mute_notifications = True
		_forget_comments(cleanup, visit)

	assert result["moved"] is True and result["technician_response"] == "Pending", result
	assert frappe.db.get_value("Technician Visit Entry", visit, ["technician_id", "rejection_reason"]) == (OTHER, None)
	assert "assigned" in queued, queued
	assert _row(_office(ops.open_visits, "rejected")["rows"], visit) is None


def test_a_visit_someone_has_arrived_at_is_moved_from_the_desk(cleanup):
	from nhk.api import ops, staff
	from test_staff_api import PILOT_USER

	visit = _open_visit(cleanup, response="Accepted")
	frappe.set_user(PILOT_USER)
	cleanup.add("Technician Check In", staff.start_duty()["name"])
	cleanup.add("Technician Check In", staff.check_in(visit, latitude=12.9, longitude=77.5)["name"])
	frappe.set_user("Administrator")

	assert _row(_office(ops.today)["rows"], visit)["actions"] == ["reschedule"]
	try:
		_office(ops.reassign_visit, visit, OTHER)
	except frappe.ValidationError as exc:
		assert "desk" in str(exc), exc
	else:
		raise AssertionError("a visit someone is at was moved from the phone")
	finally:
		_forget_comments(cleanup, visit)
	assert frappe.db.get_value("Technician Visit Entry", visit, "technician_id") == ASSIGNEE


def test_a_visit_cannot_go_to_a_technician_with_no_login(cleanup):
	from nhk.api import ops

	no_login = frappe.db.get_value("Technician Details", {"user_mail_id": ("is", "not set")}, "name")
	if not no_login:
		return
	visit = _open_visit(cleanup)
	try:
		_office(ops.reassign_visit, visit, no_login)
	except frappe.ValidationError as exc:
		assert "app login" in str(exc), exc
	else:
		raise AssertionError("reassigned to a technician who cannot see it")


def test_rescheduling_moves_the_visit_to_the_slot_on_that_day(cleanup):
	from nhk.api import ops

	visit = _open_visit(cleanup)
	tomorrow = frappe.utils.add_days(frappe.utils.today(), 1)
	result = _office(ops.reschedule, visit, tomorrow, "Evening")
	assert (str(result["scheduled_datetime"]), result["slot"]) == ("%s 17:00:00" % tomorrow, "Evening"), result
	assert str(frappe.db.get_value("Technician Visit Entry", visit, "scheduled_datetime")) == "%s 17:00:00" % tomorrow


def test_rescheduling_refuses_the_past_and_a_closed_visit(cleanup):
	from nhk.api import ops

	visit = _open_visit(cleanup)
	for args in ((visit, frappe.utils.add_days(frappe.utils.today(), -1), "Morning"),):
		try:
			_office(ops.reschedule, *args)
		except frappe.ValidationError as exc:
			assert "past" in str(exc), exc
		else:
			raise AssertionError("rescheduled into the past")

	frappe.db.set_value("Technician Visit Entry", visit, "status", "Delivered")
	try:
		_office(ops.reschedule, visit, frappe.utils.add_days(frappe.utils.today(), 1))
	except frappe.ValidationError as exc:
		assert "Delivered" in str(exc), exc
	else:
		raise AssertionError("a delivered visit was rescheduled")


def test_rejected_visits_are_listed_whatever_day_they_were_for(cleanup):
	from nhk.api import ops

	old = _open_visit(cleanup, response="Rejected", hours_old=24 * 9)
	frappe.db.set_value("Technician Visit Entry", old, "scheduled_datetime",
						frappe.utils.add_days(frappe.utils.now_datetime(), -9), update_modified=False)
	row = _row(_office(ops.open_visits, "rejected")["rows"], old)
	# Reassign only: a rejected visit needs a technician before a new time, as on the desk.
	assert row and row["rejection_reason"] == "Bike Service" and row["actions"] == ["reassign"], row


def test_unanswered_counts_from_when_the_visit_was_last_given_out(cleanup):
	from nhk.api import ops
	from nhk.api.ops import UNANSWERED_AFTER_HOURS

	stale = _open_visit(cleanup, hours_old=UNANSWERED_AFTER_HOURS + 1)
	fresh = _open_visit(cleanup)
	moved = _open_visit(cleanup, hours_old=UNANSWERED_AFTER_HOURS + 1)
	_office(ops.reassign_visit, moved, OTHER)  # given out again just now
	_forget_comments(cleanup, moved)

	listed = {r["name"] for r in _office(ops.open_visits, "unanswered")["rows"]}
	assert stale in listed and fresh not in listed and moved not in listed, (stale, fresh, moved)


def test_the_office_home_counts_what_each_card_opens(cleanup):
	from nhk.api import ops

	_open_visit(cleanup, response="Rejected")
	counts = _office(ops.attention)
	assert counts["rejected"] == len(_office(ops.open_visits, "rejected")["rows"]) >= 1
	assert counts["unanswered"] == len(_office(ops.open_visits, "unanswered")["rows"])
	assert counts["pickups_to_assign"] == _office(ops.pickups, group="To Assign")["counts"]["To Assign"]
	orders = _office(ops.sales_orders, status="Order")["counts"]["order_type"]
	assert counts["orders_to_assign"] == orders.get("Sales", 0) + orders.get("Service", 0)


def test_technicians_are_the_enabled_logins_on_duty_first_least_busy_next(cleanup):
	from nhk.api import ops
	from test_staff_api import _on_duty

	_open_visit(cleanup)  # ASSIGNEE has one open visit today
	_on_duty(cleanup)     # and is on duty
	frappe.set_user("Administrator")

	rows = _office(ops.technicians)["rows"]
	me = next(r for r in rows if r["technician_id"] == ASSIGNEE)
	assert me["on_duty"] is True and me["open_visits"] >= 1, me
	keys = [(not r["on_duty"], r["open_visits"]) for r in rows]
	assert keys == sorted(keys), keys
	enabled = {u.lower() for u in frappe.get_all("User", filters={"enabled": 1}, pluck="name")}
	for r in rows:
		login = frappe.db.get_value("Technician Details", r["technician_id"], "user_mail_id")
		assert login and login.lower() in enabled, r


def test_order_visits_and_pickups_carry_only_the_phones_actions(cleanup):
	from nhk.api import ops
	from nhk.api.ops import VISIT_ACTIONS

	order = frappe.db.sql("""select sales_order_id from `tabTechnician Visit Entry`
		where status not in ('Assigned') and sales_order_id is not null order by creation desc limit 1""")[0][0]
	for visit in _office(ops.sales_order, order)["visits"]:
		assert set(visit["actions"]) <= set(VISIT_ACTIONS), visit["actions"]

	for row in _board("Assigned")[0]:
		assert row["pickup"]["actions"], row["pickup"]


def test_only_the_office_sees_and_moves_visits(cleanup):
	from nhk.api import ops

	visit = _open_visit(cleanup)
	user = technician_only()
	for fn, args in ((ops.today, ()), (ops.open_visits, ("rejected",)), (ops.attention, ()),
					 (ops.technicians, ()), (ops.reassign_visit, (visit, OTHER)),
					 (ops.reschedule, (visit, frappe.utils.add_days(frappe.utils.today(), 1)))):
		assert _refused(user, fn, *args), fn.__name__
	assert frappe.db.get_value("Technician Visit Entry", visit, "technician_id") == ASSIGNEE


# --------------------------------------------------------------------------
# sleep_study_pickups: the desk block's second group, on the phone
# --------------------------------------------------------------------------

def test_sleep_study_pickups_are_the_desk_blocks_rows_with_actions(cleanup):
	from nhk.api import office, ops

	so = _rental(cleanup, status="Ready for Pickup")
	_delivered(cleanup, so, category="Sleep Study Level 2")
	phone = _office(ops.sleep_study_pickups)
	desk = _office(office.sleep_study_pickups)
	assert [r["sales_order_id"] for r in phone["rows"]] == [r["sales_order_id"] for r in desk["rows"]]
	assert phone["counts"] == desk["counts"]
	row = next(r for r in phone["rows"] if r["sales_order_id"] == so)
	assert row["group"] == "To Assign" and row["actions"] == ["assign_pickup"], row


def test_sleep_study_pickups_leave_out_a_study_not_ready_for_pickup(cleanup):
	"""V3 ticket 38: With Patient is To Assign + Assigned, so a study nobody marked Ready for Pickup is on no
	tab."""
	from nhk.api import ops

	so = _rental(cleanup)
	_delivered(cleanup, so, category="Sleep Study Level 2")
	board = _office(ops.sleep_study_pickups)
	assert so not in [r["sales_order_id"] for r in board["rows"]]
	counts = board["counts"]
	assert counts["With Patient"] == counts["To Assign"] + counts["Assigned"] == len(board["rows"]), (
		counts, len(board["rows"]))


def test_a_sleep_study_pickup_needs_no_reason_and_gets_the_studys(cleanup):
	from nhk.api import ops

	so = _rental(cleanup)
	_delivered(cleanup, so, category="Sleep Study Level 2")
	result = _assign_pickup(cleanup, so, pickup_reason=None, technician_id="NHK-TEC-003")
	assert frappe.db.get_value("Sales Order", so, ["status", "pickup_reason"]) == ("Ready for Pickup", "Other Reason")
	assert frappe.db.get_value("Sales Order", so, "pickup_remark").startswith("Sleep study complete")

	row = next(r for r in _office(ops.sleep_study_pickups)["rows"] if r["sales_order_id"] == so)
	assert row["group"] == "Assigned" and row["actions"] == [], row
	assert row["pickup"]["name"] == result["name"]
	assert row["pickup"]["actions"] == ["reassign", "reschedule"], row["pickup"]


def test_any_other_rental_still_needs_a_reason(cleanup):
	so = _rental(cleanup)
	_delivered(cleanup, so, category="Order")
	assert "picked up" in _pickup_refusal(cleanup, so, pickup_reason=None)


def test_only_the_office_sees_sleep_study_pickups(cleanup):
	from nhk.api import ops

	assert _refused(technician_only(), ops.sleep_study_pickups)


# --------------------------------------------------------------------------
# month and shortcuts: the Office tab's three pills
# --------------------------------------------------------------------------

def _all_of(**kwargs):
	names, cursor = [], None
	while True:
		page = _list(cursor=cursor, limit=100, **kwargs)
		names += [r["name"] for r in page["rows"]]
		cursor = page["next_cursor"]
		if not cursor:
			return names, page


def test_three_shortcuts_each_counting_what_it_opens(cleanup):
	for month in ("2026-09", frappe.utils.today()[:7]):
		page = _list(month=month)
		assert [(sh["key"], sh["period"]) for sh in page["shortcuts"]] == [
			("to_assign", "Month"), ("pickups_due", "Month"), ("total", "Month")], page["shortcuts"]
		assert page["month"] == month
		for sh in page["shortcuts"]:
			names, _last = _all_of(month=month, shortcut=sh["key"])
			assert len(names) == len(set(names)) == sh["count"], (month, sh, len(names))


def test_pickups_due_soonest_first_overdue_only_this_month(cleanup):
	from nhk.api.ops import PICKUP_ORDER_STATUSES

	this_month = frappe.utils.today()[:7]
	start = frappe.utils.getdate(this_month + "-01")
	names, _ = _all_of(month=this_month, shortcut="pickups_due")
	rows = {r.name: r for r in frappe.get_all("Sales Order", filters={"name": ("in", names or [""])},
											   fields=["name", "order_type", "status", "end_date"])}
	ends = [rows[n].end_date for n in names]
	assert ends == sorted(ends), "not soonest first"
	assert all(rows[n].order_type == "Rental" and rows[n].status in PICKUP_ORDER_STATUSES for n in names)
	overdue = frappe.db.count("Sales Order", {"docstatus": 1, "order_type": "Rental",
											  "status": ("in", PICKUP_ORDER_STATUSES), "end_date": ("<", start)})
	assert sum(e < start for e in ends) == overdue, "this month should include overdue pickups"

	past, _ = _all_of(month="2026-08", shortcut="pickups_due")
	past_ends = frappe.get_all("Sales Order", filters={"name": ("in", past or [""])}, pluck="end_date")
	assert all(str(e)[:7] == "2026-08" for e in past_ends), "another month shows only what fell due in it"


def test_hand_set_filters_stay_inside_the_month(cleanup):
	names, page = _all_of(month="2026-09", order_type="Rental")
	dates = frappe.get_all("Sales Order", filters={"name": ("in", names or [""])},
						   fields=["transaction_date", "order_type"])
	assert all(str(d.transaction_date)[:7] == "2026-09" and d.order_type == "Rental" for d in dates)
	assert page["counts"]["order_type"], "the filter sheet still gets its counts"


def test_a_month_must_look_like_a_month(cleanup):
	try:
		_list(month="October")
	except frappe.ValidationError as exc:
		assert "2026-10" in str(exc), exc
	else:
		raise AssertionError("a malformed month was accepted")



# --------------------------------------------------------------------------
# demo bug fixes before go-live (V3 ticket 18)
# --------------------------------------------------------------------------

DEMO_MONTH = "2026-12"


def _rows_of(**kwargs):
	rows, cursor = [], None
	while True:
		page = _list(cursor=cursor, limit=100, **kwargs)
		rows += page["rows"]
		cursor = page["next_cursor"]
		if not cursor:
			return rows, page


def test_every_pill_counts_the_month_shown_and_no_other(cleanup):
	from frappe.utils import add_days, get_last_day, getdate

	for month in ("2026-11", DEMO_MONTH):
		page = _list(month=month)
		assert [(sh["key"], sh["period"]) for sh in page["shortcuts"]] == [
			("to_assign", "Month"), ("pickups_due", "Month"), ("total", "Month")], page["shortcuts"]
		start = getdate(month + "-01")
		end = add_days(get_last_day(start), 1)
		in_month = frappe.db.count("Sales Order", {"docstatus": 1, "transaction_date": ("between", (start, add_days(end, -1)))})
		total = next(sh for sh in page["shortcuts"] if sh["key"] == "total")
		assert total["count"] == in_month, (month, total, in_month)

		names, _ = _all_of(month=month, shortcut="to_assign")
		dates = frappe.get_all("Sales Order", filters={"name": ("in", names or [""])}, pluck="transaction_date")
		assert all(start <= d < end for d in dates), (month, "a To assign order from another month")

	# The demo's case: a 12 Dec order is in December's Total, never November's.
	november, _ = _all_of(month="2026-11", shortcut="total")
	assert not [n for n in november if frappe.db.get_value("Sales Order", n, "transaction_date") >= getdate("2026-12-01")]


def test_the_to_assign_pill_lists_exactly_the_rows_with_the_to_assign_badge(cleanup):
	rows, _ = _rows_of(month=DEMO_MONTH)
	badged = sorted(r["name"] for r in rows if r["to_assign"])
	pill, page = _rows_of(month=DEMO_MONTH, shortcut="to_assign")
	assert sorted(r["name"] for r in pill) == badged, (len(pill), len(badged))
	assert next(sh["count"] for sh in page["shortcuts"] if sh["key"] == "to_assign") == len(badged)
	# The badge is the work waiting for a Technician: a first technician, or a pickup that is due and not out.
	for row in rows:
		due_pickup = row["status"] == "Ready for Pickup" and not any(
			v["type"] == "Pickup" and v["technician_response"] != "Rejected" for v in row["open_visits"])
		assert row["to_assign"] == ("assign_technician" in row["actions"] or due_pickup), row["name"]


def test_a_ready_for_pickup_order_is_to_assign_and_an_active_one_is_not(cleanup):
	so = _rental(cleanup, status="Ready for Pickup")
	month = str(frappe.db.get_value("Sales Order", so, "transaction_date"))[:7]
	row = next(r for r in _list(month=month, search=so)["rows"] if r["name"] == so)
	assert row["to_assign"] is True and row["actions"] == ["assign_pickup"], row

	frappe.db.set_value("Sales Order", so, "status", "Active", update_modified=False)
	row = next(r for r in _list(month=month, search=so)["rows"] if r["name"] == so)
	# Still assignable for pickup (B4), but nothing is waiting on the office.
	assert row["to_assign"] is False and row["actions"] == ["assign_pickup"], row


def test_the_filter_sheet_counts_the_month_under_any_pill(cleanup):
	for shortcut in ("total", "to_assign", "pickups_due"):
		page = _list(month=DEMO_MONTH, shortcut=shortcut)
		by_type = page["counts"]["order_type"]
		total = next(sh["count"] for sh in page["shortcuts"] if sh["key"] == "total")
		assert sum(by_type.values()) == total, (shortcut, by_type, total)
		assert sum(page["counts"]["status"].values()) == total, (shortcut, page["counts"]["status"])
		assert by_type == _list(month=DEMO_MONTH)["counts"]["order_type"], shortcut


def test_office_rows_and_the_order_carry_the_revenue_reports_kind(cleanup):
	from nhk.api import ops
	from nhk.nhk.report.sales_person_doctor_monthly import sales_person_doctor_monthly as report

	rows, _ = _rows_of(month=DEMO_MONTH, order_type="Rental")
	assert rows and all(r["kind"] in report.KINDS for r in rows), {r["kind"] for r in rows}
	reported = {o.name: o.kind for o in report.orders({"month": "December", "year": 2026},
		report.SALES_PERSON, report.ALL)}
	assert all(r["kind"] == reported[r["name"]] for r in rows if r["name"] in reported)
	studies = [r for r in rows if r["kind"] == report.SLEEP_STUDY]
	assert studies, "no sleep study rental in December on this site"
	assert _as(office_only(), ops.sales_order, studies[0]["name"])["order"]["kind"] == report.SLEEP_STUDY


def test_a_partially_closed_rental_is_assignable_from_the_orders_list(cleanup):
	"""V3 ticket 18 (B4). Since V3 ticket 38 it is off the Pickups board until it is marked Ready for Pickup, as
	an Active rental is."""
	so = _rental(cleanup, status="Partially Closed")
	assert _tabs_of(so) == ([], None)
	month = str(frappe.db.get_value("Sales Order", so, "transaction_date"))[:7]
	listed = next(r for r in _list(month=month, search=so)["rows"] if r["name"] == so)
	assert listed["actions"] == ["assign_pickup"], listed


def test_pickups_due_takes_every_rental_out_with_a_patient(cleanup):
	from nhk.api import ops

	so = _rental(cleanup, status="Active")
	end = frappe.utils.add_days(frappe.utils.today(), 2)
	cleanup.restore("Sales Order", so, "end_date")
	frappe.db.set_value("Sales Order", so, "end_date", end, update_modified=False)
	names, _ = _all_of(month=frappe.utils.today()[:7], shortcut="pickups_due")
	assert so in names, "an Active rental ending this month is not in Pickups due"
	statuses = set(frappe.get_all("Sales Order", filters={"name": ("in", names)}, pluck="status"))
	assert statuses <= set(ops.PICKUP_ORDER_STATUSES), statuses


# --------------------------------------------------------------------------
# V3 ticket 40: the Pickups board reads only the orders it shows
# --------------------------------------------------------------------------

#: The Pickups board's orders before V3 ticket 40: every rental out with a patient, each with its latest
#: delivery, read whether or not it is on a tab.
_OLD_PICKUPS = """select so.name as sales_order_id, so.status as order_status, d.name as delivery_visit,
		d.technician_category
	from `tabSales Order` so
	left join `tabTechnician Visit Entry` d on d.name = (
		select d2.name from `tabTechnician Visit Entry` d2
		where d2.sales_order_id = so.name and d2.type = 'Delivery'
		order by d2.creation desc limit 1)
	where so.docstatus = 1 and so.order_type = 'Rental' and so.status in %(statuses)s"""


def _old_pickup_tabs():
	"""Each tab's orders as the board listed them before V3 ticket 40, in the board's own order."""
	from nhk.api import office, ops

	orders = frappe.db.sql(_OLD_PICKUPS, {"statuses": ops.PICKUP_ORDER_STATUSES}, as_dict=True)
	pickups = office._open_pickups([o.sales_order_id for o in orders])
	tabs = {tab: [] for tab in ops.PICKUP_TABS}
	for order in orders:
		pickup = pickups.get(order.sales_order_id)
		tab = office.pickup_group(order.order_status, pickup)
		if tab:
			row = (order.sales_order_id, tab, order.delivery_visit, order.technician_category, pickup and pickup.name)
			tabs[tab].append(row)
			tabs[office.WITH_PATIENT].append(row)
	return {tab: sorted(rows) for tab, rows in tabs.items()}


def test_the_pickups_board_shows_the_same_rows_as_before(cleanup):
	"""V3 ticket 40: each tab lists exactly the orders it listed before, with the same delivery and pickup and
	the same counts: every kind of rental (`test_pickup._every_kind_of_rental`), and every real order on this
	site."""
	from test_pickup import _every_kind_of_rental

	from nhk.api import ops

	orders = _every_kind_of_rental(cleanup)
	old = _old_pickup_tabs()
	for tab in ops.PICKUP_TABS:
		rows, counts = _board(tab, limit=100)
		got = sorted((r["sales_order_id"], r["group"], r["delivery_visit"], r["technician_category"],
			r["pickup"] and r["pickup"]["name"]) for r in rows)
		assert got == old[tab], (tab, sorted(set(old[tab]) - set(got)), sorted(set(got) - set(old[tab])))
		assert counts == {t: len(old[t]) for t in ops.PICKUP_TABS}, (counts, {t: len(old[t]) for t in old})
	assert orders["active"] not in {row[0] for row in old["With Patient"]}
	assert orders["partly_out"] in {row[0] for row in old["Assigned"]}


def test_the_pickups_board_reads_only_the_orders_it_shows(cleanup):
	"""V3 ticket 40: an Active or Partially Closed rental with no pickup out and not marked Ready for Pickup is
	on no tab, so the board does not read it, nor look up its delivery; a search reads only the orders it
	finds on a tab too."""
	from test_pickup import _every_kind_of_rental, _orders_read

	from nhk.api import ops

	orders = _every_kind_of_rental(cleanup)
	for search in (None, orders["active"]):
		page, read, _query = _orders_read(lambda: _as(office_only(), ops.pickups, group="With Patient",
			limit=100, search=search))
		assert sorted(read) == sorted(r["sales_order_id"] for r in page["rows"]), search
		assert page["counts"]["With Patient"] == len(read), (page["counts"], len(read))
		assert orders["active"] not in read, search
		if search is None:
			assert {orders["ready"], orders["partly_out"]} <= set(read), read


def test_sales_order_returns_order_form_pcc_and_doctor_details(cleanup):
	from nhk.api import ops

	order = frappe.db.get_value("Sales Order", {"docstatus": 1}, "name")
	assert order

	sp_row = frappe.db.sql(
		"""
		select sp.name, coalesce(
			nullif(trim(e.cell_number), ''),
			nullif(trim(u.mobile_no), ''),
			nullif(trim(u.phone), '')
		) as mobile
		from `tabSales Person` sp
		left join `tabEmployee` e on e.name = sp.employee
		left join `tabUser` u on u.name = e.user_id
		where sp.enabled = 1 and sp.is_group = 0
			and coalesce(
				nullif(trim(e.cell_number), ''),
				nullif(trim(u.mobile_no), ''),
				nullif(trim(u.phone), '')
			) is not null
		limit 1
		""",
		as_dict=True,
	)
	assert sp_row
	sp_name, sp_mobile = sp_row[0].name, sp_row[0].mobile

	meta = frappe.get_meta("Sales Order")
	of_fields = [
		f.fieldname
		for f in meta.fields
		if f.fieldname.startswith("custom_of_")
		and f.fieldtype not in ("Section Break", "Column Break", "Tab Break")
	]
	orig_fields = [
		"sales_person",
		"custom_pcc_remarks",
		"custom_referrer_name",
		"custom_referrer_hospital",
		"start_date",
		*of_fields,
	]
	orig = frappe.db.get_value("Sales Order", order, orig_fields, as_dict=True)

	try:
		blank_of = {f: None for f in of_fields}
		frappe.db.set_value(
			"Sales Order",
			order,
			{
				**blank_of,
				"sales_person": sp_name,
				"custom_pcc_remarks": "  Deliver after 6 PM  ",
				"custom_referrer_name": "  Dr. Rao  ",
				"custom_referrer_hospital": "  Fortis  ",
				"start_date": "2026-12-24",
				"custom_of_kind": "Diagnostic Study",
				"custom_of_test": "Sleep Study Test",
				"custom_of_height": "170 cm",
				"custom_of_weight": "74 kg",
				"custom_of_age": "48",
				"custom_of_gender": "Female",
				"custom_of_sleep_time": "23:00:00",
				"custom_of_wake_time": "06:30:00",
				"custom_of_study_date": "2026-12-25",
				"custom_of_symptoms": "Snoring",
			},
			update_modified=False,
		)
		o = _as(office_only(), ops.sales_order, order)["order"]
		assert o["sales_person"] == sp_name, o
		assert o["sales_person_mobile"] == sp_mobile, o
		assert o["pcc_remarks"] == "Deliver after 6 PM", o
		assert o["doctor_name"] == "Dr. Rao", o
		assert o["hospital_name"] == "Fortis", o
		assert o["start_date"] == "2026-12-24", o
		form = o["form"]
		assert form["height"] == "170 cm" and form["weight"] == "74 kg", form
		assert form["sleep_time"] == "11:00 PM" and form["wake_time"] == "6:30 AM", form
		assert form["symptoms"] == "Snoring", form
		assert not any(k.startswith("custom_referrer") for k in o), o
		for forbidden in ("requests", "reminders", "timeline"):
			assert forbidden not in o, (forbidden, o)

		# Blank form -> {}
		frappe.db.set_value(
			"Sales Order",
			order,
			{**blank_of, "sales_person": None, "custom_pcc_remarks": "  "},
			update_modified=False,
		)
		blank = _as(office_only(), ops.sales_order, order)["order"]
		assert blank["form"] == {}, blank
		assert blank["sales_person"] is None and blank["sales_person_mobile"] is None, blank
		assert blank["pcc_remarks"] is None, blank
	finally:
		frappe.db.set_value("Sales Order", order, orig, update_modified=False)

if __name__ == "__main__":
	import harness
	raise SystemExit(harness.run(sys.modules[__name__]))
