"""Basket: shared shopping lists (D-190).

A list belongs to its owner and can be shared with other accounts of the server (Core `collab`: viewer or
editor). Items are written by clients that may be offline: the client chooses each item's id (a UUID), so a
retried creation finds the item it already made instead of adding a second one, an item deleted and created
again with the same id comes back (Undo), and "purchased" is set to a value, never toggled. Concurrent edits
of different fields both survive; the same field keeps the last write.

Every change takes a number from `collab.next_seq("basket")`; `changes(list, since)` returns items changed
after a number, deleted ones as tombstones (kept 30 days; older cursors get the full list again).
Additions to a shared list are announced once per person and burst (`flush_notices`, every minute), not per
item; "doing the shopping" is announced at once.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
import uuid
from decimal import Decimal

import frappe
from cloudy_core import collab, translation
from cloudy_core.api.router import ApiError
from cloudy_core.apps import when_enabled
from cloudy_core.collab import utc_iso, utcnow

APP = "basket"
LISTS = "basket_list"
ITEMS = "basket_item"
FREQUENT = "basket_frequent"
NOTICES = "basket_notice"
UNITS = ("g", "kg", "l", "cl", "ml", "pc")
MAX_LISTS = 200
MAX_ITEMS = 2000
TOMBSTONE_DAYS = 30
NOTICE_QUIET_SECONDS = 60
FLOOR_KEY = "cloudy_basket_tombstone_floor"
EVENT = "basket_changed"


def ensure_tables() -> None:
	frappe.db.sql_ddl(
		f"""create table if not exists `{LISTS}` (
			id char(36) character set ascii not null primary key,
			owner_user varchar(140) not null,
			name varchar(140) not null,
			shopping_user varchar(140) null,
			shopping_since datetime(6) null,
			created datetime(6) not null,
			updated datetime(6) not null,
			seq bigint unsigned not null,
			deleted tinyint not null default 0,
			key owner (owner_user, deleted)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	frappe.db.sql_ddl(
		f"""create table if not exists `{ITEMS}` (
			id char(36) character set ascii not null primary key,
			list char(36) character set ascii not null,
			name varchar(140) not null,
			name_key varchar(140) not null,
			quantity decimal(12,3) null,
			unit varchar(4) character set ascii null,
			note varchar(500) null,
			purchased tinyint not null default 0,
			purchased_by varchar(140) null,
			purchased_at datetime(6) null,
			added_by varchar(140) null,
			updated_by varchar(140) null,
			created datetime(6) not null,
			updated datetime(6) not null,
			seq bigint unsigned not null,
			deleted tinyint not null default 0,
			key list_seq (list, seq),
			key list_live (list, deleted, purchased),
			key list_name (list, name_key)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	frappe.db.sql_ddl(
		f"""create table if not exists `{FREQUENT}` (
			list char(36) character set ascii not null,
			name_key varchar(140) not null,
			name varchar(140) not null,
			uses int unsigned not null default 1,
			last_used datetime(6) not null,
			primary key (list, name_key)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	frappe.db.sql_ddl(
		f"""create table if not exists `{NOTICES}` (
			list char(36) character set ascii not null,
			adder varchar(140) not null,
			count int unsigned not null,
			last_at datetime(6) not null,
			primary key (list, adder)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)


# --- helpers ---------------------------------------------------------------------------------------------


def name_key(name: str) -> str:
	"""Case, accents and spacing do not make a different item ("Café" = "cafe ")."""
	decomposed = unicodedata.normalize("NFKD", name)
	plain = "".join(c for c in decomposed if not unicodedata.combining(c))
	return re.sub(r"\s+", " ", plain).strip().casefold()[:140]


def clean_name(name: str) -> str:
	name = re.sub(r"\s+", " ", name or "").strip()
	if not name:
		raise ApiError(400, "validation_error", "A name is required", field="name")
	return name[:140]


def _quantity(value) -> Decimal | None:
	if value is None:
		return None
	q = Decimal(str(value)).quantize(Decimal("0.001"))
	if q <= 0 or q > 99999:
		raise ApiError(400, "validation_error", "Quantity must be between 0 and 99999", field="quantity")
	return q


def _unit(value) -> str | None:
	if value is None:
		return None
	unit = str(value).lower()
	if unit not in UNITS:
		raise ApiError(400, "validation_error", "Unknown unit", field="unit")
	return unit


def _get_list(list_id: str, for_update: bool = False) -> dict:
	rows = frappe.db.sql(
		f"select * from `{LISTS}` where id = %s and deleted = 0 {'for update' if for_update else ''}",
		list_id,
		as_dict=True,
	)
	if not rows:
		raise ApiError(404, "not_found", "No such list")
	return rows[0]


def access(list_id: str, user: str, need: str = "viewer", for_update: bool = False) -> tuple[dict, str]:
	"""The list and the user's role on it; 404 when they cannot see it, 403 when they cannot change it."""
	row = _get_list(list_id, for_update)
	role = collab.role_of(APP, list_id, row["owner_user"], user)
	if not role:
		raise ApiError(404, "not_found", "No such list")
	if need == "editor" and role == "viewer":
		raise ApiError(403, "read_only", "You can view this list but not change it")
	if need == "owner" and role != "owner":
		raise ApiError(403, "owner_only", "Only the owner of the list can do this")
	return row, role


def members_of(row: dict) -> list[str]:
	"""Everyone who sees the list: the owner and its shares."""
	shared = collab.shares(APP, [row["id"]])[row["id"]]
	return [row["owner_user"], *(s["user"] for s in shared)]


def _announce(row: dict, seq: int, extra: list[str] | None = None) -> None:
	for user in dict.fromkeys([*members_of(row), *(extra or [])]):
		frappe.publish_realtime(EVENT, {"list": row["id"], "seq": seq}, user=user, after_commit=True)


def _touch_list(list_id: str) -> int:
	seq = collab.next_seq(APP)
	frappe.db.sql(f"update `{LISTS}` set seq = %s, updated = %s where id = %s", (seq, utcnow(), list_id))
	return seq


# --- views -----------------------------------------------------------------------------------------------


def _number(q):
	if q is None:
		return None
	q = Decimal(q).normalize()
	return int(q) if q == q.to_integral_value() else float(q)


def item_view(r: dict, people: dict[str, dict]) -> dict:
	if r["deleted"]:
		return {"id": r["id"], "deleted": True, "seq": int(r["seq"])}
	return {
		"id": r["id"],
		"name": r["name"],
		"quantity": _number(r["quantity"]),
		"unit": r["unit"],
		"note": r["note"],
		"purchased": bool(r["purchased"]),
		"purchased_by": people.get(r["purchased_by"]),
		"purchased_at": utc_iso(r["purchased_at"]),
		"added_by": people.get(r["added_by"]),
		"created_at": utc_iso(r["created"]),
		"updated_at": utc_iso(r["updated"]),
		"seq": int(r["seq"]),
		"deleted": False,
	}


def list_view(row: dict, role: str, people: dict[str, dict], shared: list[dict], counts: dict) -> dict:
	return {
		"id": row["id"],
		"name": row["name"],
		"role": role,
		"owner": people.get(row["owner_user"]),
		"members": [{**people[s["user"]], "role": s["role"]} for s in shared if s["user"] in people],
		"remaining": counts.get("remaining", 0),
		"purchased": counts.get("purchased", 0),
		"shopping": (
			{"person": people.get(row["shopping_user"]), "since": utc_iso(row["shopping_since"])}
			if row["shopping_user"] and row["shopping_user"] in people
			else None
		),
		"updated_at": utc_iso(row["updated"]),
		"seq": int(row["seq"]),
	}


def _counts(list_ids: list[str]) -> dict[str, dict]:
	out: dict[str, dict] = {i: {} for i in list_ids}
	if not list_ids:
		return out
	for r in frappe.db.sql(
		f"""select list, sum(purchased = 0) as remaining, sum(purchased = 1) as purchased from `{ITEMS}`
		where list in %s and deleted = 0 group by list""",
		(tuple(list_ids),),
		as_dict=True,
	):
		out[r["list"]] = {"remaining": int(r["remaining"] or 0), "purchased": int(r["purchased"] or 0)}
	return out


def lists_for(user: str) -> dict:
	shared = collab.shared_with(APP, user)
	rows = frappe.db.sql(
		f"""select * from `{LISTS}` where deleted = 0 and (owner_user = %s {"or id in %s" if shared else ""})
		order by created""",
		(user, tuple(shared)) if shared else (user,),
		as_dict=True,
	)
	ids = [r["id"] for r in rows]
	share_map = collab.shares(APP, ids)
	everyone = [u for r in rows for u in (r["owner_user"], r["shopping_user"])] + [
		s["user"] for v in share_map.values() for s in v
	]
	people = collab.persons(everyone)
	counts = _counts(ids)
	views = [
		list_view(
			r,
			"owner" if r["owner_user"] == user else shared[r["id"]],
			people,
			share_map[r["id"]],
			counts[r["id"]],
		)
		for r in rows
	]
	return {
		"lists": translation.attach(APP, "list", views),
		"seq": collab.current_seq(APP),
	}


def list_detail(list_id: str, user: str, since: int | None = None) -> dict:
	row, role = access(list_id, user)
	floor = int(frappe.db.get_default(FLOOR_KEY) or 0)
	full = since is None or since < floor
	if full:
		items = frappe.db.sql(
			f"select * from `{ITEMS}` where list = %s and deleted = 0 order by purchased, created desc",
			list_id,
			as_dict=True,
		)
	else:
		items = frappe.db.sql(
			f"select * from `{ITEMS}` where list = %s and seq > %s order by seq",
			(list_id, since),
			as_dict=True,
		)
	share_list = collab.shares(APP, [list_id])[list_id]
	people = collab.persons(
		[row["owner_user"], row["shopping_user"], *(s["user"] for s in share_list)]
		+ [u for i in items for u in (i["added_by"], i["purchased_by"])]
	)
	head = list_view(row, role, people, share_list, _counts([list_id])[list_id])
	return {
		"list": translation.attach(APP, "list", [head])[0],
		"items": translation.attach(APP, "item", [item_view(i, people) for i in items]),
		"full": full,
		"seq": collab.current_seq(APP),
	}


# --- lists -----------------------------------------------------------------------------------------------


def create_list(user: str, name: str, list_id: str | None = None) -> dict:
	name = clean_name(name)
	if list_id:
		existing = frappe.db.sql(
			f"select owner_user, deleted from `{LISTS}` where id = %s", list_id, as_dict=True
		)
		if existing:
			if existing[0]["owner_user"] != user:
				raise ApiError(409, "id_taken", "This id is already used")
			if not existing[0]["deleted"]:
				return list_detail(list_id, user)["list"]  # a retried creation
	owned = frappe.db.sql(f"select count(*) from `{LISTS}` where owner_user = %s and deleted = 0", user)[0][0]
	if owned >= MAX_LISTS:
		raise ApiError(409, "too_many_lists", f"At most {MAX_LISTS} lists")
	list_id = list_id or str(uuid.uuid4())
	now, seq = utcnow(), collab.next_seq(APP)
	frappe.db.sql(
		f"""insert into `{LISTS}` (id, owner_user, name, created, updated, seq, deleted)
		values (%s, %s, %s, %s, %s, %s, 0) on duplicate key update name = values(name), deleted = 0,
		updated = values(updated), seq = values(seq)""",
		(list_id, user, name, now, now, seq),
	)
	translation.refresh(APP, "list", [list_id])
	return list_detail(list_id, user)["list"]


def rename_list(user: str, list_id: str, name: str) -> dict:
	row, _role = access(list_id, user, "editor", for_update=True)
	name = clean_name(name)
	if name != row["name"]:
		frappe.db.sql(f"update `{LISTS}` set name = %s where id = %s", (name, list_id))
		translation.refresh(APP, "list", [list_id])
		_announce(row, _touch_list(list_id))
	return list_detail(list_id, user)["list"]


def delete_list(user: str, list_id: str) -> None:
	"""The owner deletes a list for everyone (the apps ask first); its items go with it."""
	row, _role = access(list_id, user, "owner", for_update=True)
	members = members_of(row)
	seq = collab.next_seq(APP)
	frappe.db.sql(
		f"update `{LISTS}` set deleted = 1, seq = %s, updated = %s where id = %s", (seq, utcnow(), list_id)
	)
	frappe.db.sql(f"delete from `{ITEMS}` where list = %s", list_id)
	for table in (FREQUENT, NOTICES):
		frappe.db.sql(f"delete from `{table}` where list = %s", list_id)
	collab.remove_item(APP, list_id)
	for u in members:
		frappe.publish_realtime(
			EVENT, {"list": list_id, "seq": seq, "deleted": True}, user=u, after_commit=True
		)


def set_shopping(user: str, list_id: str, active: bool) -> dict:
	"""'I'm doing the shopping': the other members hear about it once."""
	row, _role = access(list_id, user, "viewer", for_update=True)
	if active:
		frappe.db.sql(
			f"update `{LISTS}` set shopping_user = %s, shopping_since = %s where id = %s",
			(user, utcnow(), list_id),
		)
	elif row["shopping_user"] == user:
		frappe.db.sql(
			f"update `{LISTS}` set shopping_user = null, shopping_since = null where id = %s", list_id
		)
	else:
		return list_detail(list_id, user)["list"]
	_announce(row, _touch_list(list_id))
	if active and row["shopping_user"] != user:
		from cloudy_core.notifications import notify

		who = collab.persons([user]).get(user, {}).get("name", "")
		remaining = _counts([list_id])[list_id].get("remaining", 0)
		for member in members_of(row):
			if member != user:
				notify(
					member,
					"basket.shopping.started",
					{
						"who": who,
						"list": translation.said(member, APP, "list", list_id, "name", row["name"]),
						"count": remaining,
					},
					link=f"/basket?list={list_id}",
					group_key=f"basket:shop:{list_id}",
				)
	return list_detail(list_id, user)["list"]


# --- sharing ---------------------------------------------------------------------------------------------


def share(user: str, list_id: str, account_id: str, role: str) -> dict:
	row, _role = access(list_id, user, "owner", for_update=True)
	target = collab.eligible_user(APP, account_id)
	if collab.set_share(APP, list_id, row["owner_user"], target, role, user):
		_announce(row, _touch_list(list_id), [target])
		from cloudy_core.notifications import notify

		notify(
			target,
			"basket.list.shared",
			{
				"owner": collab.persons([user]).get(user, {}).get("name", ""),
				"list": translation.said(target, APP, "list", list_id, "name", row["name"]),
			},
			link=f"/basket?list={list_id}",
		)
	return list_detail(list_id, user)["list"]


def unshare(user: str, list_id: str, account_id: str) -> None:
	"""The owner removes someone, or a member leaves (their own account id)."""
	from cloudy_core.identity import accounts

	row = _get_list(list_id, for_update=True)
	target = accounts.user_of_account(account_id)
	if user != row["owner_user"] and user != target:
		raise ApiError(403, "owner_only", "Only the owner of the list can remove someone else")
	if not collab.role_of(APP, list_id, row["owner_user"], user):
		raise ApiError(404, "not_found", "No such list")
	if collab.remove_share(APP, list_id, target):
		seq = _touch_list(list_id)
		_announce(row, seq)
		frappe.publish_realtime(
			EVENT, {"list": list_id, "seq": seq, "revoked": True}, user=target, after_commit=True
		)


# --- items -----------------------------------------------------------------------------------------------


def add_items(user: str, list_id: str, items: list[dict], allow_duplicates: bool = False) -> dict:
	"""Adds items (each with the client's id). An unpurchased item with the same name is reported in
	`duplicates` instead of being added again, unless `allow_duplicates`."""
	row, _role = access(list_id, user, "editor", for_update=True)
	live = {
		r["name_key"]: r["id"]
		for r in frappe.db.sql(
			f"select id, name_key from `{ITEMS}` where list = %s and deleted = 0 and purchased = 0",
			list_id,
			as_dict=True,
		)
	}
	total = frappe.db.sql(f"select count(*) from `{ITEMS}` where list = %s and deleted = 0", list_id)[0][0]
	added, duplicates, now = [], [], utcnow()
	for entry in items:
		item_id = entry["id"]
		existing = frappe.db.sql(f"select list, deleted from `{ITEMS}` where id = %s", item_id, as_dict=True)
		if existing and existing[0]["list"] != list_id:
			raise ApiError(409, "id_taken", "This id is already used", field="id")
		if existing and not existing[0]["deleted"]:
			added.append(item_id)  # retried: already there
			continue
		name = clean_name(entry["name"])
		key = name_key(name)
		if key in live and not allow_duplicates and not existing:
			duplicates.append({"id": item_id, "existing": live[key], "name": name})
			continue
		if total >= MAX_ITEMS:
			raise ApiError(409, "too_many_items", f"At most {MAX_ITEMS} items in a list")
		seq = collab.next_seq(APP)
		values = (
			item_id,
			list_id,
			name,
			key,
			_quantity(entry.get("quantity")),
			_unit(entry.get("unit")),
			(entry.get("note") or None),
			user,
			user,
			now,
			now,
			seq,
		)
		frappe.db.sql(
			f"""insert into `{ITEMS}` (id, list, name, name_key, quantity, unit, note, purchased, purchased_by,
			purchased_at, added_by, updated_by, created, updated, seq, deleted)
			values (%s, %s, %s, %s, %s, %s, %s, 0, null, null, %s, %s, %s, %s, %s, 0)
			on duplicate key update name = values(name), name_key = values(name_key), quantity = values(quantity),
			unit = values(unit), note = values(note), purchased = 0, purchased_by = null, purchased_at = null,
			updated_by = values(updated_by), updated = values(updated), seq = values(seq), deleted = 0""",
			values,
		)
		frappe.db.sql(
			f"""insert into `{FREQUENT}` (list, name_key, name, uses, last_used) values (%s, %s, %s, 1, %s)
			on duplicate key update uses = uses + 1, name = values(name), last_used = values(last_used)""",
			(list_id, key, name, now),
		)
		live[key] = item_id
		total += 1
		added.append(item_id)
	if len(added) > 0:
		translation.refresh(APP, "item", added)
		seq = _touch_list(list_id)
		_announce(row, seq)
		if len(members_of(row)) > 1:
			frappe.db.sql(
				f"""insert into `{NOTICES}` (list, adder, count, last_at) values (%s, %s, %s, %s)
				on duplicate key update count = count + values(count), last_at = values(last_at)""",
				(list_id, user, len(added), now),
			)
	detail = list_detail(list_id, user)
	by_id = {i["id"]: i for i in detail["items"]}
	return {
		"items": [by_id[i] for i in added if i in by_id],
		"duplicates": duplicates,
		"list": detail["list"],
		"seq": detail["seq"],
	}


def _item(item_id: str, user: str, need: str, for_update: bool = True) -> tuple[dict, dict]:
	rows = frappe.db.sql(
		f"select * from `{ITEMS}` where id = %s and deleted = 0 {'for update' if for_update else ''}",
		item_id,
		as_dict=True,
	)
	if not rows:
		raise ApiError(404, "not_found", "No such item")
	row, _role = access(rows[0]["list"], user, need)
	return rows[0], row


def update_item(user: str, item_id: str, changes: dict) -> dict:
	"""Only the fields sent change; `purchased` is a value, so the same request twice changes nothing."""
	item, lst = _item(item_id, user, "editor")
	sets, values = [], []
	if "name" in changes:
		name = clean_name(changes["name"])
		sets += ["name = %s", "name_key = %s"]
		values += [name, name_key(name)]
	if "quantity" in changes:
		sets.append("quantity = %s")
		values.append(_quantity(changes["quantity"]))
	if "unit" in changes:
		sets.append("unit = %s")
		values.append(_unit(changes["unit"]))
	if "note" in changes:
		sets.append("note = %s")
		values.append((changes["note"] or "").strip()[:500] or None)
	if "purchased" in changes and bool(changes["purchased"]) != bool(item["purchased"]):
		on = bool(changes["purchased"])
		sets += ["purchased = %s", "purchased_by = %s", "purchased_at = %s"]
		values += [int(on), user if on else None, utcnow() if on else None]
	if sets:
		seq = collab.next_seq(APP)
		sets += ["updated_by = %s", "updated = %s", "seq = %s"]
		values += [user, utcnow(), seq, item_id]
		frappe.db.sql(f"update `{ITEMS}` set {', '.join(sets)} where id = %s", values)
		translation.refresh(APP, "item", [item_id])
		_announce(lst, _touch_list(lst["id"]))
	row = frappe.db.sql(f"select * from `{ITEMS}` where id = %s", item_id, as_dict=True)[0]
	view = item_view(row, collab.persons([row["added_by"], row["purchased_by"]]))
	return translation.attach(APP, "item", [view])[0]


def delete_item(user: str, item_id: str) -> None:
	"""A tombstone: other devices learn about it; creating the same id again restores it (Undo)."""
	rows = frappe.db.sql(
		f"select list, deleted from `{ITEMS}` where id = %s for update", item_id, as_dict=True
	)
	if not rows or rows[0]["deleted"]:
		return  # already gone: deleting is idempotent
	lst, _role = access(rows[0]["list"], user, "editor")
	seq = collab.next_seq(APP)
	frappe.db.sql(
		f"update `{ITEMS}` set deleted = 1, seq = %s, updated = %s, updated_by = %s where id = %s",
		(seq, utcnow(), user, item_id),
	)
	_announce(lst, _touch_list(lst["id"]))


def clear_purchased(user: str, list_id: str) -> int:
	"""'Remove' in the basket section: purchased items become tombstones."""
	row, _role = access(list_id, user, "editor", for_update=True)
	ids = frappe.db.sql(
		f"select id from `{ITEMS}` where list = %s and deleted = 0 and purchased = 1", list_id, pluck=True
	)
	now = utcnow()
	for item_id in ids:
		frappe.db.sql(
			f"update `{ITEMS}` set deleted = 1, seq = %s, updated = %s, updated_by = %s where id = %s",
			(collab.next_seq(APP), now, user, item_id),
		)
	if ids:
		_announce(row, _touch_list(list_id))
	return len(ids)


def suggestions(user: str, list_id: str, limit: int = 8) -> list[str]:
	"""'Often': names used most on this list that are not on it now."""
	access(list_id, user)
	return frappe.db.sql(
		f"""select f.name from `{FREQUENT}` f where f.list = %s and f.uses >= 2 and not exists (
			select 1 from `{ITEMS}` i where i.list = f.list and i.name_key = f.name_key and i.deleted = 0
			and i.purchased = 0) order by f.uses desc, f.last_used desc limit %s""",
		(list_id, limit),
		pluck=True,
	)


# --- scheduled -------------------------------------------------------------------------------------------


@when_enabled("basket")
def flush_notices(now: dt.datetime | None = None) -> int:
	"""One notification per person and burst of additions, once they have been quiet for a minute."""
	from cloudy_core.notifications import notify

	ensure_tables()
	now = now or utcnow()
	rows = frappe.db.sql(
		f"""select n.list, n.adder, n.count, l.name, l.owner_user from `{NOTICES}` n
		join `{LISTS}` l on l.id = n.list and l.deleted = 0
		where n.last_at <= %s for update skip locked""",
		now - dt.timedelta(seconds=NOTICE_QUIET_SECONDS),
		as_dict=True,
	)
	for r in rows:
		who = collab.persons([r["adder"]]).get(r["adder"], {}).get("name", "")
		for member in members_of({"id": r["list"], "owner_user": r["owner_user"]}):
			if member != r["adder"]:
				notify(
					member,
					"basket.items.added",
					{
						"who": who,
						"list": translation.said(member, APP, "list", r["list"], "name", r["name"]),
						"count": int(r["count"]),
					},
					link=f"/basket?list={r['list']}",
					group_key=f"basket:add:{r['list']}:{r['adder']}",
					add=int(r["count"]),
				)
		frappe.db.sql(f"delete from `{NOTICES}` where list = %s and adder = %s", (r["list"], r["adder"]))
	# Orphans of deleted lists.
	frappe.db.sql(
		f"delete n from `{NOTICES}` n left join `{LISTS}` l on l.id = n.list where l.id is null or l.deleted = 1"
	)
	return len(rows)


@when_enabled("basket")
def daily() -> None:
	"""Tombstones older than 30 days go; cursors older than that receive the whole list again."""
	ensure_tables()
	cutoff = utcnow() - dt.timedelta(days=TOMBSTONE_DAYS)
	top = frappe.db.sql(f"select max(seq) from `{ITEMS}` where deleted = 1 and updated < %s", cutoff)[0][0]
	if top:
		frappe.db.sql(f"delete from `{ITEMS}` where deleted = 1 and updated < %s", cutoff)
		frappe.db.set_default(FLOOR_KEY, str(max(int(top), int(frappe.db.get_default(FLOOR_KEY) or 0))))
	frappe.db.sql(f"delete from `{LISTS}` where deleted = 1 and updated < %s", cutoff)


# --- platform hooks --------------------------------------------------------------------------------------


def footprint() -> dict[str, int]:
	ensure_tables()
	return {APP: int(frappe.db.sql(f"select count(*) from `{ITEMS}` where deleted = 0")[0][0])}


def purge_account(user: str) -> None:
	"""Account deletion: the person's lists with their items; their name leaves other people's lists."""
	ensure_tables()
	for list_id in frappe.db.sql(f"select id from `{LISTS}` where owner_user = %s", user, pluck=True):
		frappe.db.sql(f"delete from `{ITEMS}` where list = %s", list_id)
		for table in (FREQUENT, NOTICES):
			frappe.db.sql(f"delete from `{table}` where list = %s", list_id)
		collab.remove_item(APP, list_id)
	frappe.db.sql(f"delete from `{LISTS}` where owner_user = %s", user)
	frappe.db.sql(f"delete from `{NOTICES}` where adder = %s", user)
	for field in ("added_by", "updated_by", "purchased_by"):
		frappe.db.sql(f"update `{ITEMS}` set {field} = null where {field} = %s", user)
	frappe.db.sql(
		f"update `{LISTS}` set shopping_user = null, shopping_since = null where shopping_user = %s", user
	)
	translation.prune(APP)
