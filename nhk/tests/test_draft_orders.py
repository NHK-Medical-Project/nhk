"""Operations' Draft Orders workspace, shipped by this app (V3 ticket 06).

Run:  cd ~/bench-nhk/sites && ../env/bin/python ../apps/nhk/nhk/tests/test_draft_orders.py

The workspace and its Custom HTML Block used to live only in the database. Now
they are fixtures (`hooks.fixtures`, filtered to these two names), so a migrate
installs them and puts them back as shipped. The block reads drafts in the
browser through `frappe.desk.reportview.get_list`; these tests make the same call
with the fields the shipped script asks for, as the people who open the page.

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
FIXTURES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures")


def _shipped(doctype):
	"""The records of `doctype` in this app's fixture file, by name."""
	path = os.path.join(FIXTURES, frappe.scrub(doctype) + ".json")
	with open(path) as f:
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
		for doctype in ("Custom HTML Block", "Workspace"):
			import_doc(os.path.join(FIXTURES, frappe.scrub(doctype) + ".json"), sort=True)
	finally:
		frappe.flags.in_migrate = frappe.flags.in_fixtures = False
	frappe.clear_cache()


def _record(doctype, name):
	"""Everything the database holds for one record, children included."""
	doc = frappe.get_doc(doctype, name)
	return json.loads(frappe.as_json(doc.as_dict(no_default_fields=False)))


def _others(doctype):
	"""(name, modified) of every other record of `doctype`."""
	return frappe.get_all(doctype, filters={"name": ("!=", NAME)}, fields=["name", "modified"], order_by="name")


def _page_query():
	"""The arguments the shipped block's script sends to `frappe.db.get_list`."""
	script = _shipped("Custom HTML Block")[NAME]["script"]
	fields = re.search(r"fields:\s*\[(.*?)\]", script, re.S)
	assert fields, "no fields list in the block's script"
	return {
		"doctype": "Sales Order",
		"fields": json.dumps(re.findall(r'"([^"]+)"', fields.group(1))),
		"filters": json.dumps([["docstatus", "=", 0]]),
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

def test_the_app_ships_this_block_and_workspace_and_no_other(cleanup):
	fixtures = {f["dt"]: f.get("filters") for f in frappe.get_hooks("fixtures", app_name="nhk")}
	for doctype in ("Custom HTML Block", "Workspace"):
		assert fixtures.get(doctype) == [["name", "in", [NAME]]], (doctype, fixtures.get(doctype))
		assert list(_shipped(doctype)) == [NAME], (doctype, list(_shipped(doctype)))
	workspace = _shipped("Workspace")[NAME]
	blocks = [b["data"]["custom_block_name"] for b in json.loads(workspace["content"]) if b["type"] == "custom_block"]
	assert blocks == [NAME], blocks
	assert [r["custom_block_name"] for r in workspace["custom_blocks"]] == [NAME]


def test_a_migrate_on_a_site_without_them_installs_the_block_and_workspace_as_shipped(cleanup):
	other_blocks, other_workspaces = _others("Custom HTML Block"), _others("Workspace")
	frappe.delete_doc("Workspace", NAME, force=True, ignore_permissions=True)
	frappe.delete_doc("Custom HTML Block", NAME, force=True, ignore_permissions=True)
	frappe.db.commit()

	_sync()

	block, shipped_block = _record("Custom HTML Block", NAME), _shipped("Custom HTML Block")[NAME]
	for field in ("html", "script", "style", "private", "roles"):
		assert block[field] == shipped_block[field], field
	workspace, shipped_workspace = _record("Workspace", NAME), _shipped("Workspace")[NAME]
	for field in ("label", "title", "content", "public", "is_hidden", "for_user", "parent_page", "module",
				  "sequence_id", "indicator_color", "roles", "links", "shortcuts", "charts"):
		assert workspace[field] == shipped_workspace[field], (field, workspace[field], shipped_workspace[field])
	assert [r["custom_block_name"] for r in workspace["custom_blocks"]] == [NAME]
	# Nothing else is touched.
	assert _others("Custom HTML Block") == other_blocks
	assert _others("Workspace") == other_workspaces


def test_a_second_migrate_changes_nothing_but_the_block_rows_import_time(cleanup):
	_sync()
	before = {d: _record(d, NAME) for d in ("Custom HTML Block", "Workspace")}
	versions = frappe.db.count("Version", {"ref_doctype": ("in", ["Custom HTML Block", "Workspace"])})

	_sync()

	after = {d: _record(d, NAME) for d in ("Custom HTML Block", "Workspace")}
	# A fixture import re-inserts the record and stamps its child rows with the
	# time of the import (Frappe sets only the parent's `modified` back from the
	# file). Here that is the one Workspace Custom Block row; nothing else moves.
	stamped = [(b.pop("modified"), a.pop("modified"))
			   for b, a in zip(before["Workspace"]["custom_blocks"], after["Workspace"]["custom_blocks"], strict=True)]
	assert len(stamped) == 1 and stamped[0][1] >= stamped[0][0], stamped
	assert after == before, [d for d in before if after[d] != before[d]]
	assert frappe.db.count("Version", {"ref_doctype": ("in", ["Custom HTML Block", "Workspace"])}) == versions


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


def test_the_table_has_pcc_remarks_beside_the_sales_order_id(cleanup):
	block = _shipped("Custom HTML Block")[NAME]
	headers = re.findall(r"<th>(.*?)</th>", block["html"])
	assert headers == ["Patient Name", "PCC Remarks", "Number", "Address", "Sales Person", "Category"], headers
	# The first column carries the Sales Order ID under the patient; the remarks come next.
	row = block["script"].split('class="nhk-do-row"', 1)[1]
	cells = re.findall(r"<td\b.*?</td>", row, re.S)
	assert "nhk-do-order" in cells[0] and "pcc" in cells[1], cells[:2]
	# Every full-width message row spans all of them.
	spans = set(re.findall(r'colspan="(\d+)"', block["html"] + block["script"]))
	assert spans == {str(len(headers))}, spans


def test_a_sales_person_still_cannot_read_drafts_through_the_page(cleanup):
	user, _sales_person = _sales_login(cleanup)

	assert not frappe.get_doc("User", user).has_desk_access()
	try:
		rows = _as(user, _page_rows)
	except frappe.PermissionError:
		pass
	else:
		raise AssertionError("a Sales Person read %d drafts through the page" % len(rows))


if __name__ == "__main__":
	import harness

	raise SystemExit(harness.run(sys.modules[__name__]))
