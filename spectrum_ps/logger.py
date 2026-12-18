import frappe


def get_logger():
	return frappe.logger("spectrum_ps", allow_site=True, file_count=50)


def log_error(title=None, message=None, reference_doctype=None, reference_name=None, **kwargs):
	"""`frappe.log_error` that also writes the error to spectrum_ps.log.

	Takes the same arguments and returns the Error Log, so it shows in the desk/admin UI
	as before. The file line carries the Error Log name so the two can be matched up.
	"""
	try:
		error_log = frappe.log_error(
			title=title,
			message=message,
			reference_doctype=reference_doctype,
			reference_name=reference_name,
			**kwargs,
		)
	except Exception:
		# The Error Log itself could not be written; keep the original error in the file.
		get_logger().exception(
			"Could not create Error Log for %r (%s %s): %s",
			title,
			reference_doctype or "",
			reference_name or "",
			message or frappe.get_traceback(),
		)
		raise

	reference = f" [{reference_doctype} {reference_name}]" if reference_doctype and reference_name else ""
	get_logger().error(
		"%s%s (Error Log %s)\n%s",
		getattr(error_log, "method", None) or title,
		reference,
		getattr(error_log, "name", None) or ("queued" if kwargs.get("defer_insert") else "not saved"),
		getattr(error_log, "error", None) or message or "",
	)
	return error_log
