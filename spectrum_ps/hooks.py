app_name = "spectrum_ps"
app_title = "Spectrum PS"
app_publisher = "phAIdelta"
app_description = "Spectrum PS application integration"
app_email = "admin@phaidelta.com"
app_license = "mit"


# Apps
# ------------------

required_apps = ["frappe/erpnext", "frappe/raven"]

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "spectrum_ps",
# 		"logo": "/assets/spectrum_ps/logo.png",
# 		"title": "Spectrum PS",
# 		"route": "/spectrum_ps",
# 		"has_permission": "spectrum_ps.api.permission.has_app_permission"
# 	}
# ]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/spectrum_ps/css/spectrum_ps.css"
# app_include_js = "/assets/spectrum_ps/js/spectrum_ps.js"

# include js, css files in header of web template
# web_include_css = "/assets/spectrum_ps/css/spectrum_ps.css"
# web_include_js = "/assets/spectrum_ps/js/spectrum_ps.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "spectrum_ps/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "spectrum_ps/public/icons.svg"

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

# automatically load and sync documents of this doctype from downstream apps
# importable_doctypes = [doctype_1]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "spectrum_ps.utils.jinja_methods",
# 	"filters": "spectrum_ps.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "spectrum_ps.setup.before_install"
after_install = "spectrum_ps.setup.after_install"

# Uninstallation
# ------------

# before_uninstall = "spectrum_ps.uninstall.before_uninstall"
# after_uninstall = "spectrum_ps.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "spectrum_ps.utils.before_app_install"
# after_app_install = "spectrum_ps.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "spectrum_ps.utils.before_app_uninstall"
# after_app_uninstall = "spectrum_ps.utils.after_app_uninstall"

before_migrate = "spectrum_ps.setup.before_migrate"
after_migrate = "spectrum_ps.setup.after_migrate"

# Build
# ------------------
# To hook into the build process

# after_build = "spectrum_ps.build.after_build"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "spectrum_ps.notifications.get_notification_config"

# Awesome Bar
# -----------
# Extra search results: list of dicts with label, description, route, index.
# route: ["List", "ToDo"], "/desk/docs/some/page", or "https://example.com"
# awesomebar_search = ["spectrum_ps.search.awesomebar_results"]

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# Document Events
# ---------------
# Hook on document methods and events

# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }

# Short links sent on WhatsApp: /d/<code>
page_renderer = ["spectrum_ps.short_links.ShortLinkRenderer"]

# A sent link must not stop its invoice or payment from being cancelled or deleted
ignore_links_on_delete = ["Short Link"]

extend_doctype_class = {
	"Email Queue": ["spectrum_ps.overrides.email_queue.SpectrumEmailQueue"],
}

doc_events = {
	"Customer": {
		"after_insert": "spectrum_ps.spectrum_ps.doc_events.customer.create_customer_bot",
		"on_update": "spectrum_ps.spectrum_ps.doc_events.customer.notify_active_sales_order_changed",
		# "on_update": "spectrum_ps.spectrum_ps.doc_events.customer.create_customer_bot",
		"on_trash": "spectrum_ps.spectrum_ps.doc_events.customer.remove_customer_bot",
	},
	"Raven Bot": {
		"on_update": [
			"spectrum_ps.spectrum_ps.doc_events.customer.sync_customer_raven_user",
			"spectrum_ps.spectrum_ps.doctype.realtor.realtor.sync_realtor_raven_user",
		],
	},
	"Sales Order": {
		"after_insert": [
			"spectrum_ps.spectrum_ps.doc_events.sales_order.handle_sales_order_create",
			"spectrum_ps.handlers.on_sales_order_change",
		],
		# "on_trash": "spectrum_ps.spectrum_ps.doc_events.sales_order.handle_sales_order_remove",
		"on_trash": "spectrum_ps.handlers.on_sales_order_trash",
		"on_update": [
			"spectrum_ps.spectrum_ps.doc_events.sales_order.update_sales_order",
			"spectrum_ps.spectrum_ps.doc_events.sales_order.sync_sales_order_realtors",
			"spectrum_ps.spectrum_ps.doc_events.ticket_payment.on_sales_order_update",
			"spectrum_ps.handlers.on_sales_order_change",
		],
		"on_update_after_submit": [
			# Ticket workflow states are all submitted, so status changes arrive here
			"spectrum_ps.spectrum_ps.doc_events.sales_order.update_sales_order",
			"spectrum_ps.spectrum_ps.doc_events.sales_order.sync_sales_order_realtors",
			"spectrum_ps.spectrum_ps.doc_events.ticket_payment.on_sales_order_update",
			"spectrum_ps.handlers.on_sales_order_change",
		],
		"on_cancel": [
			"spectrum_ps.spectrum_ps.doc_events.sales_order.release_active_ticket",
			"spectrum_ps.handlers.on_sales_order_change",
		],
		"before_validate": "spectrum_ps.spectrum_ps.doc_events.sales_order.before_validate",
		# Ticket status changes arrive as updates after submit; before_save covers drafts
		"before_save": "spectrum_ps.spectrum_ps.doc_events.ticket_payment.stamp_paid_on",
		"before_update_after_submit": "spectrum_ps.spectrum_ps.doc_events.ticket_payment.stamp_paid_on",
	},
	"User": {"on_update": "spectrum_ps.spectrum_ps.doc_events.user.check_and_add_role"},
	"ToDo": {
		"after_insert": [
			"spectrum_ps.spectrum_ps.doc_events.todo.add_assigned_user",
			"spectrum_ps.handlers.on_todo_change",
		],
		"before_save": "spectrum_ps.spectrum_ps.doc_events.todo.remove_assigned_user_on_cancel",
		"on_update": "spectrum_ps.handlers.on_todo_change",
		"on_trash": [
			"spectrum_ps.spectrum_ps.doc_events.todo.remove_assigned_user_on_trash",
			"spectrum_ps.handlers.on_todo_change",
		],
	},
	"Sales Invoice": {
		"on_submit": "spectrum_ps.spectrum_ps.doc_events.sales_invoice.on_sales_invoice_submit"
	},
	"Payment Entry": {
		"on_submit": [
			"spectrum_ps.spectrum_ps.doc_events.ticket_payment.on_payment_entry_submit",
			"spectrum_ps.spectrum_ps.doc_events.payment_entry.on_payment_entry_submit",
		],
	},
	"Raven Message": {
		"before_insert": "spectrum_ps.spectrum_ps.doc_events.raven_message.validate_outbound_whatsapp",
		"after_insert": [
			"spectrum_ps.spectrum_ps.doc_events.raven_message.send_outbound_whatsapp",
			"spectrum_ps.handlers.on_raven_message_insert",
		],
		"on_update": [
			"spectrum_ps.spectrum_ps.doc_events.raven_message.send_outbound_whatsapp_attachment",
			"spectrum_ps.handlers.on_raven_message_update",
		],
		"on_trash": "spectrum_ps.handlers.on_raven_message_trash",
	},
	"Raven Channel Member": {
		"after_insert": "spectrum_ps.handlers.on_channel_member_insert",
		"on_trash": "spectrum_ps.handlers.on_channel_member_trash",
	},
	"Raven User": {
		"after_insert": "spectrum_ps.spectrum_ps.doc_events.raven_user.add_to_workspace",
		"on_trash": "spectrum_ps.spectrum_ps.doc_events.raven_user.remove_from_workspace",
	},
}


fixtures = [
	{
		"dt": "Skill",
		"filters": [
			["name", "in", ["CCTV", "Home Inspector", "General", "Appliances", "Plumber", "Electrician"]]
		],
	},
	{
		"dt": "Item Group",
		"filters": [["name", "in", ["Services"]]],
	},
	{
		"dt": "Item",
		"filters": [
			[
				"name",
				"in",
				[
					"SRV-GENERAL-QUOTE",
					"SRV-APPLIANCE-QUOTE",
					"SRV-PLUMBING-QUOTE",
					"SRV-ELECTRICIAN-QUOTE",
					"SRV-INSPECTION-R3",
					"SRV-INSPECTION-R2",
					"SRV-INSPECTION-S3",
					"SRV-INSPECTION-S2",
					"SRV-INSPECTION-S1",
					"SRV-INSPECTION-T3",
					"SRV-INSPECTION-T2",
					"SRV-INSPECTION-T1",
					"SRV-INSPECTION-R1",
				],
			]
		],
	},
	{
		"dt": "Price List",
		"filters": [["name", "in", ["Standard Selling"]]],
	},
	{
		"dt": "Item Price",
		"filters": [
			[
				"name",
				"in",
				[
					"0175nvnipr",
					"fvdjcpop2u",
					"mfl5ps6hd7",
					"agpmdo85gm",
					"agrkqiq0ji",
					"agkv5uf8mh",
					"agm5v192qc",
					"agou8c304u",
					"agdo7av7vb",
					"agg7jht2rn",
					"agipm9ap8h",
					"4b7u94bqbd",
				],
			]
		],
	},
	{
		"dt": "Number Card",
		"filters": [["name", "in", ["New Ticket", "Ongoing Ticket", "Completed"]]],
	},
	{
		"dt": "Dashboard Chart",
		"filters": [["name", "in", ["Ticket by Status", "Ticket Over Time", "Payments Revenue Over Time"]]],
	},
	{
		"dt": "Dashboard",
		"filters": [["name", "in", ["Spectrum PS Dashboard SalesOrder"]]],
	},
	{
		"dt": "Custom Field",
		"filters": [
			[
				"dt",
				"in",
				[
					"Customer",
					"Item",
					"Address",
					"Sales Order",
					"Sales Order Item",
				],
			]
		],
	},
	{
		"dt": "Role",
		"filters": [["name", "in", ["Technician", "Spectrum PS User"]]],
	},
	{
		"dt": "Workflow State",
		"filters": [
			[
				"name",
				"in",
				[
					"Accepted",
					"Assigned",
					"Cancelled",
					"Closed",
					"Completed",
					"In Progress",
					"New",
					"On Hold",
					"Paid",
					"Reopened",
					"Resolved",
				],
			]
		],
	},
	{
		"dt": "Workflow Action Master",
		"filters": [
			[
				"name",
				"in",
				[
					"Accept",
					"Assign",
					"Cancel",
					"Close",
					"Confirm",
					"Payment",
					"Put on Hold",
					"Reject",
					"Reopen",
					"Resolve",
					"Review",
					"Start Work",
				],
			]
		],
	},
	{
		"dt": "Workflow",
		"filters": [["name", "in", ["Track status"]]],
	},
	{
		"dt": "Notification",
		"filters": [
			[
				"name",
				"in",
				[
					"Admin Notification - Ticket Created",
					"Admin Notification - Work in Progress",
					"Admin Notification - Work Resolved",
					"Sales Order Aging",
					"Sales Order Paid Aging",
					"Payment confirmation",
					"Sales invoice notification",
					"Sales Order Completed",
					"Sales Order Created",
					"Sales Order Created - Realtor",
					"Sales Order Completed - Realtor",
				],
			]
		],
	},
]

# Scheduled Tasks
# ---------------

# scheduler_events = {
# 	"all": [
# 		"spectrum_ps.tasks.all"
# 	],
# 	"daily": [
# 		"spectrum_ps.tasks.daily"
# 	],
# 	"hourly": [
# 		"spectrum_ps.tasks.hourly"
# 	],
# 	"weekly": [
# 		"spectrum_ps.tasks.weekly"
# 	],
# 	"monthly": [
# 		"spectrum_ps.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "spectrum_ps.install.before_tests"

# Extend DocType Class
# ------------------------------
#
# Specify custom mixins to extend the standard doctype controller.
# extend_doctype_class = {
# 	"Task": "spectrum_ps.custom.task.CustomTaskMixin"
# }

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "spectrum_ps.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "spectrum_ps.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["spectrum_ps.utils.before_request"]
# after_request = ["spectrum_ps.utils.after_request"]

# Job Events
# ----------
# before_job = ["spectrum_ps.utils.before_job"]
# after_job = ["spectrum_ps.utils.after_job"]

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
# 	"spectrum_ps.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []
