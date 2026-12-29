"""Operations' Draft Orders workspace, shipped by this app (V3 ticket 06).

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_draft_orders.py

The workspace and its Custom HTML Block used to live only in the database. Now
they are fixtures (`hooks.fixtures`, filtered to these two names), so a migrate
installs them and puts them back as shipped. The block reads drafts in the
browser through `frappe.desk.reportview.get_list`; these tests make the same call
with the fields the shipped script asks for, as the people who open the page. What
the table shows (PCC Remarks beside the Sales Order ID, tabs, search) is checked in
a browser, not here: see desk-check-draft-orders.js in the ticket 06 evidence.
Which category a draft falls in and which tabs the block shows (V3 ticket 31) are
tested with node in draft_orders_tabs.test.js, beside this file.

The install tests delete the two records and sync the fixtures again, as a
fresh site's migrate would: run them only on a test site.
"""

import json
import os
import re
import sys

import frappe

sys.path.insert(0, __file__.rsplit("/", 1)[0])

from test_ops import _as, office_only
from test_order_form import _sales_users, _submit
from test_sales_person import _sales_login

NAME = "Draft Orders"
#: The doctypes this ticket ships one record of each, named NAME.
SHIPPED = ("Custom HTML Block", "Workspace")
FIXTURES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures")


def _fixture_file(doctype):
	return os.path.join(FIXTURES, frappe.scrub(doctype) + ".json")


def _shipped(doctype):
	"""The records of `doctype` in this app's fixture file, by name."""
	with open(_fixture_file(doctype)) as f:
		return {d["name"]: d for d in json.load(f)}


def _sync():
	"""What `bench migrate` does with these two fixture files.

	Only these two: syncing all of this app's fixtures also re-inserts the `NHK
	Sales` Role Profile, which locks it until a background job has updated its
	users, and a second sync within that minute fails on the lock.
	"""
	from frappe.core.doctype.data_import.data_import import import_doc

	frappe.flags.in_migrate = frappe.flags.in_fixtures = True
	try:
		for doctype in SHIPPED:
			import_doc(_fixture_file(doctype), sort=True)
	finally:
		frappe.flags.in_migrate = frappe.flags.in_fixtures = False
	frappe.clear_cache()


def _whole_record(doctype, name):
	"""Everything the database holds for one record, children included."""
	doc = frappe.get_doc(doctype, name)
	return json.loads(frappe.as_json(doc.as_dict(no_default_fields=False)))


def _modified_of_the_others(doctype):
	"""(name, modified) of every other record of `doctype`."""
	return frappe.get_all(doctype, filters={"name": ("!=", NAME)}, fields=["name", "modified"], order_by="name")


def _page_query():
	"""The arguments the shipped block's script sends to `frappe.db.get_list`.

	The field list is read out of the script itself, so the test makes the call
	the page makes, not a copy of it that could drift.
	"""
	script = _shipped("Custom HTML Block")[NAME]["script"]
	fields = re.search(r"fields:\s*\[(.*?)\]", script, re.S)
	assert fields, "no fields list in the block's script"
	filters = re.search(r"const filters = (\[.*?\]);", script)
	assert filters, "no filters in the block's script"
	return {
		"doctype": "Sales Order",
		"fields": json.dumps(re.findall(r'"([^"]+)"', fields.group(1))),
		"filters": json.dumps(json.loads(filters.group(1))),
		"order_by": "creation desc",
		"limit": 1000,
	}


def _page_rows():
	"""The page's own data call, made as the current user."""
	from frappe.desk.reportview import get_list

	frappe.local.form_dict = frappe._dict(_page_query())
	try:
		return get_list()
	finally:
		frappe.local.form_dict = frappe._dict()


# --------------------------------------------------------------------------
# installed from the app
# --------------------------------------------------------------------------

def test_the_app_ships_this_block_and_workspace(cleanup):
	fixtures = {f["dt"]: f.get("filters") for f in frappe.get_hooks("fixtures", app_name="nhk")}
	for doctype in SHIPPED:
		# Ticket 21's Operations workspace ships beside it (`test_operations_workspace`).
		(field, op, names), = fixtures.get(doctype)
		assert (field, op) == ("name", "in") and NAME in names, (doctype, fixtures.get(doctype))
		assert sorted(_shipped(doctype)) == sorted(names), (doctype, list(_shipped(doctype)))
	workspace = _shipped("Workspace")[NAME]
	blocks = [b["data"]["custom_block_name"] for b in json.loads(workspace["content"]) if b["type"] == "custom_block"]
	assert blocks == [NAME], blocks
	assert [r["custom_block_name"] for r in workspace["custom_blocks"]] == [NAME]


def test_a_migrate_on_a_site_without_them_installs_the_block_and_workspace_as_shipped(cleanup):
	other_blocks, other_workspaces = _modified_of_the_others("Custom HTML Block"), _modified_of_the_others("Workspace")
	frappe.delete_doc("Workspace", NAME, force=True, ignore_permissions=True)
	frappe.delete_doc("Custom HTML Block", NAME, force=True, ignore_permissions=True)
	frappe.db.commit()

	_sync()

	block, shipped_block = _whole_record("Custom HTML Block", NAME), _shipped("Custom HTML Block")[NAME]
	for field in ("html", "script", "style", "private", "roles"):
		assert block[field] == shipped_block[field], field
	workspace, shipped_workspace = _whole_record("Workspace", NAME), _shipped("Workspace")[NAME]
	for field in ("label", "title", "content", "public", "is_hidden", "for_user", "parent_page", "module",
				  "sequence_id", "indicator_color", "roles", "links", "shortcuts", "charts"):
		assert workspace[field] == shipped_workspace[field], (field, workspace[field], shipped_workspace[field])
	assert [r["custom_block_name"] for r in workspace["custom_blocks"]] == [NAME]
	# Nothing else is touched.
	assert _modified_of_the_others("Custom HTML Block") == other_blocks
	assert _modified_of_the_others("Workspace") == other_workspaces


def test_a_second_migrate_changes_nothing_but_the_block_rows_import_time(cleanup):
	_sync()
	before = {d: _whole_record(d, NAME) for d in SHIPPED}
	versions = frappe.db.count("Version", {"ref_doctype": ("in", SHIPPED)})

	_sync()

	after = {d: _whole_record(d, NAME) for d in SHIPPED}
	# A fixture import re-inserts the record and stamps its child rows with the
	# time of the import (Frappe sets only the parent's `modified` back from the
	# file). Here that is the one Workspace Custom Block row; nothing else moves.
	import_times = [(b.pop("modified"), a.pop("modified"))
					for b, a in zip(before["Workspace"]["custom_blocks"], after["Workspace"]["custom_blocks"], strict=True)]
	assert len(import_times) == 1 and import_times[0][1] >= import_times[0][0], import_times
	assert after == before, [d for d in before if after[d] != before[d]]
	assert frappe.db.count("Version", {"ref_doctype": ("in", SHIPPED)}) == versions


def test_a_desk_edit_of_the_block_is_put_back_by_the_next_migrate(cleanup):
	_sync()
	frappe.db.set_value("Custom HTML Block", NAME, "html", "<div>edited in the desk</div>")
	frappe.db.commit()

	_sync()

	assert frappe.db.get_value("Custom HTML Block", NAME, "html") == _shipped("Custom HTML Block")[NAME]["html"]


# --------------------------------------------------------------------------
# what the page reads
# --------------------------------------------------------------------------

def test_operations_read_every_draft_with_its_pcc_remarks(cleanup):
	user = _sales_users(1)[0]
	with_remarks, without = _submit(cleanup, user), _submit(cleanup, user)
	frappe.db.set_value("Sales Order", with_remarks, "custom_pcc_remarks", "Call before noon\nGate code 4411")
	frappe.db.commit()

	rows = {r["name"]: r for r in _as(office_only(), _page_rows)}

	assert rows[with_remarks]["custom_pcc_remarks"] == "Call before noon\nGate code 4411", rows[with_remarks]
	assert rows[without]["custom_pcc_remarks"] is None, rows[without]
	assert len(rows) == frappe.db.count("Sales Order", {"docstatus": 0})


def test_operations_read_which_drafts_are_possible_duplicates(cleanup):
	from nhk.api.order_form import POSSIBLE_DUPLICATE
	from test_order_form import _a_day_ago, _mobile

	user = _sales_users(1)[0]
	mobile = _mobile()
	first = _submit(cleanup, user, mobile=mobile, patient_name="Draft Orders Patient")
	_a_day_ago(first)
	second = _submit(cleanup, user, mobile=mobile, patient_name="Another Patient")  # same phone, new name

	rows = {r["name"]: r for r in _as(office_only(), _page_rows)}

	marks = (rows[first][POSSIBLE_DUPLICATE], rows[second][POSSIBLE_DUPLICATE])
	assert marks == (0, 1), (rows[first], rows[second])


def test_a_sales_person_still_cannot_read_drafts_through_the_page(cleanup):
	user, _sales_person = _sales_login(cleanup)

	assert not frappe.get_doc("User", user).has_desk_access()
	try:
		rows = _as(user, _page_rows)
	except frappe.PermissionError:
		pass
	else:
		raise AssertionError("a Sales Person read %d drafts through the page" % len(rows))


# --------------------------------------------------------------------------
# V3 ticket 40: drafts read through an index
# --------------------------------------------------------------------------

def test_the_page_reads_the_drafts_through_an_index_not_every_order(cleanup):
	"""V3 ticket 40: the page's query finds the drafts by `docstatus` and takes them newest first from the same
	index, so it reads the 16 drafts, not every Sales Order newest first: 93 pages instead of 82,513 on
	nhk-test.local, which live's small buffer pool must read from disk."""
	from frappe.desk.reportview import get_form_params

	assert ["docstatus", "creation"] in _sales_order_indexes().values(), _sales_order_indexes()
	form_dict, frappe.local.form_dict = frappe.local.form_dict, frappe._dict(_page_query())
	try:
		args = get_form_params()
	finally:
		frappe.local.form_dict = form_dict
	query = frappe.get_list(**{**args, "run": 0})
	plan = frappe.db.sql("explain " + query, as_dict=True)
	orders = next(p for p in plan if p["table"] == "tabSales Order")
	assert orders["type"] == "ref" and orders["key"], plan
	assert "filesort" not in (orders["Extra"] or ""), plan
	drafts = frappe.get_all("Sales Order", filters={"docstatus": 0}, pluck="name", limit=0)
	assert sorted({r["name"] for r in _page_rows()}) == sorted(drafts), "the page lists other orders than the drafts"


def test_a_migrate_or_a_fresh_install_adds_the_drafts_index(cleanup):
	from nhk.patches.v3_0 import index_draft_sales_orders as patch

	app = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
	assert "nhk.patches.v3_0.index_draft_sales_orders" in open(os.path.join(app, "patches.txt")).read().split()
	assert "nhk.patches.v3_0.index_draft_sales_orders.execute" in frappe.get_hooks("after_install", app_name="nhk")
	patch.execute()  # a second run changes nothing
	assert list(_sales_order_indexes().values()).count(["docstatus", "creation"]) == 1, _sales_order_indexes()


def _sales_order_indexes():
	"""Each index of `tabSales Order` by name: its columns, in order."""
	indexes = {}
	for row in frappe.db.sql("show index from `tabSales Order`", as_dict=True):
		indexes.setdefault(row.Key_name, []).append((row.Seq_in_index, row.Column_name))
	return {name: [column for _seq, column in sorted(columns)] for name, columns in indexes.items()}


if __name__ == "__main__":
	import harness

	raise SystemExit(harness.run(sys.modules[__name__]))
