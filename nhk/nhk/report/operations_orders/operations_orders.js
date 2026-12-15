// Operations Orders: the Sales Orders behind one counter of the Operations workspace (V3 ticket 21).
// A counter opens this report with `?stage=<key>`; the stages and their rules are
// `nhk.api.operations_desk.STAGES`, in the same order as the options here.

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
};
