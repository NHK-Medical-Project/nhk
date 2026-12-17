// The Draft Orders block's categories and tabs (V3 ticket 31), with node and no browser:
//   node --test nhk/tests/draft_orders_tabs.test.js
// Runs the "categories" section of the shipped block script (nhk/fixtures/custom_html_block.json), which makes no DOM
// or Frappe calls, with `__` standing in for Frappe's translate function.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");

const FIXTURE = path.join(__dirname, "..", "fixtures", "custom_html_block.json");
const __ = (text, args = []) => text.replace(/\{(\d+)\}/g, (_, i) => args[i]);

function shipped() {
	const block = JSON.parse(fs.readFileSync(FIXTURE, "utf8")).find((b) => b.name === "Draft Orders");
	const section = block.script.match(/\/\/ <categories>\n([\s\S]*?)\n\/\/ <\/categories>/);
	assert.ok(section, "the block script has no categories section");
	return new Function("__", `${section[1]}\nreturn { draft_category, category_label, category_tabs, category_hint };`)(__);
}
const { draft_category, category_label, category_tabs, category_hint } = shipped();

// A draft as the block's load() builds it: the Sales Order fields it reads, plus is_sleep.
const draft = (fields) => ({ is_sleep: false, custom_from_order_form: 0, custom_of_kind: "", custom_of_test: "", order_type: "", ...fields });

test("a sleep study is Sleep Study, whatever its kind or order type", () => {
	const d = draft({ is_sleep: true, custom_from_order_form: 1, custom_of_kind: "Diagnostic Study", custom_of_test: "Sleep Study Test", order_type: "Rental" });
	assert.equal(draft_category(d), "Sleep Study");
});

test("otherwise the kind of request, without the test name", () => {
	const d = draft({ custom_from_order_form: 1, custom_of_kind: "Diagnostic Study", custom_of_test: "ABPM Test (24 hrs)", order_type: "Rental" });
	assert.equal(draft_category(d), "Diagnostic Study");
});

test("the kind counts on drafts the registration form did not make (a Sales Person's new order)", () => {
	assert.equal(draft_category(draft({ custom_of_kind: "Purchase", order_type: "Sales" })), "Purchase");
	assert.equal(draft_category(draft({ custom_of_kind: "Nursing / Caretaker", order_type: "Rental" })), "Nursing / Caretaker");
});

test("a draft with no kind takes its order type, Rental as Rent and Sales as Purchase", () => {
	assert.equal(draft_category(draft({ order_type: "Rental" })), "Rent");
	assert.equal(draft_category(draft({ order_type: "Sales" })), "Purchase");
	assert.equal(draft_category(draft({ order_type: "Maintenance" })), "Maintenance");
	assert.equal(draft_category(draft({ order_type: "Service" })), "Service");
});

test("a draft with neither kind nor order type is Other", () => {
	assert.equal(draft_category(draft({})), "Other");
	assert.equal(draft_category(draft({ custom_of_kind: null, order_type: null })), "Other");
});

// The drafts on nhk-test.local on 17 Dec: Rent 10 from forms and 1 desk Rental, Sleep Study 2, Purchase 2,
// Nursing / Caretaker 1.
const TEST_SITE = [
	...Array.from({ length: 10 }, () => draft({ custom_from_order_form: 1, custom_of_kind: "Rent", order_type: "Rental" })),
	draft({ order_type: "Rental" }),
	draft({ is_sleep: true, custom_from_order_form: 1, custom_of_kind: "Diagnostic Study", custom_of_test: "Sleep Study Test" }),
	draft({ is_sleep: true, custom_from_order_form: 1, custom_of_kind: "Diagnostic Study", custom_of_test: "Sleep Study Test" }),
	draft({ custom_of_kind: "Purchase", order_type: "Sales" }),
	draft({ custom_of_kind: "Purchase", order_type: "Sales" }),
	draft({ custom_of_kind: "Nursing / Caretaker", order_type: "Rental" }),
];

test("the tabs: All drafts first, then each category found, largest first and ties by name", () => {
	const tabs = category_tabs(TEST_SITE).map((t) => [t.category, t.label, t.count]);
	assert.deepEqual(tabs, [
		[null, "All drafts", 16],
		["Rent", "Rent", 11],
		["Purchase", "Purchase", 2],
		["Sleep Study", "Sleep Study", 2],
		["Nursing / Caretaker", "Nursing / Caretaker", 1],
	]);
});

test("a category no draft has gets no tab; no drafts leaves only All drafts at 0", () => {
	const tabs = category_tabs([draft({ order_type: "Maintenance" })]);
	assert.deepEqual(tabs.map((t) => [t.category, t.count]), [[null, 1], ["Maintenance", 1]]);
	assert.deepEqual(category_tabs([]).map((t) => [t.category, t.count]), [[null, 0]]);
});

test("colours: All blue, Sleep Study purple, the form's kinds each their own, none red", () => {
	const kinds = ["Rent", "Purchase", "Titration / CPAP Trial", "Diagnostic Study", "Nursing / Caretaker"];
	const drafts = [...kinds.map((k) => draft({ custom_of_kind: k })), draft({ is_sleep: true }), draft({})];
	const colour = Object.fromEntries(category_tabs(drafts).map((t) => [t.category, t.colour]));
	assert.equal(colour[null], "blue");
	assert.equal(colour["Sleep Study"], "purple");
	const kind_colours = kinds.map((k) => colour[k]);
	assert.equal(new Set(kind_colours).size, kinds.length, JSON.stringify(colour));
	for (const c of Object.values(colour)) assert.ok(c !== "red", JSON.stringify(colour));
	for (const k of [...kinds, "Other"]) assert.ok(!["blue", "purple"].includes(colour[k]), JSON.stringify(colour));
});

test("colours are stable: a category keeps its colour whatever else is loaded", () => {
	const colour_of = (category, drafts) => category_tabs(drafts).find((t) => t.category === category).colour;
	for (const category of ["Rent", "Maintenance", "Service", "Something New"]) {
		const alone = colour_of(category, [draft({ custom_of_kind: category })]);
		assert.equal(colour_of(category, [...TEST_SITE, draft({ custom_of_kind: category })]), alone, category);
		assert.ok(!["blue", "purple", "red"].includes(alone), `${category}: ${alone}`);
	}
});

test("a category outside the form's kinds never takes the colour of a kind, Sleep Study or Other", () => {
	const named = ["Rent", "Purchase", "Titration / CPAP Trial", "Diagnostic Study", "Nursing / Caretaker", "Other"];
	const taken = new Set(category_tabs([...named.map((k) => draft({ custom_of_kind: k })), draft({ is_sleep: true })]).map((t) => t.colour));
	for (const order_type of ["Maintenance", "Service", "Something New", "X"]) {
		const [, tab] = category_tabs([draft({ order_type })]);
		assert.ok(!taken.has(tab.colour), `${order_type}: ${tab.colour}`);
	}
});

test("the Category column shows the category, and the form's test after a kind", () => {
	const abpm = draft({ custom_from_order_form: 1, custom_of_kind: "Diagnostic Study", custom_of_test: "ABPM Test (24 hrs)" });
	assert.equal(category_label(abpm), "Diagnostic Study · ABPM Test (24 hrs)");
	const sleep = draft({ is_sleep: true, custom_of_kind: "Diagnostic Study", custom_of_test: "Sleep Study Test" });
	assert.equal(category_label(sleep), "Sleep Study");
	assert.equal(category_label(draft({ custom_of_kind: "Rent", order_type: "Rental" })), "Rent");
	assert.equal(category_label(draft({ order_type: "Rental" })), "Rent");
	assert.equal(category_label(draft({})), "Other");
});

test("the hint says what the selected tab holds", () => {
	assert.equal(category_hint(null), "Every draft Sales Order. Click a row to open it.");
	assert.match(category_hint("Sleep Study"), /PSG \(Sleep Diagnostic Test\)/);
	assert.match(category_hint("Rent"), /Rent.*Order Type Rental/);
	assert.match(category_hint("Purchase"), /Purchase.*Order Type Sales/);
	assert.match(category_hint("Nursing / Caretaker"), /Nursing \/ Caretaker/);
	assert.match(category_hint("Other"), /no kind/);
});
