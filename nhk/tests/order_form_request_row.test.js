// The order form's request row changed into a real Item on the Sales Order form (ESS T-0008158), with node and no
// browser:
//   node --test nhk/tests/order_form_request_row.test.js
// Loads the shipped nhk/public/js/sales_order.js with a stand-in `frappe` that records its form handlers, and runs
// them as Frappe does. ERPNext's own `item_code` handler runs after them and sends the server what is on the row.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");

const APP = path.join(__dirname, "..");
const REQUEST = "ORDER FORM REQUEST";
const NON_GST = "Non-GST - INR";

function form(items) {
	const handlers = {};
	const nhk = {};
	const frappe = {
		provide() {},
		ui: { form: { on: (doctype, events) => (handlers[doctype] = handlers[doctype] || []).push(events) } },
		get_doc: (cdt, cdn) => frm.doc.items.find((row) => row.name === cdn),
	};
	new Function("frappe", "nhk", "__", fs.readFileSync(path.join(APP, "public/js/sales_order.js"), "utf8"))(
		frappe, nhk, (text) => text);
	nhk.sales_order_visits.render = nhk.sales_order_tasks.render = () => {};
	const frm = { doc: { items } };
	const trigger = (doctype, event, ...args) =>
		handlers[doctype].forEach((events) => events[event] && events[event](frm, ...args));
	return {
		refresh: () => trigger("Sales Order", "refresh"),
		pick(row, item_code) {
			row.item_code = item_code;
			trigger("Sales Order Item", "item_code", "Sales Order Item", row.name);
		},
	};
}
const row = (name, item_code, item_tax_template = NON_GST) => ({ name, item_code, item_tax_template, item_tax_rate: "{}" });

test("the script and the server name the same request Item", () => {
	const server = fs.readFileSync(path.join(APP, "api/order_form.py"), "utf8");
	assert.equal(server.match(/^PLACEHOLDER_ITEM = "(.*)"$/m)[1], REQUEST);
	assert.ok(fs.readFileSync(path.join(APP, "public/js/sales_order.js"), "utf8").includes(`ITEM: "${REQUEST}"`));
});

test("a request row changed into an Item drops the request's tax template", () => {
	const request = row("r1", REQUEST);
	const f = form([request]);
	f.refresh();
	f.pick(request, "CPAP-1");
	assert.deepEqual([request.item_tax_template, request.item_tax_rate], [null, null]);
});

test("also when the Item is emptied first, or the request was picked in the desk", () => {
	const request = row("r1", REQUEST);
	const added = row("r2", "");
	const f = form([request, added]);
	f.refresh();
	f.pick(request, "");
	assert.equal(request.item_tax_template, NON_GST);
	f.pick(request, "CPAP-1");
	assert.equal(request.item_tax_template, null);
	f.pick(added, REQUEST);
	assert.equal(added.item_tax_template, NON_GST);
	f.pick(added, "CPAP-2");
	assert.equal(added.item_tax_template, null);
});

test("also when the first device is not Available, and the form empties the row again", () => {
	const request = row("r1", REQUEST);
	const f = form([request]);
	f.refresh();
	f.pick(request, "RENTED-OUT");
	request.item_tax_template = NON_GST; // that Item's own
	f.pick(request, "");
	f.pick(request, "CPAP-1");
	assert.equal(request.item_tax_template, null);
});

test("a row that is not a request, or no longer one, keeps the template the office chose", () => {
	const device = row("r1", "CPAP-1");
	const request = row("r2", REQUEST);
	const f = form([device, request]);
	f.refresh();
	f.pick(device, "CPAP-2");
	assert.equal(device.item_tax_template, NON_GST);
	f.pick(request, "CPAP-3");
	request.item_tax_template = NON_GST; // chosen by hand
	f.pick(request, "CPAP-4");
	assert.equal(request.item_tax_template, NON_GST);
	f.refresh(); // after a save
	f.pick(request, "CPAP-5");
	assert.equal(request.item_tax_template, NON_GST);
});
