"""Drive: files and folders on top of Core's storage references.

Model (study doc 09, Revision 1 doc 06):
- Every account has one space, rooted at a folder node. Node ids never change on rename or move.
- A file's content is a chain of immutable versions; each version holds its own storage reference.
- Names are NFC and unique per folder, compared casefolded (`live_key`, enforced by a unique index).
- Trash keeps the subtree in place; everything trashed together shares a `trash_group`.
- Sharing adds rights to a subtree for another account (viewer or editor); grants never remove rights.
- Every mutation appends to the space's change journal (cursor = row number) for sync clients.
- Data beats deletes: content that arrives for a trashed or deleted folder lands in "Recovered items".
"""

from __future__ import annotations

import json
import os
import posixpath
import unicodedata
import uuid

import frappe
from cloudy_core import audit
from cloudy_core.api.router import ApiError
from cloudy_core.storage.engine import usage_changed
from frappe.utils import add_to_date, cint, get_datetime, now_datetime

ROLES = {"viewer": 1, "editor": 2, "owner": 3}
MAX_DEPTH = 18  # path holds up to 20 ids of 37 characters within its 760-character index
MAX_VERSIONS = 20
COPY_LIMIT = 2000
RECOVERED = "Recovered items"
NODE_FIELDS = (
	"name, owner_user, parent_node, kind, title, color, name_key, path, is_root, size, content_type, sha256, "
	"current_version, content_version, metadata_version, trashed, trash_root, trashed_at, trashed_by, "
	"trash_group, created_by_user, updated_by_user, updated_at, creation, file_modified_at, file_created_at, "
	"source"
)
# Original file times sent by clients (D-176): accepted from 1970 to one day ahead, otherwise ignored.
EARLIEST_FILE_TIME = "1970-01-01 00:00:00"


def file_times(modified, created) -> dict:
	"""Original modification and creation times a client read from the file (D-176), in system time, or
	nothing for a value that is missing or implausible. Kept apart from `updated_at` (when Cloudy changed it)."""
	from cloudy_core.timeutil import to_system

	latest = add_to_date(now_datetime(), days=1)
	out = {}
	for key, value in (("file_modified_at", modified), ("file_created_at", created)):
		if not value:
			continue
		try:
			t = to_system(value)
		except Exception:
			continue
		if get_datetime(EARLIEST_FILE_TIME) <= get_datetime(t) <= latest:
			out[key] = t
	return out


def clean_source(value) -> str | None:
	"""The upload's origin (shared contract with Lens `origin`, D-174/D-175), stored as compact JSON."""
	if not value:
		return None
	keep = {k: value[k] for k in ("v", "kind", "client", "pages", "ocr", "naming") if k in value}
	return json.dumps(keep, separators=(",", ":"), sort_keys=True)


# --- names --------------------------------------------------------------------------------------------


def clean_name(value: str) -> str:
	"""A valid item name or a 400: no separators, control or format characters, not "." or ".."."""
	name = unicodedata.normalize("NFC", value or "").strip()
	bad = any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co") for c in name)
	if not name or name in (".", "..") or "/" in name or "\\" in name or bad or len(name) > 255:
		raise ApiError(
			400,
			"invalid_name",
			"Invalid name",
			errors=[{"field": "name", "message": "is not a valid file or folder name"}],
		)
	return name


def name_key(name: str) -> str:
	return unicodedata.normalize("NFC", name).casefold()


def _taken(parent: str, key: str, exclude: str | None = None) -> str | None:
	filters = {"parent_node": parent, "live_key": key}
	if exclude:  # (a `name != ""` filter matches nothing in Frappe, so add it only when needed)
		filters["name"] = ["!=", exclude]
	return frappe.db.get_value("Drive Node", filters, "name")


def suggest_name(parent: str, name: str) -> str:
	""" "Report.pdf" -> "Report (2).pdf", the first free variant in the folder."""
	stem, ext = posixpath.splitext(name)
	if not stem:  # ".env" has no extension
		stem, ext = name, ""
	for n in range(2, 10_000):
		candidate = f"{stem} ({n}){ext}"
		if not _taken(parent, name_key(candidate)):
			return candidate
	return f"{stem} ({uuid.uuid4().hex[:8]}){ext}"


def _is_duplicate(error: Exception) -> bool:
	if isinstance(error, frappe.UniqueValidationError | frappe.DuplicateEntryError):
		return True
	return bool(frappe.db.is_unique_key_violation(error))


def _conflict(parent: str, name: str) -> ApiError:
	return ApiError(
		409,
		"name_conflict",
		"An item with this name already exists here",
		existing_id=_taken(parent, name_key(name)),
		suggested_name=suggest_name(parent, name),
	)


# --- nodes and permissions -------------------------------------------------------------------------------


def node(node_id: str, lock: bool = False) -> frappe._dict | None:
	rows = frappe.db.sql(
		f"select {NODE_FIELDS} from `tabDrive Node` where name = %s {'for update' if lock else ''}",
		node_id,
		as_dict=True,
	)
	return rows[0] if rows else None


def ancestor_ids(n) -> list[str]:
	return [p for p in (n.path or "").split("/") if p]


def _grants(user: str, ids: list[str]) -> dict[str, str]:
	if not ids:
		return {}
	return dict(
		frappe.db.sql(
			"select node, role from `tabDrive Grant` where user = %s and node in %s", (user, tuple(ids))
		)
	)


def role_on(n, user: str) -> str | None:
	if n.owner_user == user:
		return "owner"
	best = None
	for role in _grants(user, ancestor_ids(n)).values():
		if best is None or ROLES[role] > ROLES[best]:
			best = role
	return best


def require(node_id: str, user: str, need: str = "viewer", lock: bool = False):
	"""The node if `user` holds at least `need` on it; 404 otherwise (no existence oracle)."""
	n = node(node_id, lock=lock) if node_id else None
	role = role_on(n, user) if n else None
	if not role:
		raise ApiError(404, "not_found", "Not found")
	if ROLES[role] < ROLES[need]:
		raise ApiError(403, "drive_forbidden", "You cannot change this item", role=role)
	n.role = role
	return n


def _live_folder(n) -> None:
	if n.kind != "folder":
		raise ApiError(409, "not_a_folder", "The target is not a folder")
	if n.trashed:
		raise ApiError(409, "in_trash", "The folder is in the trash")


def _current_root(user: str, lock: bool = False) -> str | None:
	# Newest first: where duplicates from before D-176 remain, the root in use stays the one in use.
	rows = frappe.db.sql(
		"""select name from `tabDrive Node` where owner_user = %s and is_root = 1
		order by creation desc, name desc limit 1"""
		+ (" for update" if lock else ""),
		user,
	)
	return rows[0][0] if rows else None


def root_of(user: str):
	"""The account's My Drive, created on first use. Exactly one per account (D-176, `roots`)."""
	name = _current_root(user)
	if name:
		return node(name)
	# Serialise creation per account (the account row is the lock) and read the latest committed rows: a
	# plain re-read inside REPEATABLE READ would reuse the snapshot and miss a root committed meanwhile.
	frappe.db.sql("select name from `tabCloudy Account` where user = %s for update", user)
	name = _current_root(user, lock=True)
	if not name:
		name = str(uuid.uuid7())
		frappe.db.savepoint("drive_root")
		try:
			_insert_node(name, user, None, "folder", "My Drive", f"/{name}/", user, is_root=1)
		except Exception as e:
			if not _is_duplicate(e):
				raise
			# The unique root index refused it: another request created the root first.
			frappe.db.rollback(save_point="drive_root")
			name = _current_root(user, lock=True)
		else:
			# Created on first use, often by a GET (which Frappe does not commit): keep it now.
			frappe.db.commit()
	return node(name)


def _insert_node(
	name, owner, parent, kind, title, path, actor, is_root=0, client_op_id=None, live=True, **content
) -> None:
	now = now_datetime()
	doc = frappe.get_doc(
		{
			"doctype": "Drive Node",
			"name": name,
			"owner_user": owner,
			"parent_node": parent,
			"kind": kind,
			"title": title,
			"name_key": name_key(title),
			"live_key": None if is_root or not live else name_key(title),
			"path": path,
			"is_root": is_root,
			"content_version": 0,
			"metadata_version": 1,
			"created_by_user": actor,
			"updated_by_user": actor,
			"updated_at": now,
			"client_op_id": client_op_id,
			**content,
		}
	)
	doc.insert(ignore_permissions=True)
	journal(owner, "upsert", name, parent)


def _child_path(parent, child_id: str) -> str:
	if len(ancestor_ids(parent)) >= MAX_DEPTH:
		raise ApiError(409, "too_deep", "Folders cannot be nested this deeply")
	return f"{parent.path}{child_id}/"


def journal(space_user: str, op: str, node_id: str, parent: str | None) -> None:
	frappe.get_doc(
		{
			"doctype": "Drive Change",
			"space_user": space_user,
			"op": op,
			"node": node_id,
			"parent_node": parent,
			"at": now_datetime(),
		}
	).insert(ignore_permissions=True)


def _touch(n, user: str, **values) -> None:
	values.update(
		updated_by_user=user, updated_at=now_datetime(), metadata_version=cint(n.metadata_version) + 1
	)
	frappe.db.set_value("Drive Node", n.name, values, update_modified=False)


# --- views ---------------------------------------------------------------------------------------------


def _names(users: set) -> dict[str, str]:
	users.discard(None)
	if not users:
		return {}
	return dict(
		frappe.get_all(
			"User", filters={"name": ["in", list(users)]}, fields=["name", "full_name"], as_list=True
		)
	)


def views(nodes: list, user: str, role: str | None = None) -> list[dict]:
	"""API views for nodes the caller may see; `role` is the caller's role when known for all of them."""
	if not nodes:
		return []
	ids = [n.name for n in nodes]
	favorites = set(
		frappe.get_all("Drive Favorite", filters={"user": user, "node": ["in", ids]}, pluck="node")
	)
	shared = set(frappe.get_all("Drive Grant", filters={"node": ["in", ids]}, pluck="node"))
	names = _names({n.updated_by_user for n in nodes} | {n.owner_user for n in nodes})
	thumbs = _thumbnails(nodes, user)
	folders = [n.name for n in nodes if n.kind == "folder"]
	children = (
		dict(
			frappe.db.sql(
				"""select parent_node, count(*) from `tabDrive Node` where parent_node in %s and trashed = 0
				group by parent_node""",
				(tuple(folders),),
			)
		)
		if folders
		else {}
	)
	out = []
	for n in nodes:
		r = role or getattr(n, "role", None) or role_on(n, user)
		out.append(
			{
				"id": n.name,
				"name": n.title,
				"kind": n.kind,
				"color": (getattr(n, "color", None) or "ok") if n.kind == "folder" else None,
				"items": cint(children.get(n.name)) if n.kind == "folder" else None,
				"parent_id": n.parent_node,
				"size": cint(n.size),
				"content_type": n.content_type,
				"content_version": cint(n.content_version),
				"metadata_version": cint(n.metadata_version),
				"sha256": n.sha256,
				"is_root": bool(n.is_root),
				"trashed": bool(n.trashed),
				"trashed_at": n.trashed_at,
				"favorite": n.name in favorites,
				"shared": n.name in shared,
				"role": r,
				# The top of a share: shared with the caller, its parent not (apps show it under "Shared").
				"shared_root": r != "owner" and _grants(user, ancestor_ids(n)[:-1]) == {},
				"owner": {"email": n.owner_user, "name": names.get(n.owner_user)},
				"updated_by": names.get(n.updated_by_user),
				"updated_at": n.updated_at,
				"created_at": n.creation,
				# Times the file itself carries, when a client sent them (D-176); null when unknown.
				"file_modified_at": getattr(n, "file_modified_at", None),
				"file_created_at": getattr(n, "file_created_at", None),
				"source_kind": _source_kind(getattr(n, "source", None)),
				"thumb": thumbs.get(n.name, {}).get("thumb"),
				"preview": thumbs.get(n.name, {}).get("preview"),
				# Office documents: PDF rendition link once made, and its state (pending, ready, failed).
				"doc": thumbs.get(n.name, {}).get("doc"),
				"doc_status": thumbs.get(n.name, {}).get("_doc_status"),
			}
		)
	return out


def _source_kind(source: str | None) -> str | None:
	try:
		return json.loads(source).get("kind") if source else None
	except ValueError:
		return None


def _thumbnails(nodes: list, user: str) -> dict[str, dict]:
	"""Derived images of photo and video files (made by Core's media worker), per node."""
	from cloudy_core.storage import media

	versions = {
		n.current_version: n.name
		for n in nodes
		if n.kind == "file" and n.current_version and media.kind_of(n.content_type)
	}
	if not versions:
		return {}
	refs = dict(
		frappe.db.sql("select ref, name from `tabDrive Version` where name in %s", (tuple(versions),))
	)
	found = media.links_for_refs(user, list(refs))
	out = {versions[refs[ref]]: dict(links) for ref, links in found.items()}
	types = {n.current_version: n.content_type for n in nodes if n.kind == "file"}
	docs = [v for v in versions if media.kind_of(types.get(v)) == "document"]
	if docs:
		for version, state in frappe.db.sql(
			"""select v.name, m.state from `tabDrive Version` v join `tabCloudy Object Ref` r on r.name = v.ref
			join `tabCloudy Media Item` m on m.name = r.`blob` where v.name in %s""",
			(tuple(docs),),
		):
			status = "ready" if state == "ready" else "failed" if state == "failed" else "pending"
			out.setdefault(versions[version], {})["_doc_status"] = status
	return out


def view(n, user: str) -> dict:
	return views([n], user)[0]


def content_summary(n) -> dict:
	"""Everything inside a folder (all levels, outside the trash): files and their size (folder header)."""
	row = frappe.db.sql(
		"""select count(*), coalesce(sum(size), 0) from `tabDrive Node`
		where path like %s and name != %s and kind = 'file' and trashed = 0""",
		(n.path.replace("%", r"\%") + "%", n.name),
	)[0]
	return {"files": cint(row[0]), "bytes": cint(row[1])}


def breadcrumbs(n, user: str) -> list[dict]:
	"""From the caller's top (their root, or the highest item shared with them) down to `n`."""
	ids = ancestor_ids(n)
	rows = {
		r.name: r
		for r in frappe.db.sql(
			f"select {NODE_FIELDS} from `tabDrive Node` where name in %s", (tuple(ids),), as_dict=True
		)
	}
	if n.owner_user != user:
		granted = _grants(user, ids)
		start = next((i for i, a in enumerate(ids) if a in granted), len(ids) - 1)
		ids = ids[start:]
	return [{"id": i, "name": rows[i].title, "is_root": bool(rows[i].is_root)} for i in ids if i in rows]


def locations(nodes: list, user: str) -> dict[str, list[dict]]:
	"""Where each item is, for lists that mix folders (search, recent, starred, trash, largest files): its
	folders from the caller's top down to its parent, as in `breadcrumbs`. One query for all of them."""
	chains = {n.name: ancestor_ids(n)[:-1] for n in nodes}
	ids = {i for chain in chains.values() for i in chain}
	if not ids:
		return {n.name: [] for n in nodes}
	rows = {
		r.name: r
		for r in frappe.db.sql(
			"select name, title, is_root, owner_user from `tabDrive Node` where name in %s",
			(tuple(ids),),
			as_dict=True,
		)
	}
	foreign = [i for n in nodes if n.owner_user != user for i in chains[n.name]]
	granted = _grants(user, foreign) if foreign else {}
	out = {}
	for n in nodes:
		chain = chains[n.name]
		if n.owner_user != user:  # shared with the caller: start at the highest item they were given
			start = next((k for k, a in enumerate(chain) if a in granted), len(chain))
			chain = chain[start:]
		out[n.name] = [
			{"id": i, "name": rows[i].title, "is_root": bool(rows[i].is_root)} for i in chain if i in rows
		]
	return out


MEDIA_TYPES = ("image/", "video/", "audio/")
ARCHIVE_TYPES = (
	"application/zip",
	"application/x-7z-compressed",
	"application/x-rar-compressed",
	"application/vnd.rar",
	"application/x-tar",
	"application/gzip",
)


def large_files(user: str, limit: int = 50) -> list:
	"""The caller's largest files in Drive (current versions, outside the trash), largest first."""
	return frappe.db.sql(
		f"""select {NODE_FIELDS} from `tabDrive Node` where owner_user = %s and kind = 'file' and trashed = 0
		order by size desc, name limit %s""",
		(user, limit),
		as_dict=True,
	)


# --- folders, rename, move -----------------------------------------------------------------------------


FOLDER_COLORS = ("ok", "info", "vio", "mem", "err", "gray")


def clean_color(value) -> str | None:
	if value in (None, "", "ok"):
		return None  # the default (green) is stored as empty
	if value not in FOLDER_COLORS:
		raise ApiError(
			400,
			"validation_error",
			"Invalid request",
			errors=[{"field": "color", "message": "unknown colour"}],
		)
	return value


def create_folder(
	user: str, parent_id: str, name: str, client_op_id: str | None = None, color: str | None = None
):
	if client_op_id:
		existing = frappe.db.get_value(
			"Drive Node", {"client_op_id": client_op_id, "created_by_user": user}, "name"
		)
		if existing:
			return node(existing)  # an idempotent retry
	parent = require(parent_id, user, "editor", lock=True)
	_live_folder(parent)
	name = clean_name(name)
	if _taken(parent.name, name_key(name)):
		raise _conflict(parent.name, name)
	new_id = str(uuid.uuid7())
	try:
		_insert_node(
			new_id,
			parent.owner_user,
			parent.name,
			"folder",
			name,
			_child_path(parent, new_id),
			user,
			client_op_id=client_op_id,
			color=clean_color(color),
		)
	except Exception as e:
		if _is_duplicate(e):
			raise _conflict(parent.name, name) from None
		raise
	return node(new_id)


def update(
	user: str,
	node_id: str,
	name: str | None,
	parent_id: str | None,
	version: int | None,
	color: str | None = None,
	set_color: bool = False,
):
	n = require(node_id, user, "editor", lock=True)
	if n.is_root:
		raise ApiError(409, "root_immutable", "The top folder cannot be renamed or moved")
	if n.trashed:
		raise ApiError(409, "in_trash", "Restore the item first")
	if version is not None and cint(version) != cint(n.metadata_version):
		raise ApiError(412, "version_conflict", "The item changed in the meantime", current=view(n, user))
	new_name = clean_name(name) if name is not None else n.title
	parent = n.parent_node
	moved = parent_id is not None and parent_id != n.parent_node
	if moved:
		target = require(parent_id, user, "editor", lock=True)
		_live_folder(target)
		if target.owner_user != n.owner_user:
			raise ApiError(
				409, "cross_space_move", "Items can only be moved within the same Drive; copy them instead"
			)
		if target.path.startswith(n.path):
			raise ApiError(409, "move_into_itself", "A folder cannot be moved into itself")
		parent = target.name
	if _taken(parent, name_key(new_name), exclude=n.name):
		raise _conflict(parent, new_name)
	values = {"title": new_name, "name_key": name_key(new_name), "live_key": name_key(new_name)}
	if set_color:
		if n.kind != "folder":
			raise ApiError(
				400,
				"validation_error",
				"Invalid request",
				errors=[{"field": "color", "message": "folders only"}],
			)
		values["color"] = clean_color(color)
	try:
		if moved:
			old_prefix, new_prefix = n.path, _child_path(target, n.name)
			values["parent_node"] = parent
			# One statement re-roots the whole subtree (paths are prefixes).
			frappe.db.sql(
				"""update `tabDrive Node` set path = concat(%s, substring(path, %s))
				where path like %s""",
				(new_prefix, len(old_prefix) + 1, old_prefix.replace("%", r"\%") + "%"),
			)
		_touch(n, user, **values)
	except Exception as e:
		if _is_duplicate(e):
			raise _conflict(parent, new_name) from None
		raise
	journal(n.owner_user, "subtree_moved" if moved and n.kind == "folder" else "upsert", n.name, parent)
	if moved:
		audit.record("drive.item_moved", subject=n.name, to=parent)
	return node(n.name)


# --- trash ---------------------------------------------------------------------------------------------


def trash(user: str, node_id: str):
	n = require(node_id, user, "editor", lock=True)
	usage_changed(n.owner_user)  # the owner's storage split counts it as trash now
	if n.is_root:
		raise ApiError(409, "root_immutable", "The top folder cannot be moved to the trash")
	if n.trashed:
		return n
	now = now_datetime()
	frappe.db.sql(
		"""update `tabDrive Node` set trashed = 1, live_key = null, trash_group = %s, trashed_at = %s,
		trashed_by = %s where path like %s and trashed = 0""",
		(n.name, now, user, n.path + "%"),
	)
	frappe.db.set_value("Drive Node", n.name, {"trash_root": 1}, update_modified=False)
	journal(n.owner_user, "delete", n.name, n.parent_node)
	audit.record("drive.item_trashed", subject=n.name, kind=n.kind)
	return node(n.name)


def recovered_folder(space_user: str):
	"""The space's "Recovered items" folder (DS-1), created on first use."""
	root = root_of(space_user)
	existing = _taken(root.name, name_key(RECOVERED))
	if existing:
		found = node(existing)
		if found.kind == "folder":
			return found
	new_id = str(uuid.uuid7())
	title = RECOVERED if not existing else suggest_name(root.name, RECOVERED)
	_insert_node(new_id, space_user, root.name, "folder", title, _child_path(root, new_id), space_user)
	return node(new_id)


def restore(user: str, node_id: str):
	n = require(node_id, user, "editor", lock=True)
	usage_changed(n.owner_user)
	if not n.trash_root:
		raise ApiError(409, "not_in_trash", "The item is not in the trash")
	parent = node(n.parent_node, lock=True) if n.parent_node else None
	if not parent or parent.trashed:
		parent = recovered_folder(n.owner_user)  # never silently recreate a deleted folder (DS-1)
	title = n.title if not _taken(parent.name, n.name_key) else suggest_name(parent.name, n.title)
	if parent.name != n.parent_node:
		old_prefix, new_prefix = n.path, _child_path(parent, n.name)
		frappe.db.sql(
			"update `tabDrive Node` set path = concat(%s, substring(path, %s)) where path like %s",
			(new_prefix, len(old_prefix) + 1, old_prefix + "%"),
		)
	frappe.db.sql(
		"""update `tabDrive Node` set trashed = 0, trash_group = null, trashed_at = null, trashed_by = null,
		live_key = name_key where trash_group = %s""",
		n.name,
	)
	_touch(
		n,
		user,
		parent_node=parent.name,
		title=title,
		name_key=name_key(title),
		live_key=name_key(title),
		trash_root=0,
	)
	journal(n.owner_user, "subtree_moved" if n.kind == "folder" else "upsert", n.name, parent.name)
	audit.record("drive.item_restored", subject=n.name)
	return node(n.name)


def delete_forever(user: str, node_id: str) -> int:
	n = require(node_id, user, "owner", lock=True)
	if not n.trash_root:
		raise ApiError(409, "not_in_trash", "Move the item to the trash first")
	ids = frappe.get_all("Drive Node", filters={"trash_group": n.name}, pluck="name")
	_purge(ids, release=True)
	audit.record("drive.item_deleted", subject=n.name, items=len(ids))
	return len(ids)


def _purge(ids: list[str], release: bool = False) -> None:
	"""Remove nodes for good: their versions' storage references go, then grants, favorites and the
	rows. `release`: a permanent deletion of the owner (Core frees the storage now and deletes the
	bytes at once, D-150); account deletion keeps Core's grace period."""
	from cloudy_core import links
	from cloudy_core.storage import engine

	for node_id in ids:  # links to items deleted for good point at nothing: end them
		links.revoke_for_target("drive_node", node_id, "deleted")
	for chunk in (ids[i : i + 200] for i in range(0, len(ids), 200)):
		for v in frappe.get_all("Drive Version", filters={"node": ["in", chunk]}, fields=["name", "ref"]):
			_drop_ref(engine, v.ref, release)
		for doctype, field in (
			("Drive Version", "node"),
			("Drive Grant", "node"),
			("Drive Favorite", "node"),
		):
			frappe.db.delete(doctype, {field: ["in", chunk]})
		frappe.db.delete("Drive Node", {"name": ["in", chunk]})


def _drop_ref(engine, ref_id: str | None, release: bool = False) -> None:
	if not ref_id:
		return
	owner = frappe.db.get_value("Cloudy Object Ref", ref_id, "user")
	if owner:
		engine.drop_ref(owner, ref_id, release=release)


def empty_trash(user: str) -> int:
	roots = frappe.get_all("Drive Node", filters={"owner_user": user, "trash_root": 1}, pluck="name")
	count = 0
	for root in roots:
		count += delete_forever(user, root)
	return count


def purge_expired_trash(days: int = 30) -> int:
	"""Scheduled: items in the trash for more than `days` are deleted for good."""
	cutoff = add_to_date(now_datetime(), days=-days)
	roots = frappe.get_all(
		"Drive Node",
		filters=[["trash_root", "=", 1], ["trashed_at", "is", "set"], ["trashed_at", "<", cutoff]],
		fields=["name", "owner_user"],
	)
	for r in roots:
		ids = frappe.get_all("Drive Node", filters={"trash_group": r.name}, pluck="name")
		_purge(ids, release=True)  # the trash's retention is the recovery period: nothing is kept after it
		audit.record("drive.trash_expired", subject=r.name, items=len(ids), actor="Administrator")
		frappe.db.commit()
	return len(roots)


def trashed_refs() -> str:
	"""Hook `cloudy_trashed_refs`: the user's Drive references in the trash (Core's storage split)."""
	return """select v.ref from `tabDrive Version` v
		join `tabDrive Node` n on n.name = v.node
		join `tabCloudy Object Ref` o on o.name = v.ref
		where n.trashed = 1 and o.user = %(user)s"""


def logical_usage() -> tuple[str, str]:
	"""Hook `cloudy_logical_usage`: every version of every Drive file the person owns (trash included), at its
	own size, before Core's deduplication (the same bytes in two versions or files are stored once)."""
	return (
		"drive",
		"""select coalesce(sum(v.size), 0) from `tabDrive Version` v
		join `tabCloudy Object Ref` o on o.name = v.ref
		where o.user = %(user)s""",
	)


def list_trash(user: str) -> list:
	"""Trashed items in the caller's own space (others' trash is theirs)."""
	return frappe.db.sql(
		f"""select {NODE_FIELDS} from `tabDrive Node` where owner_user = %s and trash_root = 1
		order by trashed_at desc limit 1000""",
		user,
		as_dict=True,
	)


# --- files and versions ---------------------------------------------------------------------------------


def _add_version(n, ref, user: str, times: dict | None = None) -> str:
	number = (
		cint(
			frappe.db.sql("select coalesce(max(number), 0) from `tabDrive Version` where node = %s", n.name)[
				0
			][0]
		)
		+ 1
	)
	sha = frappe.db.get_value("Cloudy Blob", ref.blob, "sha256") if getattr(ref, "blob", None) else None
	version = frappe.get_doc(
		{
			"doctype": "Drive Version",
			"node": n.name,
			"number": number,
			"ref": ref.name,
			"size": cint(ref.size),
			"sha256": sha,
			"content_type": ref.content_type,
			"created_by_user": user,
			"created_at": now_datetime(),
			"file_modified_at": (times or {}).get("file_modified_at"),
		}
	).insert(ignore_permissions=True)
	# A new version without a time from the client was modified now (Cloudy's time is the best known).
	original = {"file_modified_at": (times or {}).get("file_modified_at") or now_datetime()}
	if (times or {}).get("file_created_at") and not getattr(n, "file_created_at", None):
		original["file_created_at"] = times["file_created_at"]
	frappe.db.set_value(
		"Drive Node",
		n.name,
		{
			**original,
			"current_version": version.name,
			"size": cint(ref.size),
			"content_type": ref.content_type,
			"sha256": sha,
			"content_version": number,
			"updated_by_user": user,
			"updated_at": now_datetime(),
			"metadata_version": cint(n.metadata_version) + 1,
		},
		update_modified=False,
	)
	_prune_versions(n.name)
	return version.name


def _prune_versions(node_id: str) -> None:
	from cloudy_core.storage import engine

	old = frappe.get_all(
		"Drive Version",
		filters={"node": node_id},
		fields=["name", "ref"],
		order_by="number desc",
		start=MAX_VERSIONS,
	)
	for v in old:
		_drop_ref(engine, v.ref, release=True)  # versions beyond the kept number are deleted for good
		frappe.db.delete("Drive Version", v.name)


def attach(
	user: str,
	space_user: str,
	parent_id: str | None,
	target_id: str | None,
	title: str,
	ref,
	on_conflict: str,
	times: dict | None = None,
	source: str | None = None,
):
	"""Place a committed reference: a new version of `target_id`, or a new file in `parent_id`.

	Runs inside Core's commit (or the deduplicated upload request). Permission is checked again: an
	account that lost access is refused (DS-3). Content for a trashed or deleted destination goes to
	Recovered items instead of being lost (DS-1, DS-2)."""
	target = node(target_id, lock=True) if target_id else None
	if target and not target.trashed and target.kind == "file":
		if ROLES.get(role_on(target, user) or "", 0) < ROLES["editor"]:
			raise ApiError(403, "drive_forbidden", "No longer allowed to change this file")
		_add_version(target, ref, user, times)
		journal(target.owner_user, "upsert", target.name, target.parent_node)
		return target.name
	parent = node(parent_id or (target.parent_node if target else None) or "", lock=True)
	if parent and not parent.trashed:
		if ROLES.get(role_on(parent, user) or "", 0) < ROLES["editor"]:
			raise ApiError(403, "drive_forbidden", "No longer allowed to add files here")
	else:
		space = parent.owner_user if parent else space_user or user
		if space != user and not parent:
			space = user  # the destination is gone: keep the content in the uploader's own space
		parent = recovered_folder(space)
	existing = _taken(parent.name, name_key(title))
	if existing and on_conflict == "version" and not target:
		same = node(existing, lock=True)
		if same.kind == "file":
			_add_version(same, ref, user, times)
			journal(same.owner_user, "upsert", same.name, same.parent_node)
			return same.name
	if existing:
		title = suggest_name(parent.name, title)
	new_id = str(uuid.uuid7())
	_insert_node(
		new_id,
		parent.owner_user,
		parent.name,
		"file",
		title,
		_child_path(parent, new_id),
		user,
		size=0,
		source=source,
	)
	_add_version(node(new_id), ref, user, times)
	return new_id


def on_upload_committed(upload_id: str, ref, user: str, app: str) -> None:
	"""Core hook `cloudy_upload_committed`: put a finished Drive upload into its folder."""
	if app != "drive":
		return
	up = frappe.db.get_value(
		"Drive Upload",
		upload_id,
		[
			"name",
			"space_user",
			"parent_node",
			"target_node",
			"title",
			"on_conflict",
			"result_node",
			"file_modified_at",
			"file_created_at",
			"source",
		],
		as_dict=True,
		for_update=True,
	)
	if not up or up.result_node:
		return
	times = {k: up[k] for k in ("file_modified_at", "file_created_at") if up[k]}
	result = attach(
		user,
		up.space_user,
		up.parent_node,
		up.target_node,
		up.title,
		ref,
		up.on_conflict or "rename",
		times,
		up.source,
	)
	frappe.db.set_value("Drive Upload", upload_id, "result_node", result, update_modified=False)
	if not up.target_node:  # a new scanned PDF gets a name suggestion (D-174)
		from cloudy_drive import scannames

		scannames.on_file_added(result, up.source)


def ref_readable(ref_id: str, user: str) -> bool:
	"""Core hook `cloudy_ref_readable`: a version's content is readable by anyone who can see its file."""
	for node_id in frappe.get_all("Drive Version", filters={"ref": ref_id}, pluck="node"):
		n = node(node_id)
		if n and role_on(n, user):
			return True
	return False


def version_list(n) -> list[dict]:
	rows = frappe.get_all(
		"Drive Version",
		filters={"node": n.name},
		fields=["name", "number", "size", "sha256", "content_type", "created_by_user", "created_at"],
		order_by="number desc",
	)
	names = _names({r.created_by_user for r in rows})
	return [
		{
			"id": r.name,
			"number": r.number,
			"size": cint(r.size),
			"sha256": r.sha256,
			"content_type": r.content_type,
			"created_by": names.get(r.created_by_user),
			"created_at": r.created_at,
			"current": r.name == n.current_version,
		}
		for r in rows
	]


# Audit events shown in an item's activity; sharing changes only to those who may manage access.
ACTIVITY_EVENTS = (
	"drive.item_moved",
	"drive.item_trashed",
	"drive.item_restored",
	"drive.version_restored",
	"drive.item_copied",
	"drive.shared",
	"drive.unshared",
)
SHARING_EVENTS = ("drive.shared", "drive.unshared")


def activity(n, limit: int = 50) -> list[dict]:
	"""What happened to an item, newest first (design 44, Activity): its creation and each new version, then
	the moves, trash, restores, copies and sharing changes the audit log recorded for it. `n.role` is the
	caller's role (from `require`): viewers do not see who it was shared with or when."""
	if n.kind == "file":
		rows = [
			{
				"type": "created" if v["number"] == 1 else "updated",
				"at": v["created_at"],
				"by": v["created_by"],
			}
			for v in version_list(n)
		]
	else:
		rows = [
			{"type": "created", "at": n.creation, "by": _names({n.created_by_user}).get(n.created_by_user)}
		]
	kinds = tuple(e for e in ACTIVITY_EVENTS if ROLES[n.role] >= ROLES["editor"] or e not in SHARING_EVENTS)
	events = frappe.db.sql(
		"""select event, actor, creation from `tabCloudy Audit Event`
		where subject = %s and event in %s and outcome = 'success' order by creation desc limit %s""",
		(n.name, kinds, limit),
		as_dict=True,
	)
	names = _names({e.actor for e in events})
	rows += [{"type": e.event.split(".", 1)[1], "at": e.creation, "by": names.get(e.actor)} for e in events]
	rows.sort(key=lambda r: get_datetime(r["at"]), reverse=True)
	return rows[:limit]


def restore_version(user: str, node_id: str, version_id: str):
	from cloudy_core.storage import engine

	n = require(node_id, user, "editor", lock=True)
	if n.trashed:
		raise ApiError(409, "in_trash", "Restore the item first")
	v = frappe.db.get_value(
		"Drive Version", {"name": version_id, "node": n.name}, ["name", "ref"], as_dict=True
	)
	if not v:
		raise ApiError(404, "not_found", "Not found")
	owner = frappe.db.get_value("Cloudy Object Ref", v.ref, "user")
	# Each version owns its reference, so the restored content gets a new one (no bytes are copied).
	copy = engine.clone_ref(owner, v.ref, "drive")
	ref = frappe.db.get_value(
		"Cloudy Object Ref", copy["id"], ["name", "blob", "size", "content_type"], as_dict=True
	)
	_add_version(n, ref, user)
	journal(n.owner_user, "upsert", n.name, n.parent_node)
	audit.record("drive.version_restored", subject=n.name, version=version_id)
	return node(n.name)


def copy(user: str, node_id: str, parent_id: str, name: str | None = None):
	from cloudy_core.storage import engine

	source = require(node_id, user, "viewer")
	if source.is_root or source.trashed:
		raise ApiError(409, "not_copyable", "This item cannot be copied")
	target = require(parent_id, user, "editor", lock=True)
	_live_folder(target)
	if target.path.startswith(source.path):
		raise ApiError(409, "move_into_itself", "A folder cannot be copied into itself")
	items = frappe.db.sql(
		f"select {NODE_FIELDS} from `tabDrive Node` where path like %s and trashed = 0 order by length(path)",
		source.path + "%",
		as_dict=True,
	)
	if len(items) > COPY_LIMIT:
		raise ApiError(413, "too_many_items", "Too many items to copy at once", limit=COPY_LIMIT)
	refs = {}
	for item in items:
		if item.kind == "file" and item.current_version:
			ref = frappe.db.get_value("Drive Version", item.current_version, "ref")
			owner = frappe.db.get_value("Cloudy Object Ref", ref, "user")
			if owner != user:
				# Deduplication never crosses accounts, so this would need a byte copy (not offered yet).
				raise ApiError(409, "copy_needs_download", "Files owned by someone else cannot be copied yet")
			refs[item.name] = ref
	title = clean_name(name) if name else source.title
	if _taken(target.name, name_key(title)):
		title = suggest_name(target.name, title)
	mapping = {source.parent_node: target.name}
	parents = {target.name: target}
	for item in items:
		new_parent = parents[mapping[item.parent_node]]
		new_id = str(uuid.uuid7())
		mapping[item.name] = new_id
		_insert_node(
			new_id,
			new_parent.owner_user,
			new_parent.name,
			item.kind,
			title if item.name == source.name else item.title,
			_child_path(new_parent, new_id),
			user,
		)
		created = node(new_id)
		parents[new_id] = created
		if item.name in refs:
			copied = engine.clone_ref(user, refs[item.name], "drive")
			ref = frappe.db.get_value(
				"Cloudy Object Ref", copied["id"], ["name", "blob", "size", "content_type"], as_dict=True
			)
			# A copy keeps the file's own times (as Finder and Explorer do); Cloudy's times are new.
			times = {k: getattr(item, k, None) for k in ("file_modified_at", "file_created_at")}
			_add_version(created, ref, user, {k: v for k, v in times.items() if v})
	audit.record("drive.item_copied", subject=source.name, copy=mapping[source.name], items=len(items))
	return node(mapping[source.name])


# --- sharing -------------------------------------------------------------------------------------------


def list_grants(n) -> list[dict]:
	rows = frappe.get_all(
		"Drive Grant", filters={"node": n.name}, fields=["name", "user", "role", "granted_by", "creation"]
	)
	names = _names({r.user for r in rows})
	return [
		{"id": r.name, "email": r.user, "name": names.get(r.user), "role": r.role, "created_at": r.creation}
		for r in rows
	]


def share(user: str, node_id: str, email: str, role: str):
	from cloudy_core.apps import app_role

	n = require(node_id, user, "owner", lock=True)
	if n.is_root:
		raise ApiError(409, "root_immutable", "Share folders inside your Drive instead")
	if n.trashed:
		raise ApiError(409, "in_trash", "Restore the item first")
	target = frappe.db.get_value("User", {"name": email.strip().lower(), "enabled": 1}, "name")
	# Only active accounts with Drive; an unknown address gets the same answer as one without Drive.
	if not target or app_role("drive") not in frappe.get_roles(target):
		raise ApiError(404, "recipient_not_found", "No Cloudy account with Drive uses this address")
	if target == user:
		raise ApiError(409, "share_with_self", "This item is already yours")
	existing = frappe.db.get_value("Drive Grant", {"node": n.name, "user": target}, "name")
	if existing:
		frappe.db.set_value("Drive Grant", existing, "role", role)
	else:
		frappe.get_doc(
			{"doctype": "Drive Grant", "node": n.name, "user": target, "role": role, "granted_by": user}
		).insert(ignore_permissions=True)
	journal(n.owner_user, "upsert", n.name, n.parent_node)
	audit.record("drive.shared", subject=n.name, recipient=target, role=role)
	if not existing:
		from cloudy_core.notifications import notify

		owner = frappe.db.get_value("User", user, "full_name") or user
		notify(target, "drive.share.received", {"owner": owner, "name": n.title}, "/drive/shared")
	return list_grants(n)


def unshare(user: str, node_id: str, grant_id: str):
	n = require(node_id, user, "owner", lock=True)
	grant = frappe.db.get_value("Drive Grant", {"name": grant_id, "node": n.name}, "user")
	if grant:
		frappe.db.delete("Drive Grant", grant_id)
		journal(n.owner_user, "upsert", n.name, n.parent_node)
		audit.record("drive.unshared", subject=n.name, recipient=grant)
	return list_grants(n)


# --- collections ---------------------------------------------------------------------------------------


def _visible_clause(user: str) -> tuple[str, list]:
	"""SQL condition for live nodes the caller can see: their own space plus shared subtrees."""
	granted = frappe.get_all("Drive Grant", filters={"user": user}, pluck="node")
	paths = [p for p in (frappe.db.get_value("Drive Node", g, "path") for g in granted) if p]
	clause = "(owner_user = %s" + "".join(" or path like %s" for _ in paths) + ")"
	return clause, [user, *[p + "%" for p in paths]]


def search(user: str, q: str, limit: int = 100) -> list:
	clause, values = _visible_clause(user)
	like = "%" + name_key(q).replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%"
	return frappe.db.sql(
		f"""select {NODE_FIELDS} from `tabDrive Node` where {clause} and trashed = 0 and is_root = 0
		and name_key like %s order by kind = 'file', updated_at desc limit %s""",
		(*values, like, limit),
		as_dict=True,
	)


def recent(user: str, limit: int = 100) -> list:
	clause, values = _visible_clause(user)
	return frappe.db.sql(
		f"""select {NODE_FIELDS} from `tabDrive Node` where {clause} and trashed = 0 and kind = 'file'
		order by updated_at desc limit %s""",
		(*values, limit),
		as_dict=True,
	)


def counts(user: str) -> dict:
	"""Numbers beside the navigation and on Home: My Drive's items and folders, starred items, trash."""
	root = root_of(user)
	top = frappe.db.sql(
		"""select count(*), coalesce(sum(kind = 'folder'), 0) from `tabDrive Node`
		where parent_node = %s and trashed = 0""",
		root.name,
	)[0]
	return {
		"items": cint(top[0]),
		"folders": cint(top[1]),
		"favorites": len(favorites(user)),
		"trash": cint(
			frappe.db.sql(
				"select count(*) from `tabDrive Node` where owner_user = %s and trash_root = 1", user
			)[0][0]
		),
	}


def admin_summary(start) -> dict:
	"""Administration home: files kept, added this week, and added per day since `start`."""
	total, week = frappe.db.sql(
		"""select count(*), coalesce(sum(creation >= now() - interval 7 day), 0)
		from `tabDrive Node` where kind = 'file' and trashed = 0"""
	)[0]
	daily = frappe.db.sql(
		"select date(creation), count(*) from `tabDrive Node` where kind = 'file' and creation >= %s group by 1",
		start,
	)
	return {
		"id": "drive",
		"total": cint(total),
		"week": cint(week),
		"daily": {str(d): cint(n) for d, n in daily},
	}


def favorites(user: str) -> list:
	ids = frappe.get_all("Drive Favorite", filters={"user": user}, pluck="node")
	if not ids:
		return []
	rows = frappe.db.sql(
		f"select {NODE_FIELDS} from `tabDrive Node` where name in %s and trashed = 0",
		(tuple(ids),),
		as_dict=True,
	)
	return [r for r in rows if role_on(r, user)]


def set_favorite(user: str, node_id: str, on: bool) -> None:
	require(node_id, user, "viewer")
	existing = frappe.db.get_value("Drive Favorite", {"user": user, "node": node_id}, "name")
	if on and not existing:
		frappe.get_doc({"doctype": "Drive Favorite", "user": user, "node": node_id}).insert(
			ignore_permissions=True
		)
	elif not on and existing:
		frappe.db.delete("Drive Favorite", existing)


def shared_with_me(user: str) -> list:
	ids = frappe.get_all("Drive Grant", filters={"user": user}, pluck="node")
	if not ids:
		return []
	return frappe.db.sql(
		f"""select {NODE_FIELDS} from `tabDrive Node` where name in %s and trashed = 0
		order by updated_at desc""",
		(tuple(ids),),
		as_dict=True,
	)


def archive_files(folder) -> list[tuple[str, str]]:
	"""Every current file below `folder` as (reference, path starting with the folder's name)."""
	rows = frappe.db.sql(
		"""select name, kind, title, path, current_version from `tabDrive Node`
		where path like %s and trashed = 0 and name != %s""",
		(folder.path + "%", folder.name),
		as_dict=True,
	)
	titles = {folder.name: folder.title, **{r.name: r.title for r in rows if r.kind == "folder"}}
	files = [r for r in rows if r.kind == "file" and r.current_version]
	refs = dict(
		frappe.db.sql(
			"select name, ref from `tabDrive Version` where name in %s",
			(tuple(f.current_version for f in files),),
		)
		if files
		else ()
	)
	out = []
	for f in files:
		ids = ancestor_ids(f)
		inner = ids[ids.index(folder.name) : -1] if folder.name in ids else [folder.name]
		if refs.get(f.current_version) and all(i in titles for i in inner):
			out.append((refs[f.current_version], "/".join([*(titles[i] for i in inner), f.title])))
	return sorted(out, key=lambda e: e[1].lower())


def archive_entries(user: str, ids: list[str]) -> tuple[str, list[tuple[str, str]]]:
	"""Files and folders `user` may read, for one ZIP download: (archive title, [(reference, path)])."""
	entries, title, shared = [], "Drive", []
	for node_id in dict.fromkeys(ids):
		n = require(node_id, user)
		if n.trashed:
			raise ApiError(404, "not_found", "Not found")
		if n.kind == "folder":
			entries += archive_files(n)
		elif n.current_version:
			entries.append((frappe.db.get_value("Drive Version", n.current_version, "ref"), n.title))
		if n.role != "owner":
			shared.append(n)
		if len(ids) == 1:
			title = os.path.splitext(n.title)[0] if n.kind == "file" else n.title
	for n in shared:  # reads of someone else's files are audited, as single downloads are
		audit.record("drive.shared_download", subject=n.name, owner=n.owner_user, archive=True)
	return title, [e for e in entries if e[0]]


def children(n, sort: str, descending: bool, limit: int, offset: int) -> tuple[list, int]:
	order = {
		"name": "name_key",
		"updated": "updated_at",
		"size": "size",
		# The file's own modification time where known (D-176), else when Cloudy last changed it.
		"modified": "coalesce(file_modified_at, updated_at)",
	}[sort]
	direction = "desc" if descending else "asc"
	rows = frappe.db.sql(
		f"""select {NODE_FIELDS} from `tabDrive Node` where parent_node = %s and trashed = 0
		order by kind = 'file', {order} {direction}, name_key limit %s offset %s""",
		(n.name, limit, offset),
		as_dict=True,
	)
	total = frappe.db.count("Drive Node", {"parent_node": n.name, "trashed": 0})
	return rows, total


def space_usage(user: str) -> dict:
	"""Sizes of the caller's Drive (current versions), split as the storage page shows them: media
	(images, videos, audio, archives) and documents (everything else), and the trash."""
	media = " or ".join(["content_type like %s"] * len(MEDIA_TYPES) + ["content_type in %s"])
	row = frappe.db.sql(
		f"""select coalesce(sum(case when trashed = 0 then size end), 0), coalesce(sum(case when trashed = 1 then size end), 0),
		sum(kind = 'file' and trashed = 0), sum(kind = 'folder' and trashed = 0 and is_root = 0),
		coalesce(sum(case when trashed = 0 and kind = 'file' and ({media}) then size end), 0)
		from `tabDrive Node` where owner_user = %s""",
		(*[f"{m}%" for m in MEDIA_TYPES], ARCHIVE_TYPES, user),
	)[0]
	return {
		"files_bytes": cint(row[0]),
		"trash_bytes": cint(row[1]),
		"files": cint(row[2]),
		"folders": cint(row[3]),
		"media_bytes": cint(row[4]),
		"documents_bytes": cint(row[0]) - cint(row[4]),
	}


# --- account deletion (cloudy_core.account_deletion, hook `cloudy_account_purge`) -------------------------


def purge_account(user: str) -> None:
	"""Everything Drive holds for `user`: their files and folders with every version, the shares they
	received, favorites, uploads and the sync journal. Their name is cleared from other people's items
	they edited."""
	ids = frappe.get_all("Drive Node", filters={"owner_user": user}, pluck="name")
	_purge(ids)
	frappe.db.delete("Drive Grant", {"user": user})
	frappe.db.delete("Drive Favorite", {"user": user})
	frappe.db.delete("Drive Change", {"space_user": user})
	frappe.db.delete("Drive Upload", {"user": user})
	for doctype, field in (
		("Drive Node", "trashed_by"),
		("Drive Node", "created_by_user"),
		("Drive Node", "updated_by_user"),
		("Drive Version", "created_by_user"),
		("Drive Grant", "granted_by"),
	):
		frappe.db.sql(f"update `tab{doctype}` set `{field}` = null where `{field}` = %s", (user,))
