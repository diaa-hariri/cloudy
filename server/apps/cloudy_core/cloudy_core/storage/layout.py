"""Physical storage layout (storage review of 2026-12-12; docs/implementation/STORAGE-LAYOUT.md).

Cloudy Core decides where each object lives and records the path, relative to the storage root, on
its Blob (`storage_path`). The transfer service accepts only these forms (transfer/internal/objects),
and the file name is always the object key, so no client value ever reaches a path:

    library/<account>/<YYYY>/<MM>/<DD>/<key>[.<ext>]   photos and videos, by capture date
    objects/<k[32:34]>/<k[34:36]>/<key>                 every other file (random tail of the UUIDv7)
    objects/<k[0:2]>/<k[2:4]>/<key>                     legacy layout: an empty storage_path

<account> is the owner's Cloudy Account id (a UUID, never an e-mail address). The date is the local
capture date the library shows (see `placement_date`); the original file name stays in the database.
"""

from __future__ import annotations

import re
from datetime import date, datetime

import frappe
from frappe.utils import get_datetime, now_datetime

KEY = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
LIBRARY_RE = re.compile(
	rf"^library/({KEY})/([12][0-9]{{3}})/(0[1-9]|1[0-2])/(0[1-9]|[12][0-9]|3[01])/({KEY})(\.[a-z0-9]{{1,10}})?$"
)
OPAQUE_RE = re.compile(rf"^objects/([0-9a-f]{{2}})/([0-9a-f]{{2}})/({KEY})$")
KEY_RE = re.compile(rf"^{KEY}$")
EXT_RE = re.compile(r"^[a-z0-9]{1,10}$")

# Extensions by type, when the original name has none usable.
TYPE_EXT = {
	"image/jpeg": "jpg",
	"image/png": "png",
	"image/gif": "gif",
	"image/webp": "webp",
	"image/avif": "avif",
	"image/heic": "heic",
	"image/heif": "heif",
	"image/heic-sequence": "heics",
	"image/tiff": "tif",
	"image/bmp": "bmp",
	"image/x-adobe-dng": "dng",
	"image/dng": "dng",
	"video/quicktime": "mov",
	"video/mp4": "mp4",
	"video/x-m4v": "m4v",
	"video/webm": "webm",
	"video/x-matroska": "mkv",
	"video/3gpp": "3gp",
	"video/mpeg": "mpg",
	"video/x-msvideo": "avi",
	"video/x-ms-wmv": "wmv",
	"video/x-ms-asf": "asf",
}


def legacy_rel(key: str) -> str:
	return f"objects/{key[0:2]}/{key[2:4]}/{key}"


def opaque_rel(key: str) -> str:
	return f"objects/{key[32:34]}/{key[34:36]}/{key}"


def library_rel(account: str, when: date | datetime, key: str, ext: str = "") -> str:
	suffix = f".{ext}" if ext else ""
	return f"library/{account}/{when.year:04d}/{when.month:02d}/{when.day:02d}/{key}{suffix}"


def effective(key: str, rel: str | None) -> str:
	"""The relative path an object has now (legacy when none is recorded)."""
	return rel or legacy_rel(key)


def valid_rel(key: str, rel: str | None) -> bool:
	if not KEY_RE.match(key or ""):
		return False
	if not rel:
		return True
	m = LIBRARY_RE.match(rel)
	if m:
		return m.group(5) == key
	m = OPAQUE_RE.match(rel)
	return bool(m) and m.group(3) == key and rel in (legacy_rel(key), opaque_rel(key))


def key_of(rel: str) -> str | None:
	m = LIBRARY_RE.match(rel or "")
	if m:
		return m.group(5)
	m = OPAQUE_RE.match(rel or "")
	return m.group(3) if m and valid_rel(m.group(3), rel) else None


def extension(filename: str | None, content_type: str | None) -> str:
	"""A safe lower-case extension: the original name's when it is plain, else one for the type."""
	name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
	if "." in name.strip("."):
		ext = name.rsplit(".", 1)[1].strip().lower()
		if EXT_RE.match(ext):
			return ext
	return TYPE_EXT.get((content_type or "").split(";")[0].strip().lower(), "")


def is_library_type(content_type: str | None) -> bool:
	from cloudy_core.storage import media

	return media.kind_of(content_type) in ("image", "video")


def placement_date(blob: str | None = None, upload: str | None = None, committed=None) -> datetime:
	"""The capture date that places a photo or video, most trusted first:
	1. what the apps know (hook `cloudy_storage_date`: Lens gives its asset's date, which is the file's
	   own metadata or the owner's correction, or the date the device reported while uploading);
	2. the date in the file's own metadata (Cloudy Media Item);
	3. when the file was stored (upload time).
	Dates outside 1900..next year are not trusted (broken clocks, zeroed EXIF)."""
	for hook in frappe.get_hooks("cloudy_storage_date"):
		value = _plausible(frappe.get_attr(hook)(blob=blob, upload=upload))
		if value:
			return value
	if blob:
		value = _plausible(frappe.db.get_value("Cloudy Media Item", blob, "taken_at"))
		if value:
			return value
	return _plausible(committed) or now_datetime()


def _plausible(value) -> datetime | None:
	if not value:
		return None
	try:
		value = get_datetime(value)
	except Exception:
		return None
	if not value or value.year < 1900 or value.year > now_datetime().year + 1:
		return None
	return value


def account_of(user: str) -> str | None:
	return frappe.db.get_value("Cloudy Account", {"user": user}, "name") if user else None


def target_rel(
	key: str,
	user: str,
	content_type: str | None,
	filename: str | None,
	blob: str | None = None,
	upload: str | None = None,
	committed=None,
) -> str:
	"""Where an object belongs. A photo or video of an owner without an account (erased) keeps an
	opaque path: there is no library to place it in."""
	account = account_of(user) if is_library_type(content_type) else None
	if account:
		when = placement_date(blob=blob, upload=upload, committed=committed)
		return library_rel(account, when, key, extension(filename, content_type))
	return opaque_rel(key)
