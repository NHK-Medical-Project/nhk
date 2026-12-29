// Faulty Records: the kinds are `nhk.api.faulty_records.KINDS`, in the same order.
frappe.query_reports["Faulty Records"] = {
	filters: [
		{
			fieldname: "kind",
			label: __("Kind"),
			fieldtype: "Select",
			options: [
				{ value: "", label: __("All kinds") },
				{ value: "devices", label: __("Devices") },
				{ value: "visits", label: __("Overdue replacements") },
				{ value: "gst", label: __("Orders without GST") },
				{ value: "item_name", label: __("Wrong Item Name") },
			],
		},
		{
			fieldname: "search",
			label: __("Search item, order or customer"),
			fieldtype: "Data",
		},
	],
};
