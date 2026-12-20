"""Drive as the destination of integrated scanners (D-178): Core's `cloudy_scanner_upload` hooks.

A scanner files into one account's My Drive, in a folder path the administrator chose (created as needed, owned
by the account). The administrator never browses the account's Drive; the account sees every scan in Drive."""

from __future__ import annotations

import frappe
from cloudy_core.api.router import ApiError
from frappe.utils import cint

from cloudy_drive import drive


def destination(user: str, path: str):
	"""The folder at `path` under the account's My Drive, created when missing (never in the trash)."""
	parent = drive.root_of(user)
	for part in path.split("/"):
		name = drive.clean_name(part)
		found = frappe.db.sql(
			"""select name from `tabDrive Node` where parent_node = %s and kind = 'folder' and trashed = 0
			and live_key = %s limit 1""",
			(parent.name, drive.name_key(name)),
		)
		if found:
			parent = drive.node(found[0][0])
			continue
		taken = drive._taken(parent.name, drive.name_key(name))
		if taken:  # a file has that name: the folder gets a free variant once, then is found by it
			name = drive.suggest_name(parent.name, name)
		parent = drive.node(drive.create_folder(user, parent.name, name).name)
	return parent


def upload(user: str, path: str, b: dict) -> dict:
	from cloudy_core.identity import accounts

	from cloudy_drive.api import begin_upload

	folder = destination(user, path)
	title = drive.clean_name(b["name"])
	source = drive.clean_source(
		{
			"v": 1,
			"kind": "printer-escl",
			"client": "cloudy-scanner",
			**({"pages": b["pages"]} if b.get("pages") else {}),
			**({"ocr": b["ocr"]} if b.get("ocr") else {}),
			**({"naming": "off"} if b.get("naming") == "off" else {}),
		}
	)
	response = begin_upload(
		user,
		folder,
		None,
		title,
		"rename",
		b["size"],
		"application/pdf",
		b.get("sha256"),
		{},
		source,
		None,
		# No session: bound to the account's current state (a password change or sign-out everywhere
		# revokes an upload in progress; the worker then starts it again), like a share link.
		cint(accounts.get_account(user).session_epoch),
	)
	body = response.body if hasattr(response, "body") else response
	body["folder_id"] = folder.name
	return body


def upload_result(user: str, upload_id: str) -> dict:
	up = frappe.db.get_value(
		"Drive Upload",
		{"name": upload_id, "user": user, "source": ["like", '%"printer-escl"%']},
		["result_node"],
		as_dict=True,
	)
	if not up:
		raise ApiError(404, "not_found", "Not found")
	state = frappe.db.get_value("Cloudy Upload Session", upload_id, "state")
	n = drive.node(up.result_node) if up.result_node else None
	return {
		"state": state,
		"node": {
			"id": n.name,
			"name": n.title,
			"size": n.size,
			"sha256": _sha(n),
			"parent_id": n.parent_node,
			"trashed": bool(n.trashed),
		}
		if n
		else None,
	}


def _sha(n) -> str | None:
	row = frappe.db.sql(
		"""select b.sha256 from `tabDrive Version` v join `tabCloudy Object Ref` r on r.name = v.ref
		join `tabCloudy Blob` b on b.name = r.blob where v.name = %s""",
		n.current_version,
	)
	return row[0][0] if row else None
