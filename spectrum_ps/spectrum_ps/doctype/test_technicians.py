from unittest.mock import patch

from frappe.tests import IntegrationTestCase

from spectrum_ps import technicians

ROLE_AND_RECORD = "tech@x.com"
ROLE_ONLY = "norecord@x.com"
RECORD_ONLY = "former@x.com"


def fake_get_all(doctype, filters=None, **kwargs):
	if doctype == "Has Role":
		assert filters["role"] == "Technician"
		return [user for user in (ROLE_AND_RECORD, ROLE_ONLY) if user in filters["parent"][1]]
	if doctype == "Technician":
		return [user for user in (ROLE_AND_RECORD, RECORD_ONLY) if user in filters["user"][1]]
	raise AssertionError(doctype)


class TestTechnicians(IntegrationTestCase):
	def test_role_decides_not_the_record(self):
		with patch.object(technicians.frappe, "get_all", side_effect=fake_get_all):
			self.assertEqual(
				technicians.technician_user_ids([ROLE_AND_RECORD, ROLE_ONLY, RECORD_ONLY, "other@x.com"]),
				{ROLE_AND_RECORD, ROLE_ONLY},
			)
			self.assertTrue(technicians.is_technician(ROLE_AND_RECORD))
			self.assertFalse(technicians.is_technician(RECORD_ONLY))

	def test_technician_without_a_record_is_logged(self):
		with (
			patch.object(technicians.frappe, "get_all", side_effect=fake_get_all),
			patch.object(technicians.frappe, "logger") as logger,
		):
			technicians.technician_user_ids([ROLE_AND_RECORD, ROLE_ONLY])
		warning = logger.return_value.warning
		warning.assert_called_once()
		self.assertEqual(warning.call_args.args[-1], ROLE_ONLY)

	def test_no_warning_when_every_technician_has_a_record(self):
		with (
			patch.object(technicians.frappe, "get_all", side_effect=fake_get_all),
			patch.object(technicians.frappe, "logger") as logger,
		):
			technicians.technician_user_ids([ROLE_AND_RECORD, RECORD_ONLY])
		logger.return_value.warning.assert_not_called()

	def test_empty_input_queries_nothing(self):
		with patch.object(technicians.frappe, "get_all") as get_all:
			self.assertEqual(technicians.technician_user_ids([None, ""]), set())
			self.assertFalse(technicians.is_technician(None))
		get_all.assert_not_called()
