// Operations Orders: the Sales Orders behind one counter of the Operations workspace (V3 ticket 21).
// A counter opens this report with `?stage=<key>`; the stages and their rules are
// `nhk.api.operations_desk.STAGES`, in the same order as the options here.
//
// Order dates (V3 ticket 36): a counter also sends its date range (`date_range`, `from_date`,
// `to_date`). The rows are the orders dated From - To (`operations_desk.orders`). Date Range
// is a helper: picking one of `operations_desk.RANGES` fills From and To (the server says which
// days), All dates empties them. A From or To that is not the range's, typed by hand or from a
// link made on another day, turns it to Custom, so it never names days the rows are not for.

// Each quick range's days, as the server gave them today: {key: {date_range, from_date, to_date}}.
let ranges = {};
let ranges_day = null;

async function range_days(key) {
	const day = frappe.datetime.get_today();
	if (ranges_day !== day) {
		ranges = {};
		ranges_day = day;
	}
	if (!ranges[key]) {
		const r = await frappe.call({
			method: "nhk.api.operations_desk.date_range",
			args: { date_range: key },
		});
		ranges[key] = r.message;
	}
	return ranges[key];
}

// Date Range picked by the user (a set_value from a link fires no DOM change).
async function range_picked(report, key) {
	if (key === "custom") return;
	if (!key) return report.set_filter_value({ from_date: "", to_date: "" });
	const days = await range_days(key);
	if (report.get_filter_value("date_range") !== key) return;
	report.set_filter_value({ from_date: days.from_date || "", to_date: days.to_date || "" });
}

// Opened from a link (a counter's): a quick range with no dates gets today's; one whose dates are
// not today's (a link made on another day) keeps its dates and is called Custom. Read from the
// link itself: Frappe calls no filter's on_change for the dates a link sets.
async function link_opened(report, link) {
	const key = link.date_range;
	if (!key || key === "custom" || !RANGE_KEYS.includes(key)) return;
	if (!link.from_date && !link.to_date) return range_picked(report, key);
	const days = await range_days(key);
	if ((link.from_date || null) !== days.from_date || (link.to_date || null) !== days.to_date) {
		report.get_filter("date_range").set_value("custom");
	}
}

function date_changed(fieldname) {
	return async (report) => {
		report.refresh();
		const key = report.get_filter_value("date_range");
		const value = report.get_filter_value(fieldname) || null;
		if (key === "custom" || (!key && !value)) return;
		if (key) {
			const days = await range_days(key);
			if (report.get_filter_value("date_range") !== key || value === days[fieldname]) return;
		}
		report.get_filter("date_range").set_value("custom");
	};
}

const RANGES = [
	{ value: "", label: __("All dates") },
	{ value: "today", label: __("Today") },
	{ value: "yesterday", label: __("Yesterday") },
	{ value: "this_week", label: __("This Week") },
	{ value: "last_week", label: __("Last Week") },
	{ value: "this_month", label: __("This Month") },
	{ value: "last_month", label: __("Last Month") },
	{ value: "this_quarter", label: __("This Quarter") },
	{ value: "last_quarter", label: __("Last Quarter") },
	{ value: "this_year", label: __("This Year") },
	{ value: "last_year", label: __("Last Year") },
	{ value: "last_7_days", label: __("Last 7 Days") },
	{ value: "last_30_days", label: __("Last 30 Days") },
	{ value: "last_90_days", label: __("Last 90 Days") },
	{ value: "custom", label: __("Custom") },
];
const RANGE_KEYS = RANGES.map((r) => r.value);

frappe.query_reports["Operations Orders"] = {
	filters: [
		{
			fieldname: "stage",
			label: __("Stage"),
			fieldtype: "Select",
			options: [
				{ value: "draft", label: __("Draft Orders") },
				{ value: "not_delivered", label: __("Billed, not delivered") },
				{ value: "no_technician", label: __("Billed, no Technician") },
				{ value: "active", label: __("Active") },
				{ value: "pickups_due", label: __("Pickups due") },
				{ value: "sleep_studies", label: __("Sleep Studies") },
				{ value: "total_billed", label: __("Total Billed Orders") },
			],
			default: "draft",
			reqd: 1,
		},
		{
			fieldname: "date_range",
			label: __("Date Range"),
			fieldtype: "Select",
			options: RANGES,
			// Not a filter of its own: From and To are (see range_picked).
			on_change: () => {},
		},
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
			on_change: date_changed("from_date"),
		},
		{
			fieldname: "to_date",
			label: __("To Date"),
			fieldtype: "Date",
			on_change: date_changed("to_date"),
		},
		{
			fieldname: "referrer",
			label: __("Referral ID"),
			fieldtype: "Link",
			options: "Referrer",
		},
		{
			fieldname: "doctor_name",
			label: __("Doctor Name"),
			fieldtype: "Data",
		},
		{
			fieldname: "hospital",
			label: __("Hospital Name"),
			fieldtype: "Link",
			options: "Hospital",
		},
	],
	onload(report) {
		report.get_filter("date_range").$input.on("change", (e) => range_picked(report, $(e.target).val()));
		link_opened(report, frappe.utils.get_query_params());
	},
};
