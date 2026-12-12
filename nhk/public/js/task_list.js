// Task list: the Operations queue of Requests (V3 ticket 10).
//
// A Request is a Task with a Request Type, raised by a Sales Person from the app
// (`nhk.api.sales_person.raise_request`). Operations works them from this list:
// "Open Requests" filters it to every Request still to be done, from every Sales
// Person, oldest first. Request Type, Sales Order and Raised by Sales Person are
// list columns and standard filters (fixture `Task-custom_*`); the desk's Assigned
// To column shows who has taken each. Take and Complete are on the Task form
// (`task.js`), and both call `nhk.api.request_queue`, which holds the rules.
//
// Loaded through `doctype_list_js` in hooks.py, after ERPNext's own task_list.js,
// whose settings it extends rather than replaces.

frappe.provide("nhk.task_list");

nhk.task_list = {
	// Task statuses still to be done (`nhk.api.request_queue.OPEN_STATUSES`).
	OPEN: ["Open", "Overdue", "Working", "Pending Review"],

	// Set by the Sales Order's Tasks section ("Open Requests") before it opens this list.
	ROUTE_FLAG: "nhk_open_requests",

	show_queue(listview) {
		listview.filter_area.clear(false).then(() => {
			listview.filter_area.add([
				["Task", "custom_request_type", "is", "set"],
				["Task", "status", "in", this.OPEN],
			]);
			listview.sort_selector.set_value("creation", "asc");
		});
	},
};

(() => {
	const settings = (frappe.listview_settings["Task"] = frappe.listview_settings["Task"] || {});
	const erpnext_onload = settings.onload;
	settings.add_fields = [...(settings.add_fields || []), "custom_request_type", "custom_sales_order"];
	settings.onload = function (listview) {
		if (erpnext_onload) erpnext_onload.apply(this, arguments);
		listview.page.add_inner_button(__("Open Requests"), () => nhk.task_list.show_queue(listview));
	};
	// On every visit, not only the first: the list stays loaded once opened.
	const erpnext_refresh = settings.refresh;
	settings.refresh = function (listview) {
		if (erpnext_refresh) erpnext_refresh.apply(this, arguments);
		if (frappe.route_flags[nhk.task_list.ROUTE_FLAG]) {
			delete frappe.route_flags[nhk.task_list.ROUTE_FLAG];
			nhk.task_list.show_queue(listview);
		}
	};
})();
