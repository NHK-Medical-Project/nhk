// Item: Device Check, for NHK Admins (`nhk.api.device_check`).
//
// Shows where a device really is (its own status, every submitted order that lists
// it, the open visits that reserve it), what disagrees, and a button for each fix the
// server says is safe. The server checks the role and the fix again.

frappe.provide("nhk.device_check");

frappe.ui.form.on("Item", {
	refresh(frm) {
		// Not only device_type Rental: a replacement can reserve an Item of any type.
		if (frm.is_new() || frm.doc.device_type === "Service" || !frappe.user.has_role("NHK Admin")) return;
		frm.add_custom_button(__("Device Check"), () => nhk.device_check.open(frm));
	},
});

Object.assign(nhk.device_check, {
	open(frm) {
		const dialog = new frappe.ui.Dialog({
			title: __("Device Check: {0}", [frm.doc.name]),
			size: "large",
			fields: [{ fieldname: "body", fieldtype: "HTML" }],
		});
		frappe.call({
			method: "nhk.api.device_check.check",
			args: { item_code: frm.doc.name },
			freeze: true,
			callback: (r) => {
				if (!r.message) return;
				this.render(frm, dialog, r.message);
				dialog.show();
			},
		});
	},

	render(frm, dialog, data) {
		const esc = (v) => frappe.utils.escape_html(String(v == null ? "" : v));
		const date = (v) => esc(v ? frappe.datetime.str_to_user(v) : "");
		const link = (doctype, name) =>
			name ? `<a href="${frappe.utils.get_form_link(doctype, name)}" target="_blank">${esc(name)}</a>` : "";
		const table = (heads, rows) => `
			<div class="table-responsive"><table class="table table-bordered table-sm">
				<thead><tr>${heads.map((h) => `<th>${h}</th>`).join("")}</tr></thead>
				<tbody>${rows.map((row) => `<tr>${row.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("")}</tbody>
			</table></div>`;
		const none = (text) => `<p class="text-muted">${text}</p>`;

		const device = data.device;
		const findings = data.findings.length
			? data.findings.map((f, i) => `
				<div class="flex justify-between align-items-center border rounded p-3 mb-2">
					<div class="mr-3">${esc(f.problem)}</div>
					${f.fix ? `<button class="btn btn-sm btn-primary" data-fix="${i}">${esc(f.label)}</button>` : ""}
				</div>`).join("")
			: none(__("Nothing disagrees. The device, its orders and its visits match."));

		const $body = dialog.fields_dict.body.$wrapper;
		$body.html(`
			<p><b>${esc(device.item_name)}</b><br>
				${__("Status")}: <b>${esc(device.status)}</b><br>
				${__("Linked order")}: ${esc(device.custom_sales_order_id) || __("none")}<br>
				${__("Customer")}: ${esc(device.customer_name) || __("none")}</p>
			<h5>${__("What is wrong")}</h5>${findings}
			<h5 class="mt-4">${__("Open visits that reserve it")}</h5>
			${data.visits.length
				? table([__("Visit"), __("Order"), __("Customer"), __("Replaces"), __("Technician"), __("Scheduled")],
					data.visits.map((v) => [link("Technician Visit Entry", v.name), link("Sales Order", v.sales_order),
						esc(v.customer_name), esc(v.old_item), esc(v.technician_name), date(v.scheduled_datetime)]))
				: none(__("None"))}
			<h5 class="mt-4">${__("Submitted orders that list it")}</h5>
			${data.orders.length
				? table([__("Order"), __("Customer"), __("Order status"), __("Row status"), __("Start"), __("End")],
					data.orders.map((o) => [link("Sales Order", o.name), esc(o.customer_name), esc(o.status),
						esc(o.child_status), date(o.start_date), date(o.end_date)]))
				: none(__("None"))}`);
		$body.find("[data-fix]").on("click", (e) =>
			this.fix(frm, dialog, data.findings[$(e.currentTarget).data("fix")]));
	},

	fix(frm, dialog, finding) {
		const fields = [
			{ fieldtype: "HTML", options: `<p>${frappe.utils.escape_html(finding.problem)}</p>` },
			{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 },
		];
		if (finding.asks_in_office) {
			fields.push({
				fieldname: "in_office", fieldtype: "Check", reqd: 1,
				label: __("I have checked: {0} is in the office", [frm.doc.name]),
			});
		}
		const ask = new frappe.ui.Dialog({
			title: finding.label,
			fields,
			primary_action_label: finding.label,
			primary_action: (values) =>
				frappe.call({
					method: "nhk.api.device_check.fix",
					args: {
						item_code: frm.doc.name, action: finding.fix, target: finding.target,
						reason: values.reason, in_office: values.in_office ? 1 : 0,
					},
					freeze: true,
					callback: (r) => {
						if (!r.message) return;
						ask.hide();
						this.render(frm, dialog, r.message);
						frappe.show_alert({ message: __("Done. The reason is saved as a comment."), indicator: "green" });
						frm.reload_doc();
					},
				}),
		});
		ask.show();
	},
});
