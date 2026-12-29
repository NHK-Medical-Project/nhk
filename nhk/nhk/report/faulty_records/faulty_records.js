// Faulty Records: the kinds are `nhk.api.faulty_records.KINDS`, in the same order.
frappe.query_reports["Faulty Records"] = {
	filters: [
		{
			fieldname: "kind",
			label: __("Kind"),
			fieldtype: "Select",
			options: [
				{ value: "devices", label: __("Devices") },
				{ value: "visits", label: __("Overdue replacements") },
				{ value: "gst", label: __("Orders without GST") },
				{ value: "item_name", label: __("Wrong Item Name") },
			],
			default: "devices",
			reqd: 1,
		},
	],
};
