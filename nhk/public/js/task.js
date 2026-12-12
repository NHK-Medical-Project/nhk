// Task form: Take and Complete on a Request, Assign to Sales Person on any other Task (V3 ticket 10).
//
// A Request is a Task with a Request Type, raised by a Sales Person from the app.
// Take moves it to Working and assigns it to you; the first taker owns it, so it
// is refused once someone else has taken it. Complete marks it Completed, which
// the Sales Person sees in their Tasks tab. A Pickup Request is answered by
// assigning the Pickup on its Sales Order as usual, then completed here by hand.
//
// The desk's Assign To offers only desk logins; a Sales Person signs in to the
// app with a Website User, so "Assign to Sales Person" asks for the Sales Person
// instead. The Task then shows in that Sales Person's Tasks tab.
//
// `nhk.api.request_queue.task_actions` says which buttons apply to the viewer
// (none outside Operations); `take`, `complete` and `assign_to_sales_person`
// check again and say why when they refuse.
//
// Loaded through `doctype_js` in hooks.py, after ERPNext's own task.js.

frappe.provide("nhk.task_form");

nhk.task_form = {
	refresh(frm) {
		if (frm.is_new()) return;
		const docname = frm.doc.name;
		frappe.call({
			method: "nhk.api.request_queue.task_actions",
			args: { name: docname },
			callback: ({ message }) => {
				if (frm.doc.name !== docname || !message) return;
				this.buttons(frm, message);
			},
		});
	},

	buttons(frm, { actions, can_assign, taken_by_name }) {
		const primary = actions[0];
		for (const action of actions) {
			const label = action === "take" ? __("Take") : __("Complete");
			const $btn = frm.add_custom_button(label, () => this.call(frm, action));
			if (action === primary) $btn.addClass("btn-primary");
		}
		if (taken_by_name && !actions.length) {
			frm.dashboard.set_headline(__("Taken by {0}.", [frappe.utils.escape_html(taken_by_name)]));
		}
		if (can_assign) {
			frm.add_custom_button(__("Assign to Sales Person"), () => this.assign_to_sales_person(frm));
		}
	},

	call(frm, action) {
		if (frm.is_dirty()) {
			frappe.msgprint(__("Save the Task first."));
			return;
		}
		frappe.call({
			method: `nhk.api.request_queue.${action}`,
			args: { name: frm.doc.name },
			freeze: true,
			// Reloaded either way: a refusal (someone else took it first) then shows who has it.
			always: () => frm.reload_doc(),
		});
	},

	assign_to_sales_person(frm) {
		frappe.prompt(
			{
				fieldname: "sales_person",
				fieldtype: "Link",
				options: "Sales Person",
				label: __("Sales Person"),
				reqd: 1,
				get_query: () => ({ filters: { enabled: 1, is_group: 0 } }),
			},
			({ sales_person }) =>
				frappe.call({
					method: "nhk.api.request_queue.assign_to_sales_person",
					args: { name: frm.doc.name, sales_person },
					freeze: true,
					callback: () => {
						frappe.show_alert({
							message: __("Assigned to {0}", [frappe.utils.escape_html(sales_person)]),
							indicator: "green",
						});
						frm.reload_doc();
					},
				}),
			__("Assign to Sales Person"),
			__("Assign")
		);
	},
};

frappe.ui.form.on("Task", {
	refresh(frm) {
		nhk.task_form.refresh(frm);
	},
});
