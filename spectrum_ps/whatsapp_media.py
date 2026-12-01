"""WhatsApp attachments: saving inbound Twilio media and giving Twilio a link to outbound files."""

import io
import mimetypes
from urllib.parse import urlencode

import frappe
from frappe.utils import get_url

from .integrations.twilio import download_twilio_media
from .logger import get_logger

logger = get_logger()

MEDIA_LINK_TTL_SECONDS = 7 * 24 * 60 * 60
"""How long a file link handed to Twilio (or shown in a template fallback) keeps working"""

_MEDIA_TOKEN_CACHE_PREFIX = "spectrum_ps:whatsapp_media:"

RAVEN_IMAGE_EXTENSIONS = ("jpg", "jpeg", "png", "gif", "webp")
"""Extensions Raven shows as an Image message rather than a File message"""


def _extension_for(content_type: str) -> str:
	content_type = (content_type or "").split(";")[0].strip().lower()
	if content_type == "image/jpeg":
		return ".jpg"
	return mimetypes.guess_extension(content_type) or ".bin"


def save_inbound_media(media_url: str, content_type: str, message_sid: str, index: int):
	"""Download one attachment of an inbound WhatsApp message and save it as a private File."""
	content = download_twilio_media(media_url)
	file_name = (
		f"whatsapp-{message_sid or frappe.generate_hash(length=10)}-{index}{_extension_for(content_type)}"
	)

	return frappe.get_doc(
		{
			"doctype": "File",
			"file_name": file_name,
			"content": content,
			"is_private": 1,
		}
	).insert(ignore_permissions=True)


def attach_file_to_message(file_doc, message_id: str):
	"""Attach the File to its Raven Message, so people who can read the message can open the file.

	Images also get the dimensions Raven stores for its own uploads, so the chat can reserve space.
	"""
	file_doc.db_set(
		{
			"attached_to_doctype": "Raven Message",
			"attached_to_name": message_id,
			"attached_to_field": "file",
		}
	)

	if (file_doc.file_name or "").rsplit(".", 1)[-1].lower() not in ("jpg", "jpeg", "png"):
		return

	try:
		from PIL import Image

		with Image.open(io.BytesIO(file_doc.get_content())) as image:
			width, height = image.size
	except Exception:
		logger.warning("Could not read image size of %s", file_doc.name)
		return

	# Same thumbnail box as Raven's own upload_file_with_message
	if width > height:
		thumbnail_width = min(width, 480)
		thumbnail_height = int(height * thumbnail_width / width)
	else:
		thumbnail_height = min(height, 320)
		thumbnail_width = int(width * thumbnail_height / height)

	frappe.db.set_value(
		"Raven Message",
		message_id,
		{
			"image_width": width,
			"image_height": height,
			"thumbnail_width": thumbnail_width,
			"thumbnail_height": thumbnail_height,
		},
		update_modified=False,
	)


def get_public_media_url(file_url: str) -> str | None:
	"""A link Twilio can fetch without logging in.

	Public files are linked directly. Private files (Raven stores uploads as private) get a random,
	expiring token served by `spectrum_ps.api.whatsapp_media`.
	"""
	if not file_url:
		return None

	if not file_url.startswith("/private/"):
		return get_url(file_url)

	file_name = frappe.db.get_value("File", {"file_url": file_url}, "name")
	if not file_name:
		logger.warning("No File record for %s; cannot share it on WhatsApp", file_url)
		return None

	token = frappe.generate_hash(length=32)
	frappe.cache.set_value(
		f"{_MEDIA_TOKEN_CACHE_PREFIX}{token}", file_name, expires_in_sec=MEDIA_LINK_TTL_SECONDS
	)
	return get_url(f"/api/method/spectrum_ps.api.whatsapp_media?{urlencode({'token': token})}")


def get_file_for_media_token(token: str):
	"""The File a media token points to, or None if the token is unknown or expired."""
	if not token or not isinstance(token, str):
		return None

	file_name = frappe.cache.get_value(f"{_MEDIA_TOKEN_CACHE_PREFIX}{token}")
	if not file_name:
		return None

	try:
		return frappe.get_doc("File", file_name)
	except frappe.DoesNotExistError:
		return None


def is_image(file_url: str) -> bool:
	return (file_url or "").rsplit(".", 1)[-1].lower() in RAVEN_IMAGE_EXTENSIONS
