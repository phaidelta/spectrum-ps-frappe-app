from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from frappe.tests import IntegrationTestCase

from spectrum_ps import logger


class TestLogError(IntegrationTestCase):
	def test_creates_error_log_and_writes_file(self):
		error_log = SimpleNamespace(name="ERR-1", method="Something failed", error="Traceback ...")
		file_logger = MagicMock()
		with (
			patch.object(logger.frappe, "log_error", return_value=error_log) as frappe_log_error,
			patch.object(logger, "get_logger", return_value=file_logger),
		):
			result = logger.log_error(
				title="Something failed",
				message="Traceback ...",
				reference_doctype="ToDo",
				reference_name="TODO-1",
			)

		self.assertIs(result, error_log)
		frappe_log_error.assert_called_once_with(
			title="Something failed",
			message="Traceback ...",
			reference_doctype="ToDo",
			reference_name="TODO-1",
		)
		file_logger.error.assert_called_once()
		args = file_logger.error.call_args.args
		self.assertEqual(args[1:], ("Something failed", " [ToDo TODO-1]", "ERR-1", "Traceback ..."))

	def test_file_still_gets_error_when_error_log_fails(self):
		file_logger = MagicMock()
		with (
			patch.object(logger.frappe, "log_error", side_effect=RuntimeError("db down")),
			patch.object(logger, "get_logger", return_value=file_logger),
			self.assertRaises(RuntimeError),
		):
			logger.log_error(title="Something failed", message="details")

		file_logger.exception.assert_called_once()
		self.assertIn("details", file_logger.exception.call_args.args)
