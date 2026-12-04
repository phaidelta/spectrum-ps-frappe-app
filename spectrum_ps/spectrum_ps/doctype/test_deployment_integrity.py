import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from spectrum_ps import hooks, setup
from spectrum_ps.spectrum_ps.doc_events.todo import remove_assigned_user


def read_fixture_records(fixtures_path, doctype):
	for fixture_path in sorted(fixtures_path.glob("*.json")):
		records = json.loads(fixture_path.read_text())
		if any(record.get("doctype") == doctype for record in records):
			return records
	return []


class TestDeploymentIntegrity(IntegrationTestCase):
	def test_ground_truth_requirements_exist_in_source(self):
		app_path = Path(frappe.get_app_path("spectrum_ps"))
		ground_truth = json.loads((app_path / "deployment_ground_truth.json").read_text())
		doctype_path = app_path / "spectrum_ps" / "doctype"
		source_doctypes = {json.loads(path.read_text())["name"] for path in doctype_path.glob("*/*.json")}

		missing_doctypes = sorted(set(ground_truth["app_doctypes"]) - source_doctypes)
		self.assertEqual(
			missing_doctypes,
			[],
			f"Required app DocTypes are missing from spectrum_ps/doctype: {', '.join(missing_doctypes)}",
		)

		fixtures_path = app_path / "fixtures"
		custom_fields = json.loads((fixtures_path / "custom_field.json").read_text())
		source_custom_fields = {(field["dt"], field["fieldname"]) for field in custom_fields}
		missing_custom_fields = sorted(
			f"{doctype}.{fieldname}"
			for doctype, fieldnames in ground_truth["custom_fields"].items()
			for fieldname in fieldnames
			if (doctype, fieldname) not in source_custom_fields
		)
		self.assertEqual(
			missing_custom_fields,
			[],
			f"Required custom fields are missing from fixtures/custom_field.json: {', '.join(missing_custom_fields)}",
		)

		missing_records = []
		for doctype, names in ground_truth["fixture_records"].items():
			records = read_fixture_records(fixtures_path, doctype)
			source_names = {record["name"] for record in records}
			missing_records.extend(f"{doctype}: {name}" for name in names if name not in source_names)
		self.assertEqual(
			missing_records,
			[],
			f"Required fixture records are missing from source: {', '.join(missing_records)}",
		)

		workflow_records = json.loads((fixtures_path / "workflow.json").read_text())
		for workflow_name, requirement in ground_truth.get("workflows", {}).items():
			workflow = next((row for row in workflow_records if row["name"] == workflow_name), None)
			self.assertIsNotNone(workflow, f"Workflow fixture is missing: {workflow_name}")
			for fieldname in ("document_type", "is_active", "workflow_state_field"):
				self.assertEqual(workflow[fieldname], requirement[fieldname])

			actual_states = {
				(row["state"], int(row["doc_status"]), row["allow_edit"]) for row in workflow["states"]
			}
			expected_states = {
				(row["state"], row["doc_status"], row["allow_edit"]) for row in requirement["states"]
			}
			self.assertEqual(
				actual_states,
				expected_states,
				f"Workflow states differ from ground truth for {workflow_name}",
			)

			# allow_self_approval must be explicit: fixture import skips field defaults, so a missing
			# value lands as 0 and the ticket's creator gets "Self approval is not allowed".
			transition_fields = ("state", "action", "next_state", "allowed", "allow_self_approval")
			actual_transitions = {
				tuple(row.get(fieldname) for fieldname in transition_fields)
				for row in workflow["transitions"]
			}
			expected_transitions = {
				tuple(row[fieldname] for fieldname in transition_fields) for row in requirement["transitions"]
			}
			self.assertEqual(
				actual_transitions,
				expected_transitions,
				f"Workflow transitions differ from ground truth for {workflow_name}",
			)

		for doctype, requirement in ground_truth["setup_records"].items():
			self.assertEqual(
				getattr(setup, requirement["constant"], None),
				requirement["value"],
				f"Required setup record {doctype} {requirement['value']} is missing from setup.py",
			)

	def test_app_doctypes_are_installed(self):
		doctype_path = Path(frappe.get_app_path("spectrum_ps")) / "spectrum_ps" / "doctype"
		doctype_definitions = [json.loads(path.read_text()) for path in doctype_path.glob("*/*.json")]
		self.assertTrue(doctype_definitions, "No Spectrum PS DocType definitions were found")

		missing = [
			definition["name"]
			for definition in doctype_definitions
			if not frappe.db.exists("DocType", definition["name"])
		]
		self.assertEqual(missing, [], f"App DocTypes are not installed: {', '.join(missing)}")

	def test_integration_doctypes_are_installed(self):
		fixtures_path = Path(frappe.get_app_path("spectrum_ps")) / "fixtures"
		ground_truth = json.loads(
			(Path(frappe.get_app_path("spectrum_ps")) / "deployment_ground_truth.json").read_text()
		)
		custom_fields = json.loads((fixtures_path / "custom_field.json").read_text())
		required_doctypes = (
			set(hooks.doc_events)
			| set(ground_truth["integration_doctypes"])
			| {field["dt"] for field in custom_fields}
			| {
				"Raven Channel",
				"Raven Channel Member",
				"Raven Workspace",
				"Raven Workspace Member",
			}
		)

		missing = sorted(doctype for doctype in required_doctypes if not frappe.db.exists("DocType", doctype))
		self.assertEqual(missing, [], f"Integration DocTypes are not installed: {', '.join(missing)}")

	def test_custom_field_fixtures_are_installed(self):
		fixtures_path = Path(frappe.get_app_path("spectrum_ps")) / "fixtures"
		custom_fields = json.loads((fixtures_path / "custom_field.json").read_text())
		self.assertTrue(custom_fields, "No custom fields are defined in the fixture")

		missing_doctypes = sorted(
			{field["dt"] for field in custom_fields if not frappe.db.exists("DocType", field["dt"])}
		)
		self.assertEqual(
			missing_doctypes,
			[],
			f"DocTypes customized by Spectrum PS are not installed: {', '.join(missing_doctypes)}",
		)

		missing_fields = [
			f"{field['dt']}.{field['fieldname']}"
			for field in custom_fields
			if not frappe.db.exists("Custom Field", {"dt": field["dt"], "fieldname": field["fieldname"]})
			or not frappe.get_meta(field["dt"]).has_field(field["fieldname"])
		]
		self.assertEqual(
			missing_fields,
			[],
			f"Custom fields are missing or not applied: {', '.join(missing_fields)}",
		)

	def test_fixture_records_are_installed(self):
		fixtures_path = Path(frappe.get_app_path("spectrum_ps")) / "fixtures"
		missing_records = []

		for fixture in hooks.fixtures:
			doctype = fixture["dt"]
			records = read_fixture_records(fixtures_path, doctype)
			missing_records.extend(
				f"{doctype}: {record['name']}"
				for record in records
				if not frappe.db.exists(doctype, record["name"])
			)

		self.assertEqual(
			missing_records,
			[],
			f"Fixture records are not installed: {', '.join(missing_records)}",
		)

	def test_workflow_fixtures_are_installed_with_all_states_and_transitions(self):
		app_path = Path(frappe.get_app_path("spectrum_ps"))
		ground_truth = json.loads((app_path / "deployment_ground_truth.json").read_text())
		for workflow_name, requirement in ground_truth.get("workflows", {}).items():
			workflow = frappe.get_doc("Workflow", workflow_name)
			self.assertEqual(workflow.document_type, requirement["document_type"])
			self.assertEqual(int(workflow.is_active), requirement["is_active"])
			self.assertEqual(workflow.workflow_state_field, requirement["workflow_state_field"])

			actual_states = {(row.state, int(row.doc_status), row.allow_edit) for row in workflow.states}
			expected_states = {
				(row["state"], row["doc_status"], row["allow_edit"]) for row in requirement["states"]
			}
			self.assertEqual(
				actual_states,
				expected_states,
				f"Installed workflow states differ from ground truth for {workflow_name}",
			)

			transition_fields = ("state", "action", "next_state", "allowed", "allow_self_approval")
			actual_transitions = {
				(row.state, row.action, row.next_state, row.allowed, int(row.allow_self_approval or 0))
				for row in workflow.transitions
			}
			expected_transitions = {
				tuple(row[fieldname] for fieldname in transition_fields) for row in requirement["transitions"]
			}
			self.assertEqual(
				actual_transitions,
				expected_transitions,
				f"Installed workflow transitions differ from ground truth for {workflow_name}",
			)

	def test_setup_created_custom_permissions_exist(self):
		required_permissions = {
			"Sales Order",
			"Raven Channel",
			"Raven User",
			"Raven Workspace Member",
			"Customer",
		}
		missing = sorted(
			doctype
			for doctype in required_permissions
			if not frappe.db.exists("Custom DocPerm", {"parent": doctype, "role": "Technician"})
		)
		self.assertEqual(
			missing,
			[],
			f"Technician permissions are not installed for: {', '.join(missing)}",
		)

	def test_standard_permissions_are_preserved_as_custom_permissions(self):
		for doctype in ("Sales Order", "Customer", "Raven Channel", "Raven User", "Raven Workspace Member"):
			standard_permissions = frappe.get_all(
				"DocPerm",
				filters={"parent": doctype},
				fields=["role", "permlevel", "read", "write", "create"],
			)
			custom_permissions = frappe.get_all(
				"Custom DocPerm",
				filters={"parent": doctype},
				fields=["role", "permlevel", "read", "write", "create"],
			)
			custom_by_key = {
				(permission.role, permission.permlevel): permission for permission in custom_permissions
			}

			for standard_permission in standard_permissions:
				key = (standard_permission.role, standard_permission.permlevel)
				self.assertIn(
					key,
					custom_by_key,
					f"{doctype} permission for {standard_permission.role} at level "
					f"{standard_permission.permlevel} was not preserved",
				)
				if standard_permission.role in ("System Manager", "Sales Manager"):
					custom_permission = custom_by_key[key]
					for fieldname in ("read", "write", "create"):
						self.assertEqual(
							custom_permission[fieldname],
							standard_permission[fieldname],
							f"{doctype} {fieldname} permission changed for {standard_permission.role}",
						)

	def test_setup_created_raven_workspace_exists(self):
		self.assertTrue(
			frappe.db.exists(
				"Raven Workspace",
				{"workspace_name": "Customer communications"},
			),
			"Setup did not create the Customer communications Raven Workspace",
		)

	def test_setup_created_item_group_root_exists(self):
		self.assertTrue(
			frappe.db.exists("Item Group", setup.ITEM_GROUP_ROOT_NAME),
			f"Setup did not create the {setup.ITEM_GROUP_ROOT_NAME} Item Group root",
		)

	def test_remove_assigned_user_keeps_system_managers(self):
		doc = SimpleNamespace(
			reference_type="Sales Order",
			allocated_to="manager@example.com",
			reference_name="SAL-ORD-0001",
			name="TODO-0001",
		)

		with (
			patch(
				"spectrum_ps.spectrum_ps.doc_events.todo.frappe.db.exists",
				return_value=True,
			),
			patch("spectrum_ps.spectrum_ps.doc_events.todo.frappe.call") as raven_call,
		):
			remove_assigned_user(doc)

		raven_call.assert_not_called()

	def test_sales_order_naming_series_is_added_and_defaulted(self):
		setup.setup_sales_order_naming()

		naming_series = frappe.get_meta("Sales Order").get_field("naming_series")
		options = naming_series.options.splitlines()
		self.assertEqual(naming_series.default, setup.SALES_ORDER_SERIES)
		self.assertEqual(options[0], setup.SALES_ORDER_SERIES)
		self.assertEqual(options.count(setup.SALES_ORDER_SERIES), 1)
