app_name = "nhk"
app_title = "nhk"
app_publisher = "vishnu"
app_description = "nhk"
app_email = "vishnuram@360ithub.com"
app_license = "mit"
# required_apps = []

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/nhk/css/nhk.css"
# Desk-wide: the pop-up when a technician accepts or rejects a job the user
# assigned (nhk.api.notify.tell_office). Served from nhk/public, no build step.
app_include_js = "/assets/nhk/js/nhk_desk.js?v=5"

# include js, css files in header of web template
# web_include_css = "/assets/nhk/css/nhk.css"
# web_include_js = "/assets/nhk/js/nhk.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "nhk/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# Sales Order: the order's Technician Visit Entries, shown on the order. Loaded
# after ERPNext's own sales_order.js. See .scratch/sales-order-controls-visits.
# Task: Take, Complete and Assign to Sales Person on a Request or Task (nhk.api.request_queue).
doctype_js = {
	"Item": "public/js/item.js",
	"Sales Order": "public/js/sales_order.js",
	"Sales Person": "public/js/sales_person.js",
	"Task": "public/js/task.js",
}
# Task list: the "Open Requests" button that filters it to the Operations queue.
doctype_list_js = {"Task": "public/js/task_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "nhk/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "nhk.utils.jinja_methods",
# 	"filters": "nhk.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "nhk.install.before_install"
# A fresh install marks every patch done without running it, so the seed of the
# five Request types (V3 ticket 09), Operations' rights on Task (ticket 10) and the
# Urgent check on Urgent call (ticket 15) run here too, the Urgent check after the
# seed, and the Draft Orders page's index on Sales Order (ticket 40). Each is safe
# to run twice.
after_install = [
	"nhk.patches.v3_0.seed_request_types.execute",
	"nhk.patches.v3_0.task_permissions_for_operations.execute",
	"nhk.patches.v3_0.mark_urgent_call_urgent.execute",
	"nhk.patches.v3_0.index_draft_sales_orders.execute",
]

# Uninstallation
# ------------

# before_uninstall = "nhk.uninstall.before_uninstall"
# after_uninstall = "nhk.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "nhk.utils.before_app_install"
# after_app_install = "nhk.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "nhk.utils.before_app_uninstall"
# after_app_uninstall = "nhk.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "nhk.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

# A Sales Person's private Reminder (a Task, V3 ticket 11) stays theirs in the desk, now
# that Operations may read every Task (`nhk.api.request_queue`). No other app sets
# these for Task.
permission_query_conditions = {
	"Task": "nhk.api.request_queue.task_query_conditions",
}
has_permission = {
	"Task": "nhk.api.request_queue.task_has_permission",
}

# DocType Class
# ---------------
# Override standard doctype classes

# A cancelled renewal hands its devices back from its own rows, not the
# previous order's (`nhk.api.renewal_cancel`). No other app overrides Sales Order.
override_doctype_class = {
	"Sales Order": "nhk.overrides.sales_order.NHKSalesOrder",
	# ERPNext's daily Overdue job leaves Requests and Reminders alone (`nhk.overrides.task`). No
	# other app overrides Task.
	"Task": "nhk.overrides.task.NHKTask",
}

# Document Events
# ---------------
# Hook on document methods and events

# Reassignment. Changing `technician_id` on a Technician Visit Entry has to carry
# the DocShare, the technician's answer and the Sales Order's own technician
# fields with it. None of that used to happen: the only re-share lived in an
# `after_save` in the form script, gated on a visit type that nothing creates.
#
# It hangs off `doc_events` rather than the form so a plain desk edit behaves the
# same as `nhk.api.assignment.reassign_visit`. `validate` is where the guard can
# still refuse a write; `on_update` is where the side effects go.
#
# No other app registers doc_events on this doctype, so nothing else fires on it.
doc_events = {
	"Technician Visit Entry": {
		"validate": "nhk.api.assignment.guard_reassignment",
		"on_update": [
			"nhk.api.assignment.sync_assignment",
			# Push the technician's phone when a visit becomes theirs.
			"nhk.api.notify.on_visit_update",
			# Tell the order's Sales Person when the visit is done (V3 ticket 30).
			"nhk.api.notify.on_visit_completed",
		],
	},
	# The order's DELIVERED / Submitted To Office close their visits in the
	# core with `db.set_value`; this records the completion time on them.
	"Sales Order": {
		"on_update_after_submit": [
			"nhk.api.visits.stamp_visits_closed_by_the_order",
			"nhk.api.order_closing.tidy_finished_order",
		],
		# A renewal of an order the form marked as a possible duplicate is not marked.
		"before_insert": [
			"nhk.api.order_form.renewal_drops_possible_duplicate",
			"nhk.api.order_closing.copied_rows_start_again",
		],
		# A draft from the public order form books its products against a
		# placeholder Item; the office must swap in the real Items first.
		"before_submit": [
			"nhk.api.order_form.refuse_placeholder_on_submit",
			# A renewal only moves the order link on its devices; each must
			# already be Rented Out to this customer.
			"nhk.api.order_steps.refuse_renewing_a_device_not_out",
			# Only Renew starts a renewal Active; one made by Duplicate or by
			# hand would be submitted Pending. After the check above, so a
			# refused renewal is left as it was.
			"nhk.api.order_steps.start_renewal_active",
		],
		# Ready for Delivery / DISPATCHED only from the status before them, so a
		# stale form cannot roll back an order that has already moved on.
		"before_update_after_submit": "nhk.api.order_steps.refuse_out_of_order_step",
		# Tell the order's Sales Person the office submitted it (V3 ticket 30).
		"on_submit": "nhk.api.notify.on_order_submit",
		# After the fork's own: a device still linked to the cancelled order,
		# and out nowhere else, goes back to Available.
		"on_cancel": [
			"nhk.api.renewal_cancel.release_devices_left_on_cancelled_order",
			"nhk.api.order_closing.tidy_cancelled_order",
		],
	},
	# A rental device may not be moved onto one order while another still has it
	# out ("Back To Pickup" did exactly that).
	"Item": {
		"validate": "nhk.api.order_steps.refuse_taking_a_device_from_an_open_order",
	},
	# Every Sales Person gets the token behind their public order form link.
	"Sales Person": {
		"before_insert": "nhk.api.order_form.set_token",
	},
}

# Scheduled Tasks
# ---------------
scheduler_events = {
   "cron":{
      # V3 ticket 30: each Sales Person's Reminders due today, hourly from 9:00 to 21:00 (site time).
      "0 9-21 * * *": ["nhk.api.notify.reminders_due"],
      #  "0 */2 * * *":
      #      [
      #      "erpnext.selling.doctype.sales_order.sales_order.validate_and_update_payment_status_for_all",
      #      "erpnext.selling.doctype.sales_order.sales_order.validate_and_update_payment_status_for_all_rental"
            
      #      ],
    #    "0 4 * * *": [
    #        "nhk.nhk.doctype.payment_link_log.payment_link_log.sync_all_payment_details"
    #    ]
   },
}
# scheduler_events = {
# 	"all": [
# 		"nhk.tasks.all"
# 	],
# 	"daily": [
# 		"nhk.tasks.daily"
# 	],
# 	"hourly": [
# 		"nhk.tasks.hourly"
# 	],
# 	"weekly": [
# 		"nhk.tasks.weekly"
# 	],
# 	"monthly": [
# 		"nhk.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "nhk.install.before_tests"

# Overriding Methods
# ------------------------------
#
from nhk.api.sales_order_lock import FORK as _SALES_ORDER, LOCKED as _LOCKED_SALES_ORDER_ACTIONS

# The fork's unchecked Sales Order actions, refused to anyone outside Operations
# (`nhk.api.sales_order_lock`).
override_whitelisted_methods = {
	"%s.%s" % (_SALES_ORDER, _name): "nhk.api.sales_order_lock.%s" % _name
	for _name in _LOCKED_SALES_ORDER_ACTIONS
}

# The rental device table's undo buttons, each now with a reason on the order's
# timeline (`nhk.api.order_undo`, .scratch/order-status-guards), and Submitted to
# Office, all replaced by hand. The fork's versions record nothing.
override_whitelisted_methods |= {
	"erpnext.selling.doctype.sales_order.sales_order.update_status_to_pickup":
		"nhk.api.order_undo.back_to_pickup",
	"erpnext.selling.doctype.sales_order.sales_order.update_status_back_to_ready_for_pickup":
		"nhk.api.order_undo.back_to_ready_for_pickup",
	"erpnext.selling.doctype.sales_order.sales_order.update_status_to_active":
		"nhk.api.order_undo.back_to_active",
	# Submitted to Office frees only this order's own devices
	# (`nhk.api.submit_to_office`, .scratch/submitted-to-office-blocked).
	"erpnext.selling.doctype.sales_order.sales_order.make_submitted_to_office":
		"nhk.api.submit_to_office.submit_order_to_office",
	"erpnext.selling.doctype.sales_order.sales_order.update_status_to_submitted_to_office":
		"nhk.api.submit_to_office.submit_row_to_office",
}
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "nhk.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["nhk.utils.before_request"]
# after_request = ["nhk.utils.after_request"]

# Job Events
# ----------
# before_job = ["nhk.utils.before_job"]
# after_job = ["nhk.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"nhk.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Fixtures
# ---------
# The technician flow's permissions and master data lived only in the database
# until now, which meant a fresh `bench new-site` + `install-app nhk` produced a
# system with no technician permissions and no payout slabs. Exporting them here
# makes a dev site match production.
#
# Admin Settings is a Single and cannot be exported as a fixture; its charge slab
# table is seeded by patches/v1_0/seed_technician_charges.py instead.

fixtures = [
	{
		"dt": "Custom DocPerm",
		"filters": [
			[
				"parent",
				"in",
				[
					"Technician Visit Entry",
					"Technician Details",
					"Technician Category",
					"Technician Visit Payment",
				],
			]
		],
	},
	{
		"dt": "Role",
		"filters": [["name", "in", ["NHK Technician", "NHK Admin", "NHK Super admin", "NHK Sales Person", "NHK Record Fixer"]]],
	},
	{"dt": "Technician Category"},
	# V3: a Sales Person login is the NHK Sales profile, which carries only the
	# NHK Sales Person role -- no desk access, no permissions (nhk.api.sales_person).
	{"dt": "Role Profile", "filters": [["name", "in", ["NHK Sales"]]]},
	# V3: the Sales Person's notes for Operations on a Sales Order, written from
	# the app (nhk.api.sales_person.set_pcc_remarks) or in the desk; and the mark
	# the order form sets when the mobile is another Customer's (nhk.api.order_form).
	# The fields that make a Task a Request or a Reminder (nhk.api.sales_person.raise_request).
	# V3 ticket 30: the event and push data each alert kept for the notifications page carries
	# (nhk.api.notifications).
	{"dt": "Custom Field", "filters": [["name", "in", [
		"Sales Order-custom_pcc_remarks", "Sales Order-custom_possible_duplicate",
		"Task-custom_request_type", "Task-custom_sales_order", "Task-custom_raised_by_sales_person",
		"Task-custom_private",
		"Notification Log-custom_nhk_event", "Notification Log-custom_nhk_data",
	]]]},
	# V3: Operations' Draft Orders workspace and the Custom HTML Block it shows,
	# which lived only in the database until now. As fixtures, every migrate puts
	# them back as shipped here, so a desk edit to the block is lost on the next
	# migrate: change the files instead. The files keep the records' own creation,
	# owner and child row name, so a migrate re-inserts the same rows; a
	# `bench export-fixtures` drops those, so re-add them after one.
	# V3 ticket 21: the Operations workspace, with its order counters and its tasks column.
	{"dt": "Custom HTML Block", "filters": [["name", "in", [
		"Draft Orders", "Operations Orders", "Operations Tasks", "Faulty Records",
	]]]},
	{"dt": "Workspace", "filters": [["name", "in", ["Draft Orders", "Operations", "Faulty Records"]]]},
	# V3 ticket 26: a doctor's Hospital is the linked one only (the owner, 17 Dec), so the Referrer's older
	# free-text Hospital Name is hidden on its form; its data stays.
	{"dt": "Property Setter", "filters": [["name", "in", ["Referrer-hospital_name-hidden"]]]},
]


