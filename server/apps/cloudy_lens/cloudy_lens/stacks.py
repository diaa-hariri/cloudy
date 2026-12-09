"""Stacks: photos and videos grouped under one cover (a burst, edits of one picture), as in Immich.

A stack changes nothing about its members' files, albums or metadata: each member keeps its own row and
only carries the stack's id (`Lens Asset.stack`). The timeline and the archive show the cover with the
number of items; every other member has `stack_hidden` set and appears inside the stack (viewer strip,
stack page), in albums, favorites, people and search. The cover is always a member that is not in the
trash; a stack that falls below two members dissolves.
"""

from __future__ import annotations

import uuid

import frappe
from cloudy_core.api.router import ApiError
from frappe.utils import cint

MAX_ITEMS = 500


def _invalid(field: str, message: str) -> ApiError:
	return ApiError(400, "validation_error", "Invalid request", errors=[{"field": field, "message": message}])


def _stack(user: str, stack_id: str, lock: bool = False):
	rows = frappe.db.sql(
		"select name, owner_user, cover, size from `tabLens Stack` where name = %s and owner_user = %s"
		+ (" for update" if lock else ""),
		(stack_id, user),
		as_dict=True,
	)
	if not rows:
		raise ApiError(404, "not_found", "Not found")
	return rows[0]


def _own_assets(user: str, ids: list[str]) -> list:
	rows = frappe.db.sql(
		"""select name, stack, trashed, hidden, taken_at from `tabLens Asset`
		where owner_user = %s and name in %s for update""",
		(user, tuple(ids)),
		as_dict=True,
	)
	if len(rows) != len(set(ids)) or any(r.hidden for r in rows):
		raise ApiError(404, "not_found", "Not found")  # someone else's, or a Live Photo's motion part
	return rows


def create(user: str, ids: list[str], cover: str | None = None) -> dict:
	"""Stack the caller's items. Items already in stacks bring their stacks along (merged into the first
	one); `cover` is the item shown in the timeline (default: the current cover, else the first id)."""
	ids = list(dict.fromkeys(ids))
	if cover and cover not in ids:
		ids.insert(0, cover)
	rows = _own_assets(user, ids)
	existing = []
	for r in sorted(rows, key=lambda r: ids.index(r.name)):
		if r.stack and r.stack not in existing:
			existing.append(r.stack)
	members = set(ids)
	for sid in existing:
		members.update(frappe.get_all("Lens Asset", filters={"stack": sid, "owner_user": user}, pluck="name"))
	if len(members) < 2:
		raise _invalid("ids", "a stack needs at least two items")
	if len(members) > MAX_ITEMS:
		raise _invalid("ids", f"at most {MAX_ITEMS} items")
	if existing:
		target = _stack(user, existing[0], lock=True)
		sid = target.name
		cover = cover or target.cover or ids[0]
		for other in existing[1:]:
			frappe.db.delete("Lens Stack", {"name": other, "owner_user": user})
	else:
		sid = str(uuid.uuid4())
		cover = cover or ids[0]
		frappe.get_doc(
			{"doctype": "Lens Stack", "name": sid, "owner_user": user, "cover": cover, "size": len(members)}
		).db_insert()
	frappe.db.sql(
		"update `tabLens Asset` set stack = %s where owner_user = %s and name in %s",
		(sid, user, tuple(members)),
	)
	frappe.db.set_value("Lens Stack", sid, "cover", cover, update_modified=False)
	normalize(sid)
	return get(user, sid)


def normalize(stack_id: str) -> None:
	"""Keep a stack consistent after any change: two or more members, a cover that is not in the trash
	when any member is not, and every other member shown only inside the stack."""
	row = frappe.db.sql(
		"select name, cover from `tabLens Stack` where name = %s for update", stack_id, as_dict=True
	)
	members = frappe.db.sql(
		"select name, trashed from `tabLens Asset` where stack = %s order by taken_at, name",
		stack_id,
		as_dict=True,
	)
	if not row or len(members) < 2:
		frappe.db.sql(
			"update `tabLens Asset` set stack = null, stack_hidden = 0 where stack = %s",
			stack_id,
		)
		frappe.db.delete("Lens Stack", {"name": stack_id})
		return
	live = [m.name for m in members if not m.trashed]
	cover = row[0].cover
	if cover not in {m.name for m in members} or (live and cover not in live):
		cover = live[0] if live else members[0].name
	frappe.db.sql(
		"update `tabLens Asset` set stack_hidden = (name <> %s) where stack = %s",
		(cover, stack_id),
	)
	frappe.db.set_value("Lens Stack", stack_id, {"cover": cover, "size": len(members)}, update_modified=False)


def normalize_for(asset_ids: list[str]) -> None:
	"""After items moved to or from the trash, or were deleted."""
	if not asset_ids:
		return
	for (sid,) in frappe.db.sql(
		"select distinct stack from `tabLens Asset` where name in %s and stack is not null",
		(tuple(asset_ids),),
	):
		normalize(sid)


def set_cover(user: str, stack_id: str, asset_id: str) -> dict:
	_stack(user, stack_id, lock=True)
	if not frappe.db.exists(
		"Lens Asset", {"name": asset_id, "stack": stack_id, "owner_user": user, "trashed": 0}
	):
		raise ApiError(404, "not_found", "Not found")
	frappe.db.set_value("Lens Stack", stack_id, "cover", asset_id, update_modified=False)
	normalize(stack_id)
	return get(user, stack_id)


def remove(user: str, stack_id: str, ids: list[str]) -> dict | None:
	"""Take items out of a stack (they return to the timeline); None when the stack dissolved."""
	_stack(user, stack_id, lock=True)
	frappe.db.sql(
		"""update `tabLens Asset` set stack = null, stack_hidden = 0
		where stack = %s and owner_user = %s and name in %s""",
		(stack_id, user, tuple(ids)),
	)
	normalize(stack_id)
	return get(user, stack_id) if frappe.db.exists("Lens Stack", stack_id) else None


def unstack(user: str, stack_id: str) -> int:
	_stack(user, stack_id, lock=True)
	count = cint(frappe.db.count("Lens Asset", {"stack": stack_id}))
	frappe.db.sql("update `tabLens Asset` set stack = null, stack_hidden = 0 where stack = %s", stack_id)
	frappe.db.delete("Lens Stack", {"name": stack_id})
	return count


def get(user: str, stack_id: str) -> dict:
	from cloudy_lens import lens

	s = _stack(user, stack_id)
	rows = frappe.db.sql(
		f"""select {lens.ASSET_FIELDS} from `tabLens Asset` where stack = %s and owner_user = %s
		order by (name = %s) desc, taken_at, name""",
		(stack_id, user, s.cover),
		as_dict=True,
	)
	return {"id": s.name, "cover": s.cover, "count": len(rows), "items": lens.views(rows, user)}


def summaries(stack_ids: set[str]) -> dict[str, dict]:
	"""Count and cover per stack, for the items of a listing."""
	if not stack_ids:
		return {}
	rows = frappe.db.sql(
		"select name, cover, size from `tabLens Stack` where name in %s", (tuple(stack_ids),), as_dict=True
	)
	return {r.name: {"id": r.name, "count": cint(r.size), "cover": r.cover} for r in rows}
