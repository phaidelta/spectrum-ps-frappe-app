import frappe

# Left over from the Helpdesk setup. Its Number Cards and Dashboard Charts no longer exist, and
# Frappe checks every dashboard's cards and charts when the desk boots, so each desk load logged
# "Number Card ... not found" and "Dashboard Chart ... not found" errors.
DASHBOARD = "Spectrum PS Dashboard"


def execute():
	frappe.delete_doc("Dashboard", DASHBOARD, ignore_missing=True, force=True)
