"""Collaboration shared by Basket, Agenda and Tempo (D-190): people, shares and ordered change numbers.

- People are the accounts of this installation that can use the app (its role, the app on, the account
  active). Sharing never reaches anyone else: no e-mail invitations, no contacts, no outside accounts.
- A share gives one account a role on one item of an app: `viewer` reads, `editor` changes. The owner is
  implicit and is never stored as a share. Removing a share takes effect at the next request.
- `next_seq(app)` hands out increasing numbers that follow commit order: the counter row stays locked until
  the writer commits, so a reader that saw number n has seen every change numbered below n. Clients sync with
  `since=<n>` and receive changes and tombstones after it.

Clients identify people by their account id (the Cloudy Account name), never by e-mail.
"""

from __future__ import annotations

import datetime as dt

import frappe

from cloudy_core.api.router import ApiError

SHARE = "cloudy_share"
SEQ = "cloudy_seq"
ROLES = ("viewer", "editor")


def ensure_tables() -> None:
	frappe.db.sql_ddl(
		f"""create table if not exists `{SHARE}` (
			app varchar(16) character set ascii not null,
			item varchar(64) character set ascii not null,
			user varchar(140) not null,
			role varchar(8) character set ascii not null,
			added_by varchar(140) null,
			created datetime(6) not null,
			primary key (app, item, user),
			key user_app (user, app)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	frappe.db.sql_ddl(
		f"""create table if not exists `{SEQ}` (
			app varchar(16) character set ascii not null primary key,
			n bigint unsigned not null
		) engine=InnoDB"""
	)


def utcnow() -> dt.datetime:
	"""Naive UTC, the form the new apps store (their columns are UTC, not the site's system time)."""
	return dt.datetime.now(dt.UTC).replace(tzinfo=None)


def utc_iso(value: dt.datetime | None) -> str | None:
	if value is None:
		return None
	return value.replace(tzinfo=dt.UTC).isoformat().replace("+00:00", "Z")


def next_seq(app: str) -> int:
	frappe.db.sql(f"insert ignore into `{SEQ}` (app, n) values (%s, 0)", app)
	frappe.db.sql(f"update `{SEQ}` set n = last_insert_id(n + 1) where app = %s", app)
	return int(frappe.db.sql("select last_insert_id()")[0][0])


def current_seq(app: str) -> int:
	row = frappe.db.sql(f"select n from `{SEQ}` where app = %s", app)
	return int(row[0][0]) if row else 0


# --- people ---------------------------------------------------------------------------------------------


def _initials(name: str, email: str) -> str:
	parts = [p for p in (name or "").split() if p[:1].isalpha()]
	if len(parts) >= 2:
		return (parts[0][0] + parts[-1][0]).upper()
	if parts:
		return parts[0][:2].upper()
	return (email or "?")[:2].upper()


def _people_rows(users: list[str] | None = None, role: str | None = None) -> list[dict]:
	conditions = ["u.enabled = 1", "u.name not in ('Administrator', 'Guest')"]
	values: list = []
	if users is not None:
		if not users:
			return []
		conditions.append("u.name in %s")
		values.append(tuple(users))
	if role:
		conditions.append("exists(select 1 from `tabHas Role` r where r.parent = u.name and r.role = %s)")
		values.append(role)
	return frappe.db.sql(
		f"""select a.name as id, u.name as user, u.full_name as name
		from `tabUser` u join `tabCloudy Account` a on a.user = u.name
		where {" and ".join(conditions)} order by u.full_name limit 500""",
		values,
		as_dict=True,
	)


def person_view(row: dict) -> dict:
	return {"id": row["id"], "name": row["name"] or "", "initials": _initials(row["name"], row["user"])}


def persons(users: list[str]) -> dict[str, dict]:
	"""user -> {id, name, initials} for the active accounts among `users` (deleted ones are left out)."""
	return {r["user"]: person_view(r) for r in _people_rows(list(dict.fromkeys(u for u in users if u)))}


def people(app: str, me: str) -> list[dict]:
	"""The accounts that can use `app`, for share pickers ("me" first)."""
	from cloudy_core.apps import app_role

	rows = _people_rows(role=app_role(app))
	out = [{**person_view(r), "me": r["user"] == me} for r in rows]
	return sorted(out, key=lambda p: not p["me"])


RECIPIENT_LIMIT = 50


def recipients(app: str, me: str, q: str = "") -> dict:
	"""Accounts that can receive a share of `app`'s items, for the shared recipient picker (Drive, Lens
	albums, Lens partners): active, holding the app's role while the app is on, never the caller. The
	address is given because those share endpoints take it; nobody outside the app is ever listed, and a
	search matches the name or the address. At most RECIPIENT_LIMIT rows; `more` says the search should
	be narrowed."""
	from cloudy_core.apps import app_role, enabled

	if not enabled(app):
		return {"recipients": [], "more": False}
	needle = " ".join((q or "").lower().split())
	rows = [r for r in _people_rows(role=app_role(app)) if r["user"] != me]
	if needle:
		rows = [r for r in rows if needle in (r["name"] or "").lower() or needle in r["user"].lower()]
	return {
		"recipients": [{**person_view(r), "email": r["user"]} for r in rows[:RECIPIENT_LIMIT]],
		"more": len(rows) > RECIPIENT_LIMIT,
	}


def eligible_user(app: str, account_id: str) -> str:
	"""The user behind `account_id` if they can use `app` now; refused otherwise, saying only that."""
	from cloudy_core.apps import access_for
	from cloudy_core.identity import accounts

	try:
		user = accounts.user_of_account(account_id)
	except ApiError:
		raise ApiError(404, "not_found", "No such person on this server") from None
	if not frappe.db.get_value("User", user, "enabled") or not access_for(user).get(app):
		raise ApiError(409, "not_eligible", "This person cannot use this app on this server")
	return user


# --- shares ---------------------------------------------------------------------------------------------


def shares(app: str, items: list[str]) -> dict[str, list[dict]]:
	"""item -> [{user, role}] for the items given."""
	out: dict[str, list[dict]] = {i: [] for i in items}
	if not items:
		return out
	for r in frappe.db.sql(
		f"select item, user, role from `{SHARE}` where app = %s and item in %s order by created",
		(app, tuple(items)),
		as_dict=True,
	):
		out[r["item"]].append({"user": r["user"], "role": r["role"]})
	return out


def shared_with(app: str, user: str) -> dict[str, str]:
	"""item -> role for every item of `app` shared with `user`."""
	return {
		r[0]: r[1]
		for r in frappe.db.sql(f"select item, role from `{SHARE}` where app = %s and user = %s", (app, user))
	}


def role_of(app: str, item: str, owner: str, user: str) -> str | None:
	if user == owner:
		return "owner"
	row = frappe.db.sql(
		f"select role from `{SHARE}` where app = %s and item = %s and user = %s", (app, item, user)
	)
	return row[0][0] if row else None


def set_share(app: str, item: str, owner: str, user: str, role: str, actor: str) -> bool:
	"""Adds or changes a share; True when something changed."""
	if role not in ROLES:
		raise ApiError(400, "validation_error", "Unknown role", field="role")
	if user == owner:
		raise ApiError(409, "already_owner", "The owner already has full access")
	before = role_of(app, item, owner, user)
	if before == role:
		return False
	frappe.db.sql(
		f"""insert into `{SHARE}` (app, item, user, role, added_by, created) values (%s, %s, %s, %s, %s, %s)
		on duplicate key update role = values(role)""",
		(app, item, user, role, actor, utcnow()),
	)
	return True


def remove_share(app: str, item: str, user: str) -> bool:
	frappe.db.sql(f"delete from `{SHARE}` where app = %s and item = %s and user = %s", (app, item, user))
	return bool(frappe.db.sql("select row_count()")[0][0])


def remove_item(app: str, item: str) -> None:
	frappe.db.sql(f"delete from `{SHARE}` where app = %s and item = %s", (app, item))


def purge_user(user: str) -> None:
	"""Account deletion: the shares the account received (its own items are removed by each app)."""
	ensure_tables()
	frappe.db.sql(f"delete from `{SHARE}` where user = %s", user)
