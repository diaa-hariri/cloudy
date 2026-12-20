"""Pinned albums (D-196): a Cloudy preference of the account, the same on the web and the iPhone. Any album the
person can open may be pinned (their own, a synced or smart one, one shared with them); the order is theirs.
Independent of Apple Photos' pinned collections, which no public API exposes."""

import frappe
from cloudy_core.api.router import ApiError
from frappe.utils import cint

TABLE = "cloudy_lens_album_pin"
MAX_PINS = 50


def ensure_tables() -> None:
	frappe.db.sql_ddl(
		f"""create table if not exists `{TABLE}` (
			user varchar(140) not null,
			album char(36) character set ascii collate ascii_general_ci not null,
			position int not null,
			primary key (user, album),
			key album (album)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)


def positions(user: str) -> dict[str, int]:
	"""Album id → its place among the pinned ones (0 first). Albums no longer visible are left out by the caller."""
	return {
		a: cint(p) for a, p in frappe.db.sql(f"select album, position from `{TABLE}` where user = %s", user)
	}


def _visible(user: str, ids: list[str]) -> set[str]:
	if not ids:
		return set()
	return set(
		frappe.db.sql_list(
			"""select name from `tabLens Album` where name in %(ids)s and (owner_user = %(user)s
			or name in (select album from `tabLens Album Share` where user = %(user)s))""",
			{"ids": tuple(ids), "user": user},
		)
	)


def set_pins(user: str, albums: list[str]) -> list[str]:
	"""The pinned albums in their order, replacing the previous list (pin, unpin and reorder are one call)."""
	ids = list(dict.fromkeys(albums))
	if len(ids) > MAX_PINS:
		raise ApiError(
			400,
			"validation_error",
			"Invalid request",
			errors=[{"field": "albums", "message": f"at most {MAX_PINS}"}],
		)
	visible = _visible(user, ids)
	if len(visible) != len(ids):
		raise ApiError(404, "not_found", "Not found")
	frappe.db.sql(f"delete from `{TABLE}` where user = %s", user)
	if ids:
		frappe.db.sql(
			f"insert into `{TABLE}` (user, album, position) values {', '.join(['(%s, %s, %s)'] * len(ids))}",
			[v for i, a in enumerate(ids) for v in (user, a, i)],
		)
	return ids


def forget_album(album: str) -> None:
	frappe.db.sql(f"delete from `{TABLE}` where album = %s", album)


def forget_user(user: str) -> None:
	frappe.db.sql(f"delete from `{TABLE}` where user = %s", user)
