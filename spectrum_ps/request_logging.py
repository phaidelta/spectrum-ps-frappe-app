"""Log API calls that fail with a 4xx error.

Frappe writes an Error Log only for 5xx errors (or in developer mode), so a whitelisted method that
throws a PermissionError, ValidationError and so on leaves nothing but a bare status line in the web
server's log, and the caller (e.g. Twilio) sees the traceback but we do not. This `after_request`
hook writes every such failure to spectrum_ps.log, and also to the Error Log when nobody would
otherwise see it: a call to one of this app's methods made without a login (webhooks, the public
site), except 404 and 429. Signed-in users already see the message in the UI, so theirs stay in the
file only.
"""

import json

import frappe

from spectrum_ps.logger import get_logger, log_error

APP_METHOD_PREFIX = "/api/method/spectrum_ps."
FILE_ONLY_STATUSES = {404, 429}
"""Not found and rate-limited calls are routine (bots, expired links), so they go to the file only."""
MAX_BODY_CHARS = 20000
"""Responses larger than this are not parsed for the error (an error response is small)."""


def after_request(response=None, request=None):
	try:
		_log_failed_api_call(response, request)
	except Exception:
		# Logging must never break the response
		get_logger().exception("Could not log failed API call")


def _log_failed_api_call(response, request):
	if response is None or request is None:
		return
	path = getattr(request, "path", "") or ""
	status = getattr(response, "status_code", 0) or 0
	if not path.startswith("/api/") or not 400 <= status < 500:
		return
	if frappe.flags.get("spectrum_ps_api_error_logged"):
		# Already logged with more detail by the method itself
		return

	error = _error_from_response(response)
	user = frappe.session.user if getattr(frappe.local, "session", None) else "Guest"
	summary = (
		f"{request.method} {path} → {status} {error.get('exc_type') or ''}".rstrip()
		+ f" (user {user}, from {_client_ip(request)})"
	)
	details = "\n".join(part for part in (summary, error.get("message"), error.get("traceback")) if part)

	if user == "Guest" and path.startswith(APP_METHOD_PREFIX) and status not in FILE_ONLY_STATUSES:
		method = path[len("/api/method/") :]
		title = f"API call failed: {method} ({error.get('exc_type') or status})"
		# The request was rolled back, so the Error Log is inserted deferred; log_error also writes
		# spectrum_ps.log.
		log_error(title=title, message=details, defer_insert=True)
	else:
		get_logger().warning("API call failed: %s", details)


def _client_ip(request) -> str:
	forwarded = request.headers.get("X-Forwarded-For") if getattr(request, "headers", None) else None
	return (forwarded or "").split(",")[0].strip() or getattr(request, "remote_addr", None) or "unknown"


def _error_from_response(response) -> dict:
	"""exc_type, message(s) and traceback from Frappe's JSON error response, where there are any."""
	if getattr(response, "is_streamed", False) or getattr(response, "direct_passthrough", False):
		return {}
	if "json" not in (getattr(response, "content_type", "") or ""):
		return {}
	text = response.get_data(as_text=True)
	if len(text) > MAX_BODY_CHARS:
		return {}
	try:
		body = json.loads(text)
	except ValueError:
		return {}
	if not isinstance(body, dict):
		return {}

	messages = []
	for raw in _loads_list(body.get("_server_messages")):
		try:
			message = json.loads(raw) if isinstance(raw, str) else raw
		except ValueError:
			message = raw
		messages.append(str(message.get("message") if isinstance(message, dict) else message))

	traceback = "\n".join(str(t) for t in _loads_list(body.get("exc")))
	return {
		"exc_type": body.get("exc_type") or "",
		"message": "\n".join(m for m in messages if m) or body.get("exception") or "",
		"traceback": traceback,
	}


def _loads_list(value) -> list:
	if not value:
		return []
	if isinstance(value, str):
		try:
			value = json.loads(value)
		except ValueError:
			return [value]
	return value if isinstance(value, list) else [value]
