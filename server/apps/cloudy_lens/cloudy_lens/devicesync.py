"""Device libraries, album synchronization and source evidence (D-175, LENS-SOURCE-EVIDENCE.md §4).

An iPhone's photo library is a *device library* of the account (a random id the app keeps in the Keychain).
The person picks which of its albums are synchronized; each selected *device album* links to one Lens album
the person owns. Synchronization is one way (device -> Lens) and never destructive:

- every Lens album item records how it got there: `manual` (a person added it in Cloudy) and/or one row per
  device album in `ITEM_SOURCES`. Synchronization adds and removes only its own rows; an item leaves the
  album only when no provenance is left;
- an item the person removes from a synced album in Cloudy becomes an *exclusion*: synchronization never
  adds it back (the person can choose "Add back");
- deleting a photo on the phone, a device album disappearing, or deselecting it never deletes or trashes a
  photo, and never removes an album unless the person chooses so;
- a device album is never matched to an existing album by name; linking to an existing album is explicit.

Membership rows hold the device's own item key (`ios:<localIdentifier>`, the same key backup uses as the
asset `source`) and, for items another device backed up, the SHA-256 the phone computed; they resolve to
the library's asset when it exists, now or later. Applying memberships to Lens albums runs in the
background (`apply`), in bounded chunks, so a first sync of 100,000 memberships never blocks a request.

Tables are plain InnoDB tables (like the duplicate and face tables) with the indexes the queries need.
Album titles, memberships and evidence are personal data: never logged, deleted with the account.
"""

from __future__ import annotations

import hashlib
import json
import uuid

import frappe
from cloudy_core import jobs
from cloudy_core.api.router import ApiError
from cloudy_core.apps import when_enabled
from frappe.utils import cint, now_datetime

LIBRARIES = "cloudy_lens_device_library"
ALBUMS = "cloudy_lens_device_album"
MEMBERS = "cloudy_lens_device_member"
ITEM_SOURCES = "cloudy_lens_album_item_source"
EXCLUSIONS = "cloudy_lens_album_exclusion"

MAX_ALBUMS_PER_REQUEST = 500
MAX_MEMBERS_PER_REQUEST = 1000
APPLY_CHUNK = 500
APPLY_BUDGET = 20_000  # memberships per job run; the job queues itself again for the rest
KINDS = ("regular", "shared", "synced", "imported", "folder", "smart")

# iOS smart collections the app may offer (D-196), by their stable type, never by their translated name. The device
# sends `key` "smart:<type>": the same on every iPhone of the account, so all of them feed one Lens album (each its
# own provenance). Hidden, Recently Deleted and Recents are never accepted.
SMART_TITLES = {
	"favorites": ("Favorites", "Favoris", "المفضلة"),
	"recently_added": ("Recently Added", "Ajouts récents", "المضافة مؤخرًا"),
	"videos": ("Videos", "Vidéos", "الفيديوهات"),
	"screenshots": ("Screenshots", "Captures d’écran", "لقطات الشاشة"),  # noqa: RUF001 (French apostrophe)
	"screen_recordings": ("Screen Recordings", "Enregistrements d’écran", "تسجيلات الشاشة"),  # noqa: RUF001
	"selfies": ("Selfies", "Selfies", "صور السيلفي"),
	"live_photos": ("Live Photos", "Live Photos", "الصور الحية"),
	"portrait": ("Portrait", "Portrait", "البورتريه"),
	"panoramas": ("Panoramas", "Panoramas", "الصور البانورامية"),
	"bursts": ("Bursts", "Rafales", "الصور المتتابعة"),
	"slomo": ("Slo-mo", "Ralentis", "الحركة البطيئة"),
	"timelapses": ("Time-lapse", "Accélérés", "الفاصل الزمني"),
	"long_exposures": ("Long Exposure", "Pose longue", "التعريض الطويل"),
	"animated": ("Animated", "Animations", "الصور المتحركة"),
	"raw": ("RAW", "RAW", "RAW"),
	"cinematic": ("Cinematic", "Cinématique", "السينمائي"),
	"spatial": ("Spatial", "Spatiales", "المكانية"),
}
# Smart collections that mean exactly what an Organize category means: one album, never two (D-179 table).
ORGANIZE_SAME = {"screenshots": "screenshot", "screen_recordings": "screenrec"}


def smart_type(key: str, kind: str | None) -> str | None:
	"""The smart collection's type of a device album (None for a personal album or an unknown type)."""
	if kind != "smart" or not key.startswith("smart:"):
		return None
	t = key[6:]
	return t if t in SMART_TITLES else None


def smart_title(user: str, t: str) -> str:
	lang = (frappe.db.get_value("User", user, "language") or "en")[:2]
	en, fr, ar = SMART_TITLES[t]
	return {"fr": fr, "ar": ar}.get(lang, en)


# --- known applications (evidence) ---------------------------------------------------------------------

# Album titles apps create in Photos, matched on the device (case- and accent-insensitive, whole title).
# Versioned: the app keeps the list it last received and sends `known_apps_version` with its evidence.
KNOWN_APPS_VERSION = 1
KNOWN_APPS = {
	"whatsapp": ["WhatsApp", "WhatsApp Business"],
	"telegram": ["Telegram"],
	"instagram": ["Instagram"],
	"snapchat": ["Snapchat"],
	"tiktok": ["TikTok"],
	"facebook": ["Facebook"],
	"messenger": ["Messenger"],
	"signal": ["Signal"],
	"capcut": ["CapCut"],
	"threads": ["Threads"],
	"x": ["X", "Twitter"],
	"viber": ["Viber"],
	"line": ["LINE"],
	"wechat": ["WeChat"],
	"pinterest": ["Pinterest"],
	"youtube": ["YouTube"],
}
SUBTYPES = ("screenshot", "screen_recording", "live", "panorama", "hdr", "depth", "spatial", "burst")
SOURCE_TYPES = ("user_library", "cloud_shared", "itunes_synced")


def known_apps() -> dict:
	return {
		"version": KNOWN_APPS_VERSION,
		"apps": [{"id": k, "titles": v} for k, v in KNOWN_APPS.items()],
	}


def clean_origin(value: dict | None) -> str | None:
	"""Upload origin evidence v1, stored as compact JSON. Unknown app ids and subtypes are dropped, so the
	stored evidence only ever holds values the classifier understands."""
	if not value:
		return None
	out = {"v": 1, "client": str(value.get("client") or "")[:32] or None}
	out["subtypes"] = sorted({s for s in value.get("subtypes") or () if s in SUBTYPES})
	if value.get("source_type") in SOURCE_TYPES:
		out["source_type"] = value["source_type"]
	out["app_albums"] = sorted({a for a in value.get("app_albums") or () if a in KNOWN_APPS})
	if value.get("known_apps_version"):
		out["known_apps_version"] = cint(value["known_apps_version"])
	if value.get("created_at"):
		out["created_at"] = str(value["created_at"])[:40]
	return json.dumps(
		{k: v for k, v in out.items() if v not in (None, [])}, separators=(",", ":"), sort_keys=True
	)


def update_evidence(user: str, items: list[dict]) -> dict:
	"""Evidence for photos already backed up (keyed by backup source); no re-upload. The classifier
	re-examines items whose evidence changed."""
	updated, unknown = 0, 0
	sources = [i["source"] for i in items]
	known = dict(
		frappe.db.sql(
			"select source, name from `tabLens Asset` where owner_user = %s and source in %s",
			(user, tuple(sources)),
		)
	)
	changed = []
	for item in items:
		asset = known.get(item["source"])
		if not asset:
			unknown += 1
			continue
		origin = clean_origin(item.get("origin"))
		if frappe.db.get_value("Lens Asset", asset, "origin") != origin:
			frappe.db.set_value("Lens Asset", asset, "origin", origin, update_modified=False)
			changed.append(asset)
		updated += 1
	if changed:
		_evidence_changed(user, changed)
	return {"updated": updated, "unknown": unknown}


def _evidence_changed(user: str, assets: list[str]) -> None:
	"""Hook point for the classifier (D-175 part 4): items whose evidence changed are examined again."""
	for hook in frappe.get_hooks("cloudy_lens_evidence_changed"):
		frappe.get_attr(hook)(user, assets)


# --- tables ----------------------------------------------------------------------------------------------


def ensure_tables() -> None:
	ascii_id = "character set ascii collate ascii_general_ci"
	frappe.db.sql_ddl(
		f"""create table if not exists `{LIBRARIES}` (
			id char(36) {ascii_id} not null primary key,
			owner_user varchar(140) not null,
			device varchar(140) {ascii_id} null,
			label varchar(80) not null,
			platform varchar(16) not null,
			evidence tinyint not null default 1,
			backup_at datetime(6) null,
			backup_done int not null default 0,
			backup_pending int not null default 0,
			backup_failed int not null default 0,
			sync_at datetime(6) null,
			created datetime(6) not null,
			last_seen datetime(6) not null,
			key owner_user (owner_user)
		) engine=InnoDB"""
	)
	frappe.db.sql_ddl(
		f"""create table if not exists `{ALBUMS}` (
			id char(36) {ascii_id} not null primary key,
			library char(36) {ascii_id} not null,
			owner_user varchar(140) not null,
			local_key char(64) {ascii_id} not null,
			title varchar(255) not null,
			folder varchar(255) null,
			kind varchar(16) not null,
			device_count int not null default 0,
			state varchar(8) not null default 'active',
			selected tinyint not null default 0,
			never tinyint not null default 0,
			album char(36) {ascii_id} null,
			title_edited tinyint not null default 0,
			device_title varchar(255) null,
			version int not null default 0,
			epoch int not null default 0,
			members int not null default 0,
			resolved int not null default 0,
			dirty tinyint not null default 0,
			updated datetime(6) not null,
			unique key library_key (library, local_key),
			key album (album),
			key owner_user (owner_user)
		) engine=InnoDB"""
	)
	frappe.db.sql_ddl(
		f"""create table if not exists `{MEMBERS}` (
			dalbum char(36) {ascii_id} not null,
			member varchar(96) {ascii_id} not null,
			sha256 char(64) {ascii_id} null,
			asset char(36) {ascii_id} null,
			epoch int not null default 0,
			primary key (dalbum, member),
			key member (member),
			key asset (asset),
			key sha256 (sha256)
		) engine=InnoDB"""
	)
	frappe.db.sql_ddl(
		f"""create table if not exists `{ITEM_SOURCES}` (
			album char(36) {ascii_id} not null,
			asset char(36) {ascii_id} not null,
			dalbum char(36) {ascii_id} not null,
			primary key (album, asset, dalbum),
			key dalbum (dalbum),
			key asset (asset)
		) engine=InnoDB"""
	)
	frappe.db.sql_ddl(
		f"""create table if not exists `{EXCLUSIONS}` (
			album char(36) {ascii_id} not null,
			asset char(36) {ascii_id} not null,
			reason varchar(16) not null,
			created datetime(6) not null,
			primary key (album, asset),
			key asset (asset)
		) engine=InnoDB"""
	)


# --- device libraries --------------------------------------------------------------------------------------


def _library(library_id: str, user: str, lock: bool = False) -> dict:
	row = frappe.db.sql(
		f"select * from `{LIBRARIES}` where id = %s and owner_user = %s" + (" for update" if lock else ""),
		(library_id, user),
		as_dict=True,
	)
	if not row:
		raise ApiError(404, "not_found", "Not found")
	return row[0]


def put_library(user: str, library_id: str, device: str | None, body: dict) -> dict:
	"""Create or refresh a device library: its name, platform, evidence setting and backup status. The
	library belongs to the account that first registered it; another account gets 404 (ids are random)."""
	now = now_datetime()
	owner = frappe.db.sql(f"select owner_user from `{LIBRARIES}` where id = %s", library_id)
	if owner and owner[0][0] != user:
		raise ApiError(404, "not_found", "Not found")
	backup = body.get("backup") or {}
	values = {
		"label": (body.get("label") or "iPhone").strip()[:80] or "iPhone",
		"platform": body.get("platform") or "ios",
		"evidence": int(body.get("evidence", True)),
		"device": device,
		"last_seen": now,
	}
	if backup:
		values.update(
			backup_at=_time(backup.get("completed_at")),
			backup_done=max(0, cint(backup.get("backed_up"))),
			backup_pending=max(0, cint(backup.get("pending"))),
			backup_failed=max(0, cint(backup.get("failed"))),
		)
	if owner:
		sets = ", ".join(f"`{k}` = %({k})s" for k in values)
		frappe.db.sql(f"update `{LIBRARIES}` set {sets} where id = %(id)s", {**values, "id": library_id})
	else:
		values.update(id=library_id, owner_user=user, created=now)
		cols = ", ".join(f"`{k}`" for k in values)
		frappe.db.sql(
			f"insert into `{LIBRARIES}` ({cols}) values ({', '.join(f'%({k})s' for k in values)})", values
		)
	return library_view(_library(library_id, user), user)


def _time(value):
	if not value:
		return None
	from cloudy_core.timeutil import to_system

	try:
		return to_system(value)
	except Exception:
		return None


def library_view(row: dict, user: str) -> dict:
	counts = frappe.db.sql(
		f"""select count(*), coalesce(sum(selected and state = 'active' and album is not null), 0)
		from `{ALBUMS}` where library = %s""",
		row["id"],
	)[0]
	device = None
	if row.get("device"):
		device = frappe.db.get_value(
			"Cloudy Device", row["device"], ["label", "status", "last_seen_at"], as_dict=True
		)
	return {
		"id": row["id"],
		"label": row["label"],
		"platform": row["platform"],
		"evidence": bool(row["evidence"]),
		"created_at": row["created"],
		"last_seen_at": row["last_seen"],
		"device": {"label": device.label, "active": device.status == "active"} if device else None,
		"backup": {
			"completed_at": row["backup_at"],
			"backed_up": cint(row["backup_done"]),
			"pending": cint(row["backup_pending"]),
			"failed": cint(row["backup_failed"]),
		},
		"albums": {"known": cint(counts[0]), "synced": cint(counts[1])},
		"sync_at": row["sync_at"],
	}


def libraries(user: str) -> list[dict]:
	rows = frappe.db.sql(
		f"select * from `{LIBRARIES}` where owner_user = %s order by last_seen desc", user, as_dict=True
	)
	return [library_view(r, user) for r in rows]


def forget_library(user: str, library_id: str) -> dict:
	"""Forget this iPhone: its device albums, memberships and provenance go; synced Lens albums stay as
	normal albums with every item they hold (items only synchronization had put there become manual).
	No photo is deleted."""
	_library(library_id, user, lock=True)
	dalbums = frappe.db.sql_list(f"select id from `{ALBUMS}` where library = %s", library_id)
	kept = 0
	for chunk in _chunks(dalbums, 200):
		# Items that stay only because of this library become ordinary (manual) items.
		frappe.db.sql(
			f"""update `tabLens Album Item` i join `{ITEM_SOURCES}` s on s.album = i.album and s.asset = i.asset
			set i.manual = 1 where s.dalbum in %s""",
			(tuple(chunk),),
		)
		kept += cint(
			frappe.db.sql(f"select count(*) from `{ITEM_SOURCES}` where dalbum in %s", (tuple(chunk),))[0][0]
		)
		frappe.db.sql(f"delete from `{ITEM_SOURCES}` where dalbum in %s", (tuple(chunk),))
		frappe.db.sql(f"delete from `{MEMBERS}` where dalbum in %s", (tuple(chunk),))
	frappe.db.sql(f"delete from `{ALBUMS}` where library = %s", library_id)
	frappe.db.sql(f"delete from `{LIBRARIES}` where id = %s", library_id)
	return {"albums_unlinked": len(dalbums), "items_kept": kept}


# --- device albums -----------------------------------------------------------------------------------------


def _album_key(local_id: str) -> str:
	"""The device's album identifier is never stored as is (it carries no meaning off the phone)."""
	return hashlib.sha256(local_id.encode()).hexdigest()


def upsert_albums(user: str, library_id: str, albums: list[dict]) -> list[dict]:
	"""The device's albums as it sees them now (titles, folders, counts, selection). New selected albums get
	a new Lens album (never matched by name); renames follow unless the title was edited in Cloudy."""
	_library(library_id, user, lock=True)
	now = now_datetime()
	out = []
	for a in albums:
		if a.get("kind") == "smart" and not smart_type(a["key"], "smart"):
			continue  # a collection this server does not know (newer app): ignored, never a regular album
		key = _album_key(a["key"])
		row = frappe.db.sql(
			f"select * from `{ALBUMS}` where library = %s and local_key = %s for update",
			(library_id, key),
			as_dict=True,
		)
		title = a["title"].strip()[:255] or "Album"
		values = {
			"title": title,
			"folder": (a.get("folder") or "").strip()[:255] or None,
			"kind": a.get("kind") if a.get("kind") in KINDS else "regular",
			"device_count": max(0, cint(a.get("count"))),
			"state": "active",
			"updated": now,
		}
		if "selected" in a:
			values["selected"] = int(bool(a["selected"]))
			if a["selected"]:
				values["never"] = 0
		if a.get("never"):
			values.update(never=1, selected=0)
		if row:
			r = row[0]
			if r["album"] and r["title"] != title and values["kind"] != "smart":
				# A smart collection's Lens album keeps its own (localised) name: phones in other languages
				# report other titles for the same collection.
				if r["title_edited"]:
					values["device_title"] = title  # shown as "Renamed on iPhone" with "Use iPhone name"
				else:
					_rename_lens_album(r["album"], title)
					values["device_title"] = None
			if values.get("selected") == 0 and r["selected"] and r["album"]:
				# Deselected: synchronization stops; the album stays with all its items (default choice).
				_freeze(r["id"])
			sets = ", ".join(f"`{k}` = %({k})s" for k in values)
			frappe.db.sql(f"update `{ALBUMS}` set {sets} where id = %(id)s", {**values, "id": r["id"]})
			dalbum = r["id"]
		else:
			dalbum = str(uuid.uuid7())
			values.update(
				id=dalbum,
				library=library_id,
				owner_user=user,
				local_key=key,
				selected=values.get("selected", 0),
			)
			cols = ", ".join(f"`{k}`" for k in values)
			frappe.db.sql(
				f"insert into `{ALBUMS}` ({cols}) values ({', '.join(f'%({k})s' for k in values)})", values
			)
		current = _album_row(dalbum)
		if current["selected"] and not current["album"] and not current["never"]:
			if t := smart_type(a["key"], current["kind"]):
				_link_smart_album(current, user, t)
			else:
				_link_new_album(current, user)
			current = _album_row(dalbum)
		out.append({"key": a["key"], **album_view(current)})
	frappe.db.sql(
		f"update `{LIBRARIES}` set sync_at = %s, last_seen = %s where id = %s", (now, now, library_id)
	)
	return out


def _album_row(dalbum: str, lock: bool = False) -> dict:
	return frappe.db.sql(
		f"select * from `{ALBUMS}` where id = %s" + (" for update" if lock else ""), dalbum, as_dict=True
	)[0]


def _owned_album(user: str, library_id: str, dalbum: str, lock: bool = False) -> dict:
	row = frappe.db.sql(
		f"select * from `{ALBUMS}` where id = %s and library = %s and owner_user = %s"
		+ (" for update" if lock else ""),
		(dalbum, library_id, user),
		as_dict=True,
	)
	if not row:
		raise ApiError(404, "not_found", "Not found")
	return row[0]


def _link_new_album(row: dict, user: str) -> None:
	from cloudy_lens import lens

	title = row["title"]
	# Same title already used by another synced album (two iPhones): "Family (iPhone 2)".
	taken = frappe.db.exists("Lens Album", {"owner_user": user, "title": title})
	if taken and frappe.db.sql(f"select 1 from `{ALBUMS}` where album = %s", taken):
		label = frappe.db.sql(f"select label from `{LIBRARIES}` where id = %s", row["library"])[0][0]
		title = f"{title} ({label})"[:140]
	album = lens.create_album(user, title, [])
	frappe.db.sql(f"update `{ALBUMS}` set album = %s, dirty = 1 where id = %s", (album, row["id"]))


def _link_smart_album(row: dict, user: str, t: str) -> None:
	"""A smart collection's Lens album: the one another iPhone of the account already feeds for the same type, or
	the Organize album that means the same (Screenshots, Screen Recordings), or a new one with the localised name.
	Never an album found by its title: a person's own "Favorites" album stays theirs."""
	from cloudy_lens import lens, organize

	album = None
	shared = frappe.db.sql(
		f"""select a.album from `{ALBUMS}` a join `tabLens Album` l on l.name = a.album
		where a.owner_user = %s and a.local_key = %s and a.kind = 'smart' and a.id != %s and a.album is not null
		limit 1""",
		(user, row["local_key"], row["id"]),
	)
	if shared:
		album = shared[0][0]
	cat = ORGANIZE_SAME.get(t)
	if not album and cat:
		album = organize.album_of(user, cat)
	if not album:
		album = lens.create_album(user, smart_title(user, t), [])
		if cat:
			organize.adopt_album(user, cat, album)  # Organize then fills this one instead of making a second
	frappe.db.sql(f"update `{ALBUMS}` set album = %s, dirty = 1 where id = %s", (album, row["id"]))


def _rename_lens_album(album: str, title: str) -> None:
	from cloudy_lens import lens

	frappe.db.set_value(
		"Lens Album",
		album,
		{"title": lens.clean_title(title), "updated_at": now_datetime()},
		update_modified=False,
	)


def _freeze(dalbum: str) -> None:
	"""Synchronization stops for this device album: its items stay in the Lens album as manual items."""
	frappe.db.sql(
		f"""update `tabLens Album Item` i join `{ITEM_SOURCES}` s on s.album = i.album and s.asset = i.asset
		set i.manual = 1 where s.dalbum = %s""",
		dalbum,
	)
	frappe.db.sql(f"delete from `{ITEM_SOURCES}` where dalbum = %s", dalbum)
	frappe.db.sql(f"update `{ALBUMS}` set album = null, dirty = 0 where id = %s", dalbum)


def album_view(r: dict) -> dict:
	album_title = frappe.db.get_value("Lens Album", r["album"], "title") if r["album"] else None
	exclusions = (
		cint(frappe.db.sql(f"select count(*) from `{EXCLUSIONS}` where album = %s", r["album"])[0][0])
		if r["album"]
		else 0
	)
	return {
		"id": r["id"],
		"title": r["title"],
		"folder": r["folder"],
		"kind": r["kind"],
		"state": r["state"],
		"selected": bool(r["selected"]),
		"never": bool(r["never"]),
		"device_count": cint(r["device_count"]),
		"members": cint(r["members"]),
		"in_cloudy": cint(r["resolved"]),
		"version": cint(r["version"]),
		"album": {"id": r["album"], "title": album_title} if r["album"] else None,
		"renamed_on_device": r["device_title"],
		"excluded_items": exclusions,
		"applying": bool(r["dirty"]),
		"updated_at": r["updated"],
	}


def list_albums(user: str, library_id: str) -> list[dict]:
	_library(library_id, user)
	rows = frappe.db.sql(
		f"select * from `{ALBUMS}` where library = %s order by folder, title", library_id, as_dict=True
	)
	return [album_view(r) for r in rows]


def album_gone(user: str, library_id: str, dalbum: str) -> dict:
	"""The album no longer exists on the device: the Lens album and its items stay, marked "No longer on
	iPhone" (the person may keep it as a normal album, the default, or delete it)."""
	_owned_album(user, library_id, dalbum, lock=True)
	frappe.db.sql(
		f"update `{ALBUMS}` set state = 'gone', updated = %s where id = %s", (now_datetime(), dalbum)
	)
	return album_view(_album_row(dalbum))


# --- memberships -------------------------------------------------------------------------------------------


def members(user: str, library_id: str, dalbum: str, body: dict) -> dict:
	"""Membership changes for one device album.

	- `{"base_version": n, "add": [...], "remove": [...]}`: a diff against version n; another version means
	  the server's view differs (another install of the library, a restore): 409, and the app sends the full
	  membership instead.
	- `{"full": {"epoch": e, "last": bool}, "add": [...]}`: full membership in pages of up to 1,000; members not
	  sent in epoch e are removed when the last page arrives. Memory stays bounded to one page.

	Members are `{"key": "ios:<localIdentifier>", "sha256": "..."?}`; the SHA-256 lets a member another
	device backed up resolve without uploading it again."""
	row = _owned_album(user, library_id, dalbum, lock=True)
	full = body.get("full")
	if not full and cint(body.get("base_version")) != cint(row["version"]):
		raise ApiError(
			409, "version_conflict", "Membership changed in the meantime", version=cint(row["version"])
		)
	epoch = cint(full.get("epoch")) if full else cint(row["epoch"])
	adds = body.get("add") or []
	if adds:
		frappe.db.sql(
			f"""insert into `{MEMBERS}` (dalbum, member, sha256, epoch) values {", ".join(["(%s, %s, %s, %s)"] * len(adds))}
			on duplicate key update epoch = values(epoch), sha256 = coalesce(values(sha256), sha256)""",
			[v for m in adds for v in (dalbum, m["key"], m.get("sha256"), epoch)],
		)
	removes = [m["key"] if isinstance(m, dict) else m for m in body.get("remove") or []]
	if removes and not full:
		frappe.db.sql(f"delete from `{MEMBERS}` where dalbum = %s and member in %s", (dalbum, tuple(removes)))
	if full and full.get("last"):
		frappe.db.sql(f"delete from `{MEMBERS}` where dalbum = %s and epoch <> %s", (dalbum, epoch))
	_resolve(user, dalbum)
	if not full or full.get("last"):
		count, resolved = frappe.db.sql(
			f"select count(*), count(asset) from `{MEMBERS}` where dalbum = %s", dalbum
		)[0]
		frappe.db.sql(
			f"""update `{ALBUMS}` set version = version + 1, epoch = %s, members = %s, resolved = %s, dirty = 1,
			updated = %s where id = %s""",
			(epoch, count, resolved, now_datetime(), dalbum),
		)
		schedule(user)
	return album_view(_album_row(dalbum))


def reconcile(user: str, library_id: str, hashes: dict[str, str]) -> dict:
	"""Full check ("Check everything"): the app sends, per device album, SHA-256 of its sorted member keys;
	the answer lists the albums whose membership differs (they then send full membership)."""
	_library(library_id, user)
	own = set(frappe.db.sql_list(f"select id from `{ALBUMS}` where library = %s", library_id))
	differ = []
	for dalbum, digest in hashes.items():
		if dalbum not in own:
			continue
		keys = frappe.db.sql_list(f"select member from `{MEMBERS}` where dalbum = %s order by member", dalbum)
		if hashlib.sha256("\n".join(keys).encode()).hexdigest() != digest:
			differ.append(dalbum)
	return {"differ": differ}


def _resolve(user: str, dalbum: str | None = None) -> None:
	"""Point unresolved members at the library's asset: by backup source first, then by SHA-256."""
	scope = "and m.dalbum = %(d)s" if dalbum else ""
	params = {"user": user, "d": dalbum}
	frappe.db.sql(
		f"""update `{MEMBERS}` m join `{ALBUMS}` d on d.id = m.dalbum
		join `tabLens Asset` a on a.owner_user = %(user)s and a.source = m.member
		set m.asset = a.name where m.asset is null and d.owner_user = %(user)s {scope}""",
		params,
	)
	frappe.db.sql(
		f"""update `{MEMBERS}` m join `{ALBUMS}` d on d.id = m.dalbum
		join `tabLens Asset` a on a.owner_user = %(user)s and a.sha256 = m.sha256
		set m.asset = a.name where m.asset is null and m.sha256 is not null and d.owner_user = %(user)s {scope}""",
		params,
	)


def asset_arrived(user: str, asset: str, source: str | None, sha256: str | None) -> None:
	"""A backed-up item now exists (new, or found as a duplicate): members waiting for it resolve."""
	keys = [k for k in (source,) if k]
	hit = 0
	if keys:
		hit += cint(
			frappe.db.sql(
				f"""update `{MEMBERS}` m join `{ALBUMS}` d on d.id = m.dalbum set m.asset = %s, d.dirty = 1
				where m.member = %s and m.asset is null and d.owner_user = %s""",
				(asset, source, user),
			)
			or 0
		)
	if sha256:
		hit += cint(
			frappe.db.sql(
				f"""update `{MEMBERS}` m join `{ALBUMS}` d on d.id = m.dalbum set m.asset = %s, d.dirty = 1
				where m.sha256 = %s and m.asset is null and d.owner_user = %s""",
				(asset, sha256, user),
			)
			or 0
		)
	if frappe.db.sql(f"select 1 from `{ALBUMS}` where owner_user = %s and dirty = 1 limit 1", user):
		schedule(user)


# --- applying memberships to Lens albums (background) ------------------------------------------------------


def schedule(user: str) -> None:
	jobs.enqueue_once(
		"cloudy_lens.devicesync.apply",
		f"cloudy-albumsync-{user}",
		queue="long",
		enqueue_after_commit=True,
		user=user,
	)


@when_enabled("lens")
def resume() -> None:
	"""Cron safety net: albums left dirty (a change that arrived as a running job finished, deduplicated
	against it, or a job lost with a worker) are applied."""
	for user in frappe.db.sql_list(f"select distinct owner_user from `{ALBUMS}` where dirty = 1 limit 500"):
		schedule(user)


def apply(user: str) -> dict:
	"""Background job: bring each changed synced album in line with its device membership, in chunks."""
	lock = f"cloudy-albumsync:{user}"[:64]
	if not cint(frappe.db.sql("select get_lock(%s, 0)", lock)[0][0]):
		return {"busy": True}
	done = {"added": 0, "removed": 0, "albums": 0}
	try:
		budget = APPLY_BUDGET
		while budget > 0:
			rows = frappe.db.sql(
				f"""select id, album from `{ALBUMS}` where owner_user = %s and dirty = 1 limit 20""",
				user,
				as_dict=True,
			)
			if not rows:
				break
			for r in rows:
				if not r["album"]:
					frappe.db.sql(f"update `{ALBUMS}` set dirty = 0 where id = %s", r["id"])
					continue
				added, removed, more = _apply_album(user, r["id"], r["album"], budget)
				budget -= added + removed + 1
				done["added"] += added
				done["removed"] += removed
				done["albums"] += 1
				if not more:
					resolved = frappe.db.sql(
						f"select count(asset) from `{MEMBERS}` where dalbum = %s", r["id"]
					)[0][0]
					frappe.db.sql(
						f"update `{ALBUMS}` set dirty = 0, resolved = %s where id = %s", (resolved, r["id"])
					)
				frappe.db.commit()
		if budget <= 0:
			schedule(user)
	finally:
		frappe.db.sql("select release_lock(%s)", lock)
	return done


def _apply_album(user: str, dalbum: str, album: str, budget: int) -> tuple[int, int, bool]:
	from cloudy_lens import lens

	added = removed = 0
	while added + removed < budget:
		# Members the album should show: resolved, live, not excluded, not yet recorded for this device album.
		new = frappe.db.sql_list(
			f"""select m.asset from `{MEMBERS}` m
			join `tabLens Asset` a on a.name = m.asset and a.owner_user = %(user)s and a.trashed = 0
			left join `{ITEM_SOURCES}` s on s.album = %(album)s and s.asset = m.asset and s.dalbum = m.dalbum
			left join `{EXCLUSIONS}` e on e.album = %(album)s and e.asset = m.asset
			where m.dalbum = %(d)s and s.asset is null and e.asset is null
			limit {APPLY_CHUNK}""",
			{"user": user, "album": album, "d": dalbum},
		)
		gone = frappe.db.sql_list(
			f"""select s.asset from `{ITEM_SOURCES}` s
			left join `{MEMBERS}` m on m.dalbum = s.dalbum and m.asset = s.asset
			where s.dalbum = %s and m.dalbum is null limit {APPLY_CHUNK}""",
			dalbum,
		)
		if not new and not gone:
			return added, removed, False
		full = False
		if new:
			present = set(
				frappe.get_all(
					"Lens Album Item", filters={"album": album, "asset": ["in", new]}, pluck="asset"
				)
			)
			room = max(0, lens.ALBUM_LIMIT - frappe.db.count("Lens Album Item", {"album": album}))
			missing = [a for a in new if a not in present]
			fresh = missing[:room]
			full = len(fresh) < len(missing)  # the rest waits until the album has room again
			now = now_datetime()
			for asset in fresh:
				frappe.get_doc(
					{
						"doctype": "Lens Album Item",
						"name": str(uuid.uuid7()),
						"album": album,
						"asset": asset,
						"added_at": now,
						"manual": 0,
					}
				).db_insert()
			recorded = [a for a in new if a in present] + fresh
			if recorded:
				frappe.db.sql(
					f"insert ignore into `{ITEM_SOURCES}` (album, asset, dalbum) values {', '.join(['(%s, %s, %s)'] * len(recorded))}",
					[v for a in recorded for v in (album, a, dalbum)],
				)
			if fresh:
				frappe.db.set_value("Lens Album", album, "updated_at", now, update_modified=False)
			added += len(fresh)
		if gone:
			frappe.db.sql(
				f"delete from `{ITEM_SOURCES}` where dalbum = %s and asset in %s", (dalbum, tuple(gone))
			)
			# Leave the album only when nothing else keeps the item there (manual, another device album).
			leaving = frappe.db.sql_list(
				f"""select i.asset from `tabLens Album Item` i
				left join `{ITEM_SOURCES}` s on s.album = i.album and s.asset = i.asset
				where i.album = %s and i.asset in %s and i.manual = 0 and s.asset is null""",
				(album, tuple(gone)),
			)
			if leaving:
				frappe.db.sql(
					"delete from `tabLens Album Item` where album = %s and asset in %s",
					(album, tuple(leaving)),
				)
				cover = frappe.db.get_value("Lens Album", album, "cover_asset")
				if cover in leaving:
					frappe.db.set_value("Lens Album", album, "cover_asset", None, update_modified=False)
			removed += len(leaving)
		if full and not gone:
			return added, removed, False
	return added, removed, True


# --- what people do in Cloudy (hooks from lens.py) ---------------------------------------------------------


def on_items_added(album: str, assets: list[str]) -> None:
	"""A person added items to an album in Cloudy: they are manual (synchronization never removes them), and
	an earlier exclusion of the same item ends."""
	if not assets:
		return
	frappe.db.sql(
		"update `tabLens Album Item` set manual = 1 where album = %s and asset in %s", (album, tuple(assets))
	)
	frappe.db.sql(f"delete from `{EXCLUSIONS}` where album = %s and asset in %s", (album, tuple(assets)))


def on_items_removed(album: str, assets: list[str]) -> None:
	"""A person removed items from a synced album in Cloudy: recorded as exclusions, so synchronization never
	adds them back; their device provenance ends."""
	if not assets or not frappe.db.sql(f"select 1 from `{ALBUMS}` where album = %s limit 1", album):
		return
	now = now_datetime()
	frappe.db.sql(
		f"insert ignore into `{EXCLUSIONS}` (album, asset, reason, created) values {', '.join(['(%s, %s, %s, %s)'] * len(assets))}",
		[v for a in assets for v in (album, a, "removed", now)],
	)
	frappe.db.sql(f"delete from `{ITEM_SOURCES}` where album = %s and asset in %s", (album, tuple(assets)))


def on_album_renamed(album: str) -> None:
	"""The person renamed a synced album in Cloudy: later device renames are offered, never applied."""
	frappe.db.sql(f"update `{ALBUMS}` set title_edited = 1 where album = %s", album)


def on_album_deleted(album: str) -> None:
	"""The person deleted a synced album in Cloudy: the device album becomes "Never sync" and is not
	recreated unless selected again."""
	dalbums = frappe.db.sql_list(f"select id from `{ALBUMS}` where album = %s", album)
	if dalbums:
		frappe.db.sql(
			f"update `{ALBUMS}` set album = null, selected = 0, never = 1, dirty = 0 where id in %s",
			(tuple(dalbums),),
		)
	frappe.db.sql(f"delete from `{ITEM_SOURCES}` where album = %s", album)
	frappe.db.sql(f"delete from `{EXCLUSIONS}` where album = %s", album)


def on_assets_purged(assets: list[str]) -> None:
	if not assets:
		return
	frappe.db.sql(f"update `{MEMBERS}` set asset = null where asset in %s", (tuple(assets),))
	frappe.db.sql(f"delete from `{ITEM_SOURCES}` where asset in %s", (tuple(assets),))
	frappe.db.sql(f"delete from `{EXCLUSIONS}` where asset in %s", (tuple(assets),))


def sync_badge(album_ids: list[str]) -> dict[str, dict]:
	"""For album lists: which albums are synced from which device (web badge "Synced from …")."""
	if not album_ids:
		return {}
	rows = frappe.db.sql(
		f"""select d.album, d.id, d.state, d.dirty, d.kind, d.local_key, l.label, l.sync_at from `{ALBUMS}` d
		join `{LIBRARIES}` l on l.id = d.library where d.album in %s""",
		(tuple(album_ids),),
		as_dict=True,
	)
	out: dict[str, dict] = {}
	smart = {_album_key(f"smart:{t}"): t for t in SMART_TITLES}
	for r in rows:
		entry = out.setdefault(r.album, {"devices": []})
		if r.kind == "smart" and r.local_key in smart:
			entry["smart"] = smart[r.local_key]  # the iOS smart collection it follows (its stable type)
		entry["devices"].append(
			{
				"device_album": r.id,
				"label": r.label,
				"state": r.state,
				"synced_at": r.sync_at,
				"applying": bool(r.dirty),
			}
		)
	return out


# --- conflicts and choices ---------------------------------------------------------------------------------


def action(user: str, library_id: str, dalbum: str, body: dict) -> dict:
	"""The person's choice for a device album: add back excluded items, use the device title, unlink (keep the
	album as a normal album), or delete the Lens album (photos stay in the library)."""
	from cloudy_lens import lens

	row = _owned_album(user, library_id, dalbum, lock=True)
	kind = body["action"]
	if kind == "add_back":
		if row["album"]:
			assets = body.get("assets")
			if assets:
				frappe.db.sql(
					f"delete from `{EXCLUSIONS}` where album = %s and asset in %s",
					(row["album"], tuple(assets)),
				)
			else:
				frappe.db.sql(f"delete from `{EXCLUSIONS}` where album = %s", row["album"])
			frappe.db.sql(f"update `{ALBUMS}` set dirty = 1 where id = %s", dalbum)
			schedule(user)
	elif kind == "use_device_title":
		if row["album"] and row["device_title"]:
			_rename_lens_album(row["album"], row["device_title"])
			frappe.db.sql(
				f"update `{ALBUMS}` set title_edited = 0, device_title = null where id = %s", dalbum
			)
	elif kind == "unlink":
		_freeze(dalbum)
		frappe.db.sql(f"update `{ALBUMS}` set selected = 0 where id = %s", dalbum)
	elif kind == "delete_album":
		if row["album"]:
			lens.delete_album(row["album"], user)  # through on_album_deleted; photos stay in the library
	elif kind == "forget_gone":
		if row["state"] != "gone":
			raise ApiError(409, "still_on_device", "The album is still on the device")
		_freeze(dalbum)
		frappe.db.sql(f"delete from `{MEMBERS}` where dalbum = %s", dalbum)
		frappe.db.sql(f"delete from `{ALBUMS}` where id = %s", dalbum)
		return {"id": dalbum, "forgotten": True}
	return album_view(_album_row(dalbum))


def link_existing(user: str, library_id: str, dalbum: str, album: str) -> dict:
	"""Explicitly link a device album to an album the person owns (never chosen by name). Albums the person
	shares with others need the client to have shown who will see the added items (`confirmed`)."""
	from cloudy_lens import lens

	lens.album_of(album, user)  # owner only
	row = _owned_album(user, library_id, dalbum, lock=True)
	if row["album"] and row["album"] != album:
		_freeze(dalbum)
	frappe.db.sql(
		f"update `{ALBUMS}` set album = %s, selected = 1, never = 0, dirty = 1 where id = %s", (album, dalbum)
	)
	schedule(user)
	return album_view(_album_row(dalbum))


# --- account ---------------------------------------------------------------------------------------------


def forget_user(user: str) -> None:
	for library in frappe.db.sql_list(f"select id from `{LIBRARIES}` where owner_user = %s", user):
		dalbums = frappe.db.sql_list(f"select id from `{ALBUMS}` where library = %s", library)
		for chunk in _chunks(dalbums, 200):
			frappe.db.sql(f"delete from `{MEMBERS}` where dalbum in %s", (tuple(chunk),))
			frappe.db.sql(f"delete from `{ITEM_SOURCES}` where dalbum in %s", (tuple(chunk),))
		frappe.db.sql(f"delete from `{ALBUMS}` where library = %s", library)
	frappe.db.sql(f"delete from `{LIBRARIES}` where owner_user = %s", user)


def _chunks(items: list, size: int):
	for i in range(0, len(items), size):
		yield items[i : i + size]
