"""Drive end to end through the edge and the real transfer service (synthetic accounts and data).

Covers the Drive invariants: stable ids, per-folder unique names, versions, conditional changes, trash
groups, Recovered items (DS-1), re-authorisation at commit (DS-3), sharing with the transfer re-check,
copies without bytes, the change journal and its expiry (DS-7).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import time
import typing
import unittest

import frappe
import requests
from test_transfer import TUS, UPLOADS, collect_test_objects, digest, stream

import support as s
from support import Client, problem

KiB = 1024


def setUpModule():
	s.connect()


def tearDownModule():
	collect_test_objects()
	s.write_secrets_for_log_scan()
	s.cleanup()
	frappe.destroy()


class Base(unittest.TestCase):
	def setUp(self):
		s.fresh()
		s.reset_limits()

	def person(self, label="drive", apps=("drive",)) -> tuple[Client, str]:
		address = s.make_user(label, apps=apps)
		client = Client()
		self.assertEqual(client.login(address, s.PASSWORD).status_code, 200)
		return client, address

	def root(self, client) -> str:
		return client.get("/drive/root").json()["id"]

	def folder(self, client, parent, name) -> str:
		r = client.post("/drive/folders", {"parent_id": parent, "name": name})
		self.assertEqual(r.status_code, 201, r.text)
		return r.json()["id"]

	def upload(self, client, parent, name, size=64 * KiB, seed=1, expect=201, data=None, **extra) -> dict:
		"""Ticket from Drive, bytes through tus; returns the resulting node (or the ticket answer)."""
		if data is not None:
			size = len(data)
		body = {
			"parent_id": parent,
			"name": name,
			"size": size,
			"content_type": "application/octet-stream",
			**extra,
		}
		if "parent_id" in extra and extra["parent_id"] is None:
			body.pop("parent_id")
		r = client.post("/drive/uploads", body)
		self.assertEqual(r.status_code, expect, r.text)
		if expect != 201:
			return r.json()
		ticket = r.json()
		s.SECRETS_SEEN.add(ticket["ticket"])
		created = requests.post(
			UPLOADS,
			headers={**TUS, "Upload-Length": str(size), "Cloudy-Upload-Ticket": ticket["ticket"]},
			timeout=30,
		)
		self.assertEqual(created.status_code, 201, created.text)
		token = created.headers["Cloudy-Upload-Token"]
		s.SECRETS_SEEN.add(token)
		done = requests.patch(
			UPLOADS + ticket["upload_id"],
			data=data if data is not None else stream(seed, size),
			headers={
				**TUS,
				"Cloudy-Upload-Token": token,
				"Content-Type": "application/offset+octet-stream",
				"Upload-Offset": "0",
			},
			timeout=120,
		)
		self.last_patch = done
		if done.status_code != 201:  # transfer answers the final PATCH with 201 and the reference
			return {"refused": done.status_code}
		result = client.get(f"/drive/uploads/{ticket['upload_id']}").json()
		self.assertEqual(result["state"], "committed")
		return result["node"]

	def fetch(self, client, node_id, **body) -> bytes:
		link = client.post(f"/drive/nodes/{node_id}/download", body)
		self.assertEqual(link.status_code, 200, link.text)
		s.SECRETS_SEEN.add(link.json()["url"].rsplit("/", 1)[-1])
		r = requests.get(s.EDGE + link.json()["url"], timeout=60)
		self.assertEqual(r.status_code, 200)
		return r.content

	def children(self, client, folder) -> dict:
		return {i["name"]: i for i in client.get(f"/drive/nodes/{folder}/children").json()["items"]}


class TestFoldersAndNames(Base):
	def test_names_are_unique_per_folder_and_validated(self):
		c, _ = self.person()
		root = self.root(c)
		self.assertEqual(c.get("/drive/root").json()["id"], root)  # one root, stable
		docs = self.folder(c, root, "Documents")
		clash = c.post("/drive/folders", {"parent_id": root, "name": "documents"})
		self.assertEqual(problem(clash)["code"], "name_conflict")
		self.assertEqual(clash.json()["suggested_name"], "documents (2)")
		self.assertEqual(clash.json()["existing_id"], docs)
		for bad in ("a/b", "..", " ", "x‮y"):
			self.assertEqual(
				problem(c.post("/drive/folders", {"parent_id": root, "name": bad}))["code"], "invalid_name"
			)
		# NFC: the decomposed form of "Café" is the same name.
		self.folder(c, root, "Café")
		self.assertEqual(
			problem(c.post("/drive/folders", {"parent_id": root, "name": "Café"}))["code"], "name_conflict"
		)
		# Idempotent create.
		a = c.post("/drive/folders", {"parent_id": root, "name": "Once", "client_op_id": "op-1"}).json()
		b = c.post("/drive/folders", {"parent_id": root, "name": "Once", "client_op_id": "op-1"})
		self.assertEqual((b.status_code, b.json()["id"]), (201, a["id"]))

	def test_rename_move_and_conditional_change(self):
		c, _ = self.person()
		root = self.root(c)
		a, b = self.folder(c, root, "A"), self.folder(c, root, "B")
		inner = self.folder(c, a, "Inner")
		v = c.get(f"/drive/nodes/{a}").json()["metadata_version"]
		self.assertEqual(c.call("PATCH", f"/drive/nodes/{a}", {"name": "A2", "version": v}).status_code, 200)
		self.assertEqual(
			problem(c.call("PATCH", f"/drive/nodes/{a}", {"name": "A3", "version": v}))["code"],
			"version_conflict",
		)
		self.assertEqual(
			problem(c.call("PATCH", f"/drive/nodes/{a}", {"parent_id": inner}))["code"], "move_into_itself"
		)
		self.assertEqual(c.call("PATCH", f"/drive/nodes/{a}", {"parent_id": b}).status_code, 200)
		crumbs = [x["name"] for x in c.get(f"/drive/nodes/{inner}").json()["breadcrumbs"]]
		self.assertEqual(crumbs, ["My Drive", "B", "A2", "Inner"])  # the subtree moved, ids unchanged
		self.assertEqual(
			problem(c.call("PATCH", f"/drive/nodes/{root}", {"name": "x"}))["code"], "root_immutable"
		)


class TestFiles(Base):
	def test_upload_download_range_and_versions(self):
		c, _ = self.person()
		root = self.root(c)
		size = 300 * KiB
		node = self.upload(c, root, "report.bin", size, seed=11)
		self.assertEqual((node["name"], node["size"], node["content_version"]), ("report.bin", size, 1))
		self.assertEqual(node["sha256"], digest(11, size))
		self.assertEqual(hashlib.sha256(self.fetch(c, node["id"])).hexdigest(), digest(11, size))
		link = c.post(f"/drive/nodes/{node['id']}/download", {}).json()["url"]
		part = requests.get(s.EDGE + link, headers={"Range": "bytes=100-199"}, timeout=30)
		self.assertEqual((part.status_code, len(part.content)), (206, 100))
		# Same name: the client must choose; "version" adds a version to the same id.
		self.assertEqual(self.upload(c, root, "REPORT.bin", 10, expect=409)["code"], "name_conflict")
		v2 = self.upload(c, root, "report.bin", 2 * KiB, seed=12, on_conflict="version")
		self.assertEqual((v2["id"], v2["content_version"]), (node["id"], 2))
		kept = self.upload(c, root, "report.bin", KiB, seed=13, on_conflict="rename")
		self.assertEqual(kept["name"], "report (2).bin")
		history = c.get(f"/drive/nodes/{node['id']}/versions").json()["versions"]
		self.assertEqual([v["number"] for v in history], [2, 1])
		old = self.fetch(c, node["id"], version_id=history[1]["id"])
		self.assertEqual(hashlib.sha256(old).hexdigest(), digest(11, size))
		restored = c.post(f"/drive/nodes/{node['id']}/versions/{history[1]['id']}/restore").json()
		self.assertEqual((restored["content_version"], restored["sha256"]), (3, digest(11, size)))
		# A conditional new version against a stale base is refused.
		stale = c.post(
			"/drive/uploads", {"node_id": node["id"], "base_version": 1, "name": "report.bin", "size": 5}
		)
		self.assertEqual(problem(stale)["code"], "version_conflict")

	def test_declared_duplicate_completes_without_bytes(self):
		c, _ = self.person()
		root = self.root(c)
		first = self.upload(c, root, "one.bin", 8 * KiB, seed=21, sha256=digest(21, 8 * KiB))
		again = c.post(
			"/drive/uploads",
			{"parent_id": root, "name": "two.bin", "size": 8 * KiB, "sha256": digest(21, 8 * KiB)},
		)
		self.assertEqual((again.status_code, again.json()["status"]), (200, "completed"))
		self.assertEqual(again.json()["node"]["sha256"], first["sha256"])

	def test_copy_shares_bytes(self):
		c, address = self.person()
		root = self.root(c)
		src = self.folder(c, root, "Src")
		self.upload(c, src, "a.bin", 4 * KiB, seed=31)
		copy = c.post(f"/drive/nodes/{src}/copy", {"parent_id": root})
		self.assertEqual((copy.status_code, copy.json()["name"]), (201, "Src (2)"))
		inside = self.children(c, copy.json()["id"])
		self.assertEqual(list(inside), ["a.bin"])
		s.fresh()
		counts = frappe.db.sql(
			"select ref_count from `tabCloudy Blob` where user = %s and sha256 = %s",
			(address, digest(31, 4 * KiB)),
		)
		self.assertEqual(counts[0][0], 2)  # one Blob, two references


def docx(text: str) -> bytes:
	"""A minimal, valid Word document."""
	import io
	import zipfile

	buf = io.BytesIO()
	with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
		z.writestr(
			"[Content_Types].xml",
			'<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
			'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
			'<Default Extension="xml" ContentType="application/xml"/>'
			'<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
		)
		z.writestr(
			"_rels/.rels",
			'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
			'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
		)
		z.writestr(
			"word/document.xml",
			'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
			f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>",
		)
	return buf.getvalue()


DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class TestOfficePreviews(Base):
	def wait_doc(self, client, node_id, timeout=150):
		deadline = time.monotonic() + timeout
		while (node := client.get(f"/drive/nodes/{node_id}").json())["doc_status"] == "pending":
			self.assertLess(time.monotonic(), deadline, "office rendition")
			time.sleep(2)
		return node

	def test_word_document_gets_a_pdf_rendition(self):
		c, _ = self.person()
		root = self.root(c)
		node = self.upload(c, root, "Minutes.docx", data=docx("Cloudy office preview"), content_type=DOCX)
		self.assertEqual(node["doc_status"], "pending")
		done = self.wait_doc(c, node["id"])
		self.assertEqual(done["doc_status"], "ready", done)
		r = requests.get(s.EDGE + done["doc"], timeout=30)
		self.assertEqual((r.status_code, r.headers["Content-Type"]), (200, "application/pdf"))
		self.assertTrue(r.content.startswith(b"%PDF-"))
		self.assertIn("sandbox", r.headers.get("Content-Security-Policy", ""))
		# A ZIP that only claims to be a Word document never reaches LibreOffice.
		fake = self.upload(c, root, "Fake.docx", data=b"PK\x03\x04" + b"\x00" * 64, content_type=DOCX)
		self.assertEqual(self.wait_doc(c, fake["id"])["doc_status"], "failed")


class TestShareLinks(Base):
	def test_folder_link_scope_password_view_only_revocation_and_expiry(self):
		owner, _ = self.person("linkowner")
		root = self.root(owner)
		folder = self.folder(owner, root, "Holiday")
		sub = self.folder(owner, folder, "Day 1")
		a = self.upload(owner, folder, "a.bin", 2 * KiB, seed=31)
		b = self.upload(owner, sub, "b.bin", 3 * KiB, seed=32)
		outside = self.upload(owner, root, "private.bin", KiB, seed=33)
		link = owner.post("/links", {"target_type": "drive_node", "target_id": folder}).json()
		self.assertTrue(link["url"].startswith("/s/"))
		token = link["url"][3:]
		s.SECRETS_SEEN.add(token)
		visitor = Client()  # no account
		info = visitor.get(f"/public/links/{token}").json()
		self.assertEqual(
			(info["title"], info["target_type"], info["allow_download"]), ("Holiday", "drive_node", True)
		)
		self.assertNotIn(
			owner_email := frappe.db.get_value("Drive Node", folder, "owner_user"), json.dumps(info)
		)
		top = visitor.get(f"/public/links/{token}/content").json()
		self.assertEqual(sorted(i["name"] for i in top["items"]), ["Day 1", "a.bin"])
		self.assertNotIn(owner_email, json.dumps(top))
		inner = visitor.get(f"/public/links/{token}/content?folder={sub}").json()
		self.assertEqual([i["name"] for i in inner["items"]], ["b.bin"])
		self.assertEqual([c["name"] for c in inner["breadcrumbs"]], ["Holiday", "Day 1"])
		self.assertEqual(
			problem(visitor.get(f"/public/links/{token}/content?folder={root}"))["code"], "not_found"
		)
		# Downloads: inside the link only, through transfer, re-checked on every request.
		url = visitor.post(f"/public/links/{token}/download", {"item_id": b["id"]}).json()["url"]
		s.SECRETS_SEEN.add(url.rsplit("/", 1)[-1])
		got = requests.get(s.EDGE + url, timeout=30)
		self.assertEqual(hashlib.sha256(got.content).hexdigest(), digest(32, 3 * KiB))
		self.assertEqual(
			problem(visitor.post(f"/public/links/{token}/download", {"item_id": outside["id"]}))["code"],
			"not_found",
		)
		# Revoking ends the link and every URL issued through it.
		self.assertEqual(owner.post(f"/links/{link['id']}/revoke").status_code, 204)
		self.assertEqual(problem(visitor.get(f"/public/links/{token}"))["code"], "link_unavailable")
		time.sleep(6)  # transfer caches an authorisation for 5 s
		self.assertEqual(requests.get(s.EDGE + url, timeout=30).status_code, 403)

		# Password and view-only.
		locked = owner.post(
			"/links",
			{
				"target_type": "drive_node",
				"target_id": a["id"],
				"password": "sesame-42",
				"allow_download": False,
			},
		).json()
		t2 = locked["url"][3:]
		s.SECRETS_SEEN.add(t2)
		r = visitor.get(f"/public/links/{t2}")
		self.assertEqual((r.status_code, r.json()), (401, {"password_required": True}))
		self.assertEqual(
			problem(visitor.post(f"/public/links/{t2}/unlock", {"password": "wrong"}))["code"],
			"wrong_password",
		)
		grant = visitor.post(f"/public/links/{t2}/unlock", {"password": "sesame-42"}).json()["grant"]
		s.SECRETS_SEEN.add(grant)
		h = {"X-Cloudy-Link-Grant": grant}
		self.assertEqual(visitor.get(f"/public/links/{t2}", headers=h).json()["title"], "a.bin")
		self.assertEqual(
			visitor.get(f"/public/links/{t2}/content", headers=h).json()["item"]["name"], "a.bin"
		)
		self.assertEqual(
			problem(visitor.post(f"/public/links/{t2}/download", {}, headers=h))["code"],
			"download_not_allowed",
		)
		self.assertEqual(
			problem(
				visitor.get(f"/public/links/{t2}/content", headers={"X-Cloudy-Link-Grant": grant[:-2] + "00"})
			)["code"],
			"password_required",
		)

		# Expiry; nobody else's items; the server-wide switch.
		soon = owner.post(
			"/links",
			{
				"target_type": "drive_node",
				"target_id": a["id"],
				"expires_at": (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=3)).isoformat(),
			},
		).json()
		s.SECRETS_SEEN.add(soon["url"][3:])
		time.sleep(4)
		self.assertEqual(problem(visitor.get(f"/public/links/{soon['url'][3:]}"))["code"], "link_unavailable")
		stranger, _ = self.person("linkstranger")
		self.assertEqual(
			problem(stranger.post("/links", {"target_type": "drive_node", "target_id": a["id"]}))["code"],
			"not_found",
		)
		mine = [
			x["status"]
			for x in owner.get(f"/links?target_type=drive_node&target_id={a['id']}").json()["links"]
		]
		self.assertEqual(sorted(mine), ["active", "expired"])
		s.set_settings(share_links_enabled=0)
		try:
			self.assertEqual(
				problem(owner.post("/links", {"target_type": "drive_node", "target_id": a["id"]}))["code"],
				"share_links_disabled",
			)
			self.assertEqual(problem(visitor.get(f"/public/links/{t2}"))["code"], "link_unavailable")
		finally:
			s.set_settings(share_links_enabled=1)
		s.fresh()
		self.assertTrue(frappe.db.exists("Cloudy Audit Event", {"event": "share_link.password_failed"}))


class TestArchives(Base):
	"""ZIP downloads: folders keep their structure, only readable current files, shared folders and
	share links included, the link re-checked by transfer."""

	def unzip(self, url: str) -> tuple[dict[str, str], requests.Response]:
		import io
		import zipfile

		s.SECRETS_SEEN.add(url.rsplit("/", 1)[-1])
		r = requests.get(s.EDGE + url, timeout=60)
		self.assertEqual(r.status_code, 200, r.text[:300])
		with zipfile.ZipFile(io.BytesIO(r.content)) as z:
			self.assertIsNone(z.testzip())
			return {i.filename: hashlib.sha256(z.read(i)).hexdigest() for i in z.infolist()}, r

	def test_folder_selection_shared_and_link_archives(self):
		owner, _ = self.person("zipowner")
		guest, guest_address = self.person("zipguest")
		stranger, _ = self.person("zipstranger")
		root = self.root(owner)
		folder = self.folder(owner, root, "Holiday")
		sub = self.folder(owner, folder, "Day 1")
		empty = self.folder(owner, root, "Empty")
		self.upload(owner, folder, "a.bin", 2 * KiB, seed=81)
		self.upload(owner, sub, "b.bin", 3 * KiB, seed=82)
		c = self.upload(owner, root, "c.bin", KiB, seed=83)
		gone = self.upload(owner, folder, "gone.bin", KiB, seed=84)
		self.assertEqual(owner.post(f"/drive/nodes/{gone['id']}/trash").status_code, 200)

		r = owner.post("/drive/archive", {"ids": [folder, c["id"]]})
		self.assertEqual(r.status_code, 200, r.text)
		self.assertEqual(r.json()["count"], 3)
		files, _ = self.unzip(r.json()["url"])
		self.assertEqual(
			files,
			{
				"Holiday/a.bin": digest(81, 2 * KiB),
				"Holiday/Day 1/b.bin": digest(82, 3 * KiB),
				"c.bin": digest(83, KiB),
			},
		)
		_, resp = self.unzip(owner.post("/drive/archive", {"ids": [folder]}).json()["url"])
		self.assertIn("filename=Holiday.zip", resp.headers["Content-Disposition"])
		self.assertEqual(problem(owner.post("/drive/archive", {"ids": [empty]}))["code"], "archive_empty")

		# Someone the folder is shared with may download it; nobody else learns it exists.
		owner.post(f"/drive/nodes/{folder}/grants", {"email": guest_address, "role": "viewer"})
		files, _ = self.unzip(guest.post("/drive/archive", {"ids": [folder]}).json()["url"])
		self.assertEqual(sorted(files), ["Holiday/Day 1/b.bin", "Holiday/a.bin"])
		self.assertEqual(problem(stranger.post("/drive/archive", {"ids": [folder]}))["code"], "not_found")

		# Through a share link: the folder or one of its folders, never outside it; revocation ends it.
		link = owner.post("/links", {"target_type": "drive_node", "target_id": folder}).json()
		token = link["url"][3:]
		s.SECRETS_SEEN.add(token)
		visitor = Client()
		url = visitor.post(f"/public/links/{token}/archive", {}).json()["url"]
		files, _ = self.unzip(url)
		self.assertEqual(sorted(files), ["Holiday/Day 1/b.bin", "Holiday/a.bin"])
		inner, _ = self.unzip(visitor.post(f"/public/links/{token}/archive", {"folder": sub}).json()["url"])
		self.assertEqual(sorted(inner), ["Day 1/b.bin"])
		self.assertEqual(
			problem(visitor.post(f"/public/links/{token}/archive", {"folder": root}))["code"], "not_found"
		)
		owner.call("PATCH", f"/links/{link['id']}", {"allow_download": False})
		self.assertEqual(
			problem(visitor.post(f"/public/links/{token}/archive", {}))["code"], "download_not_allowed"
		)
		self.assertEqual(owner.post(f"/links/{link['id']}/revoke").status_code, 204)
		self.assertEqual(requests.get(s.EDGE + url, timeout=30).status_code, 403)  # checked at every start


class TestTrash(Base):
	def test_trash_groups_and_restore(self):
		c, _ = self.person()
		root = self.root(c)
		parent = self.folder(c, root, "Parent")
		child = self.folder(c, parent, "Child")
		alone = self.folder(c, parent, "Alone")
		self.assertEqual(c.post(f"/drive/nodes/{alone}/trash").status_code, 200)  # trashed separately
		self.assertEqual(c.post(f"/drive/nodes/{parent}/trash").status_code, 200)
		self.assertNotIn("Parent", self.children(c, root))
		trash = [i["name"] for i in c.get("/drive/trash").json()["items"]]
		self.assertEqual(sorted(trash), ["Alone", "Parent"])
		self.assertEqual(c.post(f"/drive/nodes/{parent}/restore").status_code, 200)
		self.assertEqual(sorted(self.children(c, parent)), ["Child"])  # Alone stays in the trash
		self.assertTrue(c.get(f"/drive/nodes/{child}").json()["breadcrumbs"])

	def test_restore_into_a_trashed_folder_goes_to_recovered_items(self):
		c, _ = self.person()
		root = self.root(c)
		outer = self.folder(c, root, "Outer")
		inner = self.folder(c, outer, "Inner")
		c.post(f"/drive/nodes/{inner}/trash")
		c.post(f"/drive/nodes/{outer}/trash")
		restored = c.post(f"/drive/nodes/{inner}/restore").json()
		crumbs = [x["name"] for x in c.get(f"/drive/nodes/{restored['id']}").json()["breadcrumbs"]]
		self.assertEqual(crumbs, ["My Drive", "Recovered items", "Inner"])  # DS-1: Outer is not recreated

	def test_upload_into_a_folder_trashed_meanwhile_is_kept(self):
		c, _ = self.person()
		root = self.root(c)
		target = self.folder(c, root, "Target")
		ticket = c.post("/drive/uploads", {"parent_id": target, "name": "late.bin", "size": 1024}).json()
		s.SECRETS_SEEN.add(ticket["ticket"])
		c.post(f"/drive/nodes/{target}/trash")
		created = requests.post(
			UPLOADS,
			headers={**TUS, "Upload-Length": "1024", "Cloudy-Upload-Ticket": ticket["ticket"]},
			timeout=30,
		)
		token = created.headers["Cloudy-Upload-Token"]
		s.SECRETS_SEEN.add(token)
		done = requests.patch(
			UPLOADS + ticket["upload_id"],
			data=stream(41, 1024),
			headers={
				**TUS,
				"Cloudy-Upload-Token": token,
				"Content-Type": "application/offset+octet-stream",
				"Upload-Offset": "0",
			},
			timeout=60,
		)
		self.assertEqual(done.status_code, 201)
		node = c.get(f"/drive/uploads/{ticket['upload_id']}").json()["node"]
		crumbs = [x["name"] for x in c.get(f"/drive/nodes/{node['id']}").json()["breadcrumbs"]]
		self.assertEqual(crumbs, ["My Drive", "Recovered items", "late.bin"])

	def test_delete_forever_releases_storage(self):
		c, address = self.person()
		root = self.root(c)
		node = self.upload(c, root, "gone.bin", 2 * KiB, seed=51)
		self.assertEqual(problem(c.call("DELETE", f"/drive/nodes/{node['id']}"))["code"], "not_in_trash")
		c.post(f"/drive/nodes/{node['id']}/trash")
		self.assertEqual(c.call("DELETE", f"/drive/nodes/{node['id']}").status_code, 204)
		self.assertEqual(c.get(f"/drive/nodes/{node['id']}").status_code, 404)
		s.fresh()
		state = frappe.db.get_value("Cloudy Blob", {"user": address, "sha256": digest(51, 2 * KiB)}, "state")
		self.assertEqual(state, "releasing", "deleted for good frees the space at once (D-150)")


class TestSharing(Base):
	def test_viewer_editor_and_revocation(self):
		owner, owner_address = self.person("owner")
		guest, guest_address = self.person("guest")
		stranger, _ = self.person("stranger")
		root = self.root(owner)
		shared = self.folder(owner, root, "Shared")
		private = self.folder(owner, root, "Private")
		f = self.upload(owner, shared, "plan.bin", 4 * KiB, seed=61)
		# Unknown address and an account without Drive get the same answer.
		nodrive = s.make_user("nodrive", apps=("lens",))
		for email in (s.email("nobody"), nodrive):
			r = owner.post(f"/drive/nodes/{shared}/grants", {"email": email, "role": "viewer"})
			self.assertEqual(problem(r)["code"], "recipient_not_found")
		grants = owner.post(
			f"/drive/nodes/{shared}/grants", {"email": guest_address, "role": "viewer"}
		).json()["grants"]
		self.assertEqual([(g["email"], g["role"]) for g in grants], [(guest_address, "viewer")])
		self.assertEqual([i["id"] for i in guest.get("/drive/shared").json()["items"]], [shared])
		# The top of the share is marked for the guest; what it holds and the owner's own view are not.
		self.assertTrue(guest.get(f"/drive/nodes/{shared}").json()["shared_root"])
		self.assertFalse(guest.get(f"/drive/nodes/{f['id']}").json()["shared_root"])
		self.assertFalse(owner.get(f"/drive/nodes/{shared}").json()["shared_root"])
		self.assertEqual(hashlib.sha256(self.fetch(guest, f["id"])).hexdigest(), digest(61, 4 * KiB))
		self.assertEqual(guest.get(f"/drive/nodes/{private}").status_code, 404)
		self.assertEqual(stranger.get(f"/drive/nodes/{shared}").status_code, 404)
		self.assertEqual(stranger.get("/drive/search?q=plan").json()["items"], [])
		self.assertEqual(
			problem(guest.call("PATCH", f"/drive/nodes/{f['id']}", {"name": "x.bin"}))["code"],
			"drive_forbidden",
		)
		self.assertEqual(
			problem(guest.post("/drive/uploads", {"parent_id": shared, "name": "n", "size": 1}))["code"],
			"drive_forbidden",
		)
		self.assertEqual(guest.get(f"/drive/nodes/{shared}/grants").status_code, 403)
		# Editor: uploads land in the owner's space; the owner can read them (the guest's reference).
		owner.post(f"/drive/nodes/{shared}/grants", {"email": guest_address, "role": "editor"})
		added = self.upload(guest, shared, "from-guest.bin", 3 * KiB, seed=62)
		self.assertEqual(added["owner"]["email"], owner_address)
		self.assertEqual(hashlib.sha256(self.fetch(owner, added["id"])).hexdigest(), digest(62, 3 * KiB))
		self.assertEqual(guest.post(f"/drive/nodes/{added['id']}/trash").status_code, 200)
		self.assertEqual(
			problem(guest.call("DELETE", f"/drive/nodes/{added['id']}"))["code"], "drive_forbidden"
		)
		# Revoked: nothing is visible and no new link is issued.
		grant = owner.get(f"/drive/nodes/{shared}/grants").json()["grants"][0]["id"]
		self.assertEqual(owner.call("DELETE", f"/drive/nodes/{shared}/grants/{grant}").json()["grants"], [])
		self.assertEqual(guest.get(f"/drive/nodes/{shared}").status_code, 404)
		self.assertEqual(guest.post(f"/drive/nodes/{f['id']}/download", {}).status_code, 404)
		s.fresh()
		self.assertTrue(
			frappe.db.exists("Cloudy Audit Event", {"event": "drive.shared_download", "actor": guest_address})
		)

	def test_access_lost_during_an_upload_refuses_the_commit(self):
		owner, _ = self.person("owner2")
		guest, guest_address = self.person("guest2")
		shared = self.folder(owner, self.root(owner), "Box")
		owner.post(f"/drive/nodes/{shared}/grants", {"email": guest_address, "role": "editor"})
		ticket = guest.post("/drive/uploads", {"parent_id": shared, "name": "x.bin", "size": 2048}).json()
		s.SECRETS_SEEN.add(ticket["ticket"])
		grant = owner.get(f"/drive/nodes/{shared}/grants").json()["grants"][0]["id"]
		owner.call("DELETE", f"/drive/nodes/{shared}/grants/{grant}")
		created = requests.post(
			UPLOADS,
			headers={**TUS, "Upload-Length": "2048", "Cloudy-Upload-Ticket": ticket["ticket"]},
			timeout=30,
		)
		token = created.headers["Cloudy-Upload-Token"]
		s.SECRETS_SEEN.add(token)
		done = requests.patch(
			UPLOADS + ticket["upload_id"],
			data=stream(71, 2048),
			headers={
				**TUS,
				"Cloudy-Upload-Token": token,
				"Content-Type": "application/offset+octet-stream",
				"Upload-Offset": "0",
			},
			timeout=60,
		)
		self.assertEqual(done.status_code, 403)  # DS-3: re-authorised at commit
		self.assertEqual(self.children(owner, shared), {})


class TestCollectionsAndJournal(Base):
	def test_favorites_recent_search_usage(self):
		c, _ = self.person()
		root = self.root(c)
		f = self.upload(c, root, "Holiday plan.bin", 2 * KiB, seed=81)
		self.assertEqual(c.call("PUT", f"/drive/nodes/{f['id']}/favorite").status_code, 204)
		self.assertEqual([i["id"] for i in c.get("/drive/favorites").json()["items"]], [f["id"]])
		self.assertTrue(self.children(c, root)["Holiday plan.bin"]["favorite"])
		c.call("DELETE", f"/drive/nodes/{f['id']}/favorite")
		self.assertEqual(c.get("/drive/favorites").json()["items"], [])
		self.assertEqual([i["id"] for i in c.get("/drive/recent").json()["items"]], [f["id"]])
		self.assertEqual([i["id"] for i in c.get("/drive/search?q=HOLIDAY").json()["items"]], [f["id"]])
		self.assertEqual(c.get("/drive/search?q=100%25").json()["items"], [])  # wildcards are literal
		usage = c.get("/drive/usage").json()
		self.assertEqual((usage["files"], usage["files_bytes"]), (1, 2 * KiB))

	def test_change_journal(self):
		c, _address = self.person()
		root = self.root(c)
		start = c.get("/drive/changes/latest").json()["cursor"]
		folder = self.folder(c, root, "Synced")
		c.call("PATCH", f"/drive/nodes/{folder}", {"name": "Synced2"})
		c.post(f"/drive/nodes/{folder}/trash")
		page = c.get(f"/drive/changes?cursor={start}").json()
		ops = [(x["op"], x["id"]) for x in page["changes"]]
		self.assertEqual(ops, [("delete", folder)] * 3)  # every entry reflects the current state: trashed
		self.assertFalse(page["has_more"])
		self.assertEqual(c.get(f"/drive/changes?cursor={page['cursor']}").json()["changes"], [])
		c.post(f"/drive/nodes/{folder}/restore")
		again = c.get(f"/drive/changes?cursor={page['cursor']}").json()["changes"]
		self.assertEqual([(x["op"], x["node"]["name"]) for x in again], [("subtree_moved", "Synced2")])
		# Another account's journal is separate.
		other, _ = self.person("other")
		self.assertEqual(other.get(f"/drive/changes?cursor={start}").json()["changes"], [])
		# Expired cursor (DS-7).
		s.fresh()
		frappe.db.set_default("cloudy_drive_journal_floor", str(page["cursor"]))
		frappe.db.commit()
		try:
			self.assertEqual(problem(c.get(f"/drive/changes?cursor={start}"))["code"], "cursor_expired")
		finally:
			frappe.db.set_default("cloudy_drive_journal_floor", "0")
			frappe.db.commit()
		time.sleep(0)


class TestOriginalTimesAndRoot(Base):
	"""D-176: the file's own times, kept apart from Cloudy's, and exactly one My Drive per account."""

	def test_client_times_are_kept_shown_sorted_and_copied(self):
		c, _ = self.person("times")
		root = self.root(c)
		folder = self.folder(c, root, "Times")
		old = self.upload(
			c,
			folder,
			"old.bin",
			2 * KiB,
			seed=41,
			modified_at="2014-03-09T10:15:00+01:00",
			created_at="2014-03-01T08:00:00+01:00",
			source={"v": 1, "kind": "sync", "client": "ios-files"},
		)
		new = self.upload(c, folder, "new.bin", 2 * KiB, seed=42, modified_at="2025-07-01T12:00:00Z")
		self.assertTrue(old["file_modified_at"].startswith("2014-03-09"))
		self.assertTrue(old["file_created_at"].startswith("2014-03-01"))
		self.assertEqual(old["source_kind"], "sync")
		self.assertNotEqual(old["updated_at"][:4], "2014")  # Cloudy's own time stays separate
		order = c.get(f"/drive/nodes/{folder}/children?sort=modified").json()["items"]
		self.assertEqual([i["name"] for i in order], ["old.bin", "new.bin"])
		# A copy keeps the file's own times.
		copy = c.post(f"/drive/nodes/{old['id']}/copy", {"parent_id": root}).json()
		self.assertTrue(copy["file_modified_at"].startswith("2014-03-09"))
		# A new version without a time was modified now; the creation time stays.
		again = self.upload(c, None, "old.bin", 2 * KiB, seed=43, node_id=old["id"], parent_id=None)
		self.assertFalse(again["file_modified_at"].startswith("2014"))
		self.assertTrue(again["file_created_at"].startswith("2014-03-01"))
		self.assertTrue(new["file_modified_at"].startswith("2025-07-01"))

	def test_implausible_times_are_ignored_and_bad_input_refused(self):
		c, _ = self.person("badtimes")
		root = self.root(c)
		future = self.upload(c, root, "future.bin", KiB, seed=44, modified_at="2999-01-01T00:00:00Z")
		self.assertFalse(future["file_modified_at"].startswith("2999"))
		r = c.post(
			"/drive/uploads",
			{"parent_id": root, "name": "x.bin", "size": 1, "source": {"v": 1, "kind": "teleport"}},
		)
		self.assertEqual(r.status_code, 400)

	def test_one_root_per_account_even_when_requested_together(self):
		import threading

		address = s.make_user("rootrace", apps=("drive",))
		clients = []
		for _ in range(4):
			client = Client()
			self.assertEqual(client.login(address, s.PASSWORD).status_code, 200)
			clients.append(client)
		ids, barrier = [], threading.Barrier(len(clients))

		def ask(client):
			barrier.wait()
			ids.append(client.get("/drive/root").json()["id"])

		threads = [threading.Thread(target=ask, args=(client,)) for client in clients]
		for t in threads:
			t.start()
		for t in threads:
			t.join()
		self.assertEqual(len(set(ids)), 1)
		s.fresh()
		self.assertEqual(frappe.db.count("Drive Node", {"owner_user": address, "is_root": 1}), 1)
		self.assertTrue(
			frappe.db.sql("show index from `tabDrive Node` where Key_name = 'drive_node_one_root'")
		)

	def test_backfill_sets_times_only_for_unchanged_migrated_files(self):
		import os
		import tempfile

		from cloudy_drive import backfill, integrity

		c, address = self.person("backfill")
		root = self.root(c)
		same = self.upload(c, root, "same.bin", 2 * KiB, seed=51)
		edited = self.upload(c, root, "edited.bin", 2 * KiB, seed=52)
		lines = [
			{
				"node_id": same["id"],
				"sha256": same["sha256"],
				"size": same["size"],
				"modified_at": "2011-05-04T09:00:00Z",
			},
			# The manifest's content differs from what the file holds now: left alone.
			{
				"node_id": edited["id"],
				"sha256": "0" * 64,
				"size": edited["size"],
				"modified_at": "2011-05-04T09:00:00Z",
			},
			{
				"node_id": "00000000-0000-7000-8000-000000000000",
				"sha256": "1" * 64,
				"size": 1,
				"modified_at": "2011-01-01",
			},
		]
		fd, path = tempfile.mkstemp(suffix=".jsonl")
		try:
			with os.fdopen(fd, "w") as f:
				f.write("\n".join(json.dumps(x) for x in lines))
			s.fresh()
			# Files migrated before D-176 have no original time: make "same" look like one of them.
			frappe.db.set_value("Drive Node", same["id"], "file_modified_at", None, update_modified=False)
			frappe.db.commit()
			plan = backfill.run(path, address)
			self.assertEqual(
				(plan["counts"]["ok"], plan["counts"]["content_changed"], plan["counts"]["missing"]),
				(1, 1, 1),
			)
			s.fresh()
			self.assertIsNone(frappe.db.get_value("Drive Node", same["id"], "file_modified_at"))  # plan only
			before = integrity.snapshot(address)
			done = backfill.run(path, address, apply=True)
			self.assertEqual(done["counts"]["ok"], 1)
			s.fresh()
			self.assertEqual(integrity.compare(before, integrity.snapshot(address)), [])  # only times changed
			view = c.get(f"/drive/nodes/{same['id']}").json()
			self.assertTrue(view["file_modified_at"].startswith("2011-05-04"))
			self.assertGreater(view["metadata_version"], same["metadata_version"])
			self.assertFalse(
				c.get(f"/drive/nodes/{edited['id']}").json()["file_modified_at"].startswith("2011")
			)
			s.fresh()
			self.assertEqual(backfill.run(path, address)["counts"]["already_set"], 1)  # idempotent
			self.assertEqual(backfill.run(path, "someone-else@cloudy-test.example")["counts"]["not_owner"], 2)
		finally:
			os.unlink(path)

	def test_duplicate_root_repair_removes_only_an_empty_extra_root(self):
		import uuid

		from cloudy_drive import integrity, roots

		c, address = self.person("duproot")
		root = self.root(c)
		self.folder(c, root, "Kept")
		s.fresh()
		frappe.db.sql_ddl("alter table `tabDrive Node` drop index `drive_node_one_root`")
		try:
			older = str(uuid.uuid7())
			frappe.db.sql(
				"""insert into `tabDrive Node` (name, owner_user, kind, title, name_key, path, is_root, content_version,
				metadata_version, created_by_user, updated_by_user, updated_at, creation, modified, docstatus, idx)
				values (%s, %s, 'folder', 'My Drive', 'my drive', %s, 1, 0, 1, %s, %s, now(), '2026-12-12 10:00:00',
				now(), 0, 0)""",
				(older, address, f"/{older}/", address, address),
			)
			frappe.db.commit()
			self.assertEqual(c.get("/drive/root").json()["id"], root)  # the root in use stays in use
			before = integrity.snapshot(address)
			self.assertEqual((before["roots"]["count"], before["roots"]["empty"]), (2, 1))
			plan = [r for r in roots.repair() if r["owner"] == address]
			self.assertEqual([(r["root"], r["keep"], r["removable"]) for r in plan], [(older, root, True)])
			done = [r for r in roots.repair(apply=True) if r["owner"] == address]
			self.assertTrue(done[0]["removed"])
			s.fresh()
			self.assertEqual(frappe.db.count("Drive Node", {"owner_user": address, "is_root": 1}), 1)
			after = integrity.snapshot(address)
			self.assertEqual(integrity.compare(before, after), [])
			self.assertEqual((after["roots"]["count"], after["roots"]["empty"]), (1, 0))
			self.assertIn("Kept", self.children(c, root))
		finally:
			s.fresh()
			roots.ensure_index()
			frappe.db.commit()
		self.assertTrue(
			frappe.db.sql("show index from `tabDrive Node` where Key_name = 'drive_node_one_root'")
		)


def text_pdf(lines: list[tuple[int, str]]) -> bytes:
	"""A one-page PDF with a text layer (Helvetica, one line per entry: size, text), like an OCR'd scan."""
	ops, y = [], 780
	for size, text in lines:
		safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
		ops.append(f"BT /F1 {size} Tf 60 {y} Td ({safe}) Tj ET")
		y -= size + 10
	stream = "\n".join(ops).encode("latin-1")
	objects = [
		b"<< /Type /Catalog /Pages 2 0 R >>",
		b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
		b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
		b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
		b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
	]
	out, offsets = bytearray(b"%PDF-1.4\n"), []
	for number, body in enumerate(objects, 1):
		offsets.append(len(out))
		out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
	xref = len(out)
	out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
	out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
	out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
	return bytes(out)


class TestScanNames(Base):
	"""D-174, D-182: a scanned PDF is read by the office worker (poppler) and gets a name suggestion."""

	SCAN: typing.ClassVar[dict] = {"v": 1, "kind": "scan", "client": "ios", "pages": 1, "ocr": "on-device"}

	def wait_suggestion(self, client, node_id, timeout=120):
		deadline = time.monotonic() + timeout
		while time.monotonic() < deadline:
			for item in client.get("/drive/scan-names").json()["suggestions"]:
				if item["id"] == node_id:
					return item
			time.sleep(2)
		self.fail("no name suggestion")

	def test_a_scanned_invoice_is_named_from_its_content_with_undo(self):
		c, _ = self.person()
		root = self.root(c)
		self.assertEqual(c.get("/drive/scan-naming").json()["mode"], "suggest")
		pdf = text_pdf(
			[
				(20, "FACTURE"),
				(10, "Swisscom (Suisse) SA"),
				(10, "Date de facture: 05.12.2026"),
				(10, "Total a payer CHF 79.00"),
				(10, "IBAN CH93 0076 2011 6238 5295 7"),
			]
		)
		node = self.upload(
			c,
			root,
			"Scan 2026-12-18 14-05-00.pdf",
			data=pdf,
			content_type="application/pdf",
			source=self.SCAN,
		)
		item = self.wait_suggestion(c, node["id"])
		self.assertEqual(item["type"], "invoice")
		self.assertIn("Swisscom", item["suggestion"])
		self.assertTrue(item["suggestion"].endswith(".pdf"))
		self.assertEqual(c.get(f"/drive/nodes/{node['id']}").json()["name"], "Scan 2026-12-18 14-05-00.pdf")
		applied = c.post(f"/drive/scan-names/{node['id']}/apply", {})
		self.assertEqual(applied.status_code, 200, applied.text)
		self.assertEqual(applied.json()["node"]["name"], item["suggestion"])
		undone = c.post(f"/drive/scan-names/{node['id']}/undo", {})
		self.assertEqual(undone.json()["node"]["name"], "Scan 2026-12-18 14-05-00.pdf")
		self.assertEqual(c.post(f"/drive/scan-names/{node['id']}/dismiss", {}).status_code, 200)
		self.assertEqual(c.get("/drive/scan-names").json()["suggestions"], [])
		# An ordinary PDF upload is never read; someone else cannot act on the suggestion.
		other, _ = self.person("intruder")
		self.assertEqual(other.post(f"/drive/scan-names/{node['id']}/apply", {}).status_code, 404)
		plain = self.upload(c, root, "Report.pdf", data=pdf, content_type="application/pdf")
		self.assertEqual(c.post(f"/drive/scan-names/{plain['id']}/apply", {}).status_code, 404)
		saved = c.call("PUT", "/drive/scan-naming", {"mode": "off", "known_people": ["Léa Modèle"]}).json()
		self.assertEqual((saved["mode"], saved["known_people"]), ("off", ["Léa Modèle"]))
