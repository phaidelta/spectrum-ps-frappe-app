import frappe


def execute():
	frappe.delete_doc("Custom Field", "Customer-rating", ignore_missing=True)
