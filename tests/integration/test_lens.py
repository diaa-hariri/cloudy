"""Lens end to end through the edge, the transfer service and the cloudy-media worker (synthetic data).

The fixtures (JPEG with EXIF, a re-encoded copy, a PNG without metadata, an MP4, a corrupt "JPEG") are
made by `cloudy.sh lens-check` with the media image's own tools, so nothing binary is committed.
Covers: uploads and exact duplicates, background processing (thumbnails, previews, capture time,
orientation, camera, location, video poster and duration), failure handling, timeline and views,
favorites, archive, trash, delete forever, albums, duplicate review, stacks, isolation and revocation.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import os
import time
import unittest
from urllib.parse import quote

import frappe
import requests
from test_transfer import TUS, UPLOADS, collect_test_objects

import support as s
from support import Client, problem

FIXTURES = os.environ.get("LENS_FIXTURES", "/tmp/lens-fixtures")
PROCESS_TIMEOUT = 90


def setUpModule():
	if not os.path.isfile(os.path.join(FIXTURES, "photo.jpg")):
		raise unittest.SkipTest("fixtures missing (run through ./cloudy.sh lens-check)")
	s.connect()


def tearDownModule():
	collect_test_objects()
	s.write_secrets_for_log_scan()
	s.cleanup()
	frappe.destroy()


def fixture(name: str) -> bytes:
	with open(os.path.join(FIXTURES, name), "rb") as f:
		return f.read()


def iso(value: str) -> dt.datetime:
	return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


class Base(unittest.TestCase):
	def setUp(self):
		s.fresh()
		s.reset_limits()

	def person(self, label="lens", apps=("lens",)) -> tuple[Client, str]:
		address = s.make_user(label, apps=apps)
		client = Client()
		self.assertEqual(client.login(address, s.PASSWORD).status_code, 200)
		return client, address

	def upload(
		self, client, name, content_type, data: bytes, with_sha=True, expect=(200, 201), **extra
	) -> dict:
		"""Ticket from Lens, bytes through tus; returns {"status", "asset", "duplicate"}."""
		body = {"filename": name, "size": len(data), "content_type": content_type, **extra}
		if with_sha:
			body["sha256"] = hashlib.sha256(data).hexdigest()
		r = client.post("/lens/uploads", body)
		self.assertIn(r.status_code, expect, r.text)
		answer = r.json()
		if r.status_code != 201:
			return answer
		s.SECRETS_SEEN.add(answer["ticket"])
		created = requests.post(
			UPLOADS,
			headers={**TUS, "Upload-Length": str(len(data)), "Cloudy-Upload-Ticket": answer["ticket"]},
			timeout=30,
		)
		self.assertEqual(created.status_code, 201, created.text)
		token = created.headers["Cloudy-Upload-Token"]
		s.SECRETS_SEEN.add(token)
		done = requests.patch(
			UPLOADS + answer["upload_id"],
			data=data,
			headers={
				**TUS,
				"Cloudy-Upload-Token": token,
				"Content-Type": "application/offset+octet-stream",
				"Upload-Offset": "0",
			},
			timeout=120,
		)
		self.assertIn(done.status_code, (201, 204), done.text)
		result = client.get(f"/lens/uploads/{answer['upload_id']}").json()
		self.assertEqual(result["state"], "committed", result)
		return {"status": "duplicate" if result["duplicate"] else "completed", "asset": result["asset"]}

	def processed(self, client, asset_id: str, want="ready") -> dict:
		"""Wait for the media worker (one job at a time, polls every few seconds)."""
		deadline = time.monotonic() + PROCESS_TIMEOUT
		while time.monotonic() < deadline:
			a = client.get(f"/lens/assets/{asset_id}").json()
			if a["processing"] in ("ready", "failed"):
				self.assertEqual(a["processing"], want, a)
				return a
			time.sleep(1)
		self.fail(f"asset {asset_id} not processed within {PROCESS_TIMEOUT}s")

	def ids(self, client, month: str, view="timeline", album=None) -> list[str]:
		q = f"?view={view}" + (f"&album={album}" if album else "")
		r = client.get(f"/lens/timeline/{month}{q}")
		self.assertEqual(r.status_code, 200, r.text)
		return [a["id"] for a in r.json()["items"]]


class TestLibrary(Base):
	"""One library, built up step by step (processing is the slow part, so the steps share it)."""

	def test_library(self):
		client, _ = self.person()
		self.assertTrue(client.get("/lens/status").json()["ready"])

		# Photo with EXIF: capture time with offset, rotated sideways (orientation 6), camera, location.
		photo = self.upload(client, "IMG_0001.jpg", "image/jpeg", fixture("photo.jpg"), with_sha=False)
		self.assertEqual(photo["status"], "completed")
		a = self.processed(client, photo["asset"]["id"])
		self.assertEqual((a["width"], a["height"]), (900, 1200))
		self.assertEqual(iso(a["taken_at"]), dt.datetime(2024, 6, 1, 10, 34, 56, tzinfo=dt.UTC))
		self.assertEqual(a["metadata"]["camera_model"], "Cam 1")
		self.assertEqual(a["metadata"]["date_source"], "metadata")
		self.assertAlmostEqual(a["metadata"]["latitude"], 46.2044, places=3)
		# Place name from the offline gazetteer, filled by a background job.
		deadline = time.monotonic() + 60
		while not (place := client.get(f"/lens/assets/{a['id']}").json()["metadata"]["place"]):
			self.assertLess(time.monotonic(), deadline, "place name")
			time.sleep(1)
		self.assertEqual(place["country"], "CH")
		self.assertTrue(place["name"])
		found = client.get("/lens/search?mode=metadata&q=" + quote(place["name"])).json()["items"]
		self.assertIn(a["id"], [x["id"] for x in found])
		self.assertEqual(a["kind"], "photo")

		# Derived images: WebP through transfer, cacheable, and nothing else reachable with the token.
		for variant in ("thumb", "preview"):
			r = client.raw("GET", a[variant])
			self.assertEqual(r.status_code, 200, variant)
			self.assertEqual(r.headers["Content-Type"], "image/webp")
			self.assertEqual(r.content[:4] + r.content[8:12], b"RIFFWEBP")
			self.assertIn("immutable", r.headers["Cache-Control"])
			self.assertEqual(
				client.raw("GET", a[variant], headers={"If-None-Match": r.headers["ETag"]}).status_code, 304
			)
		again = client.get(f"/lens/assets/{a['id']}").json()
		self.assertEqual(again["thumb"], a["thumb"], "links are stable within a time bucket (browser cache)")

		# Original: inline for viewing, attachment on request.
		r = client.get(f"/lens/assets/{a['id']}/original")
		self.assertEqual(r.status_code, 302)
		got = client.raw("GET", r.headers["Location"])
		self.assertEqual(got.content, fixture("photo.jpg"))
		r = client.get(f"/lens/assets/{a['id']}/original?download=1")
		self.assertIn("attachment", client.raw("GET", r.headers["Location"]).headers["Content-Disposition"])
		# The same link as JSON, for native apps that do not follow redirects.
		link = client.post(f"/lens/assets/{a['id']}/download", {})
		self.assertEqual(link.status_code, 200)
		self.assertEqual(client.raw("GET", link.json()["url"]).content, fixture("photo.jpg"))
		link = client.post(f"/lens/assets/{a['id']}/download", {"attachment": True}).json()
		self.assertIn("attachment", client.raw("GET", link["url"]).headers["Content-Disposition"])

		# Exact duplicates: refused before the transfer when the checksum is known, after it otherwise.
		dup = self.upload(client, "copy.jpg", "image/jpeg", fixture("photo.jpg"))
		self.assertEqual((dup["status"], dup["asset"]["id"]), ("duplicate", a["id"]))
		s.fresh()
		owner = frappe.db.get_value("Lens Asset", a["id"], "owner_user")
		before = frappe.db.count("Cloudy Object Ref", {"user": owner})
		dup = self.upload(client, "copy2.jpg", "image/jpeg", fixture("photo.jpg"), with_sha=False)
		self.assertEqual((dup["status"], dup["asset"]["id"]), ("duplicate", a["id"]))
		s.fresh()
		self.assertEqual(
			frappe.db.count("Cloudy Object Ref", {"user": owner}),
			before,
			"the duplicate's reference is released",
		)

		# A re-encoded copy taken seconds later is not an exact duplicate: it becomes an asset of its own.
		similar = self.upload(client, "IMG_0002.jpg", "image/jpeg", fixture("similar.jpg"))
		self.assertEqual(similar["status"], "completed")
		self.processed(client, similar["asset"]["id"])
		# (Duplicate review is covered by TestDuplicates: it needs the smart-search embeddings.)

		# No metadata: the file date from the client is used.
		png = self.upload(
			client, "scan.png", "image/png", fixture("plain.png"), taken_hint="2023-03-04T05:06:07Z"
		)
		p = self.processed(client, png["asset"]["id"])
		self.assertEqual(iso(p["taken_at"]), dt.datetime(2023, 3, 4, 5, 6, 7, tzinfo=dt.UTC))
		self.assertEqual(p["metadata"]["date_source"], "file")
		self.assertNotEqual(iso(p["taken_at"]).year, 2024)

		# Video: poster frame, duration, QuickTime creation date (UTC).
		clip = self.upload(client, "clip.mp4", "video/mp4", fixture("clip.mp4"))
		v = self.processed(client, clip["asset"]["id"])
		self.assertEqual(v["kind"], "video")
		self.assertAlmostEqual(v["duration"], 2.0, delta=0.3)
		self.assertEqual((v["width"], v["height"]), (320, 240))
		self.assertEqual(iso(v["taken_at"]), dt.datetime(2022, 8, 9, 10, 11, 12, tzinfo=dt.UTC))
		self.assertEqual(client.raw("GET", v["thumb"]).status_code, 200)
		r = client.raw(
			"GET",
			client.get(f"/lens/assets/{v['id']}/original").headers["Location"],
			headers={"Range": "bytes=0-99"},
		)
		self.assertEqual((r.status_code, len(r.content)), (206, 100), "videos seek with ranges")
		detail = client.get(f"/lens/assets/{v['id']}").json()
		self.assertEqual((detail["playback"], detail["play"]), ("original", None), "browsers play H.264 MP4")

		# A video browsers cannot play (4:2:2 H.264 with FLAC in Matroska) gets a converted copy after its
		# thumbnails; the original stays as uploaded.
		mkv = fixture("clip.mkv")
		odd = self.upload(client, "clip.mkv", "video/x-matroska", mkv)
		self.processed(client, odd["asset"]["id"])
		deadline = time.monotonic() + PROCESS_TIMEOUT
		while (detail := client.get(f"/lens/assets/{odd['asset']['id']}").json())["playback"] in (
			"pending",
			"processing",
		):
			self.assertLess(time.monotonic(), deadline, "conversion")
			time.sleep(1)
		self.assertEqual(detail["playback"], "ready", detail)
		r = client.raw("GET", detail["play"], headers={"Range": "bytes=0-1023"})
		self.assertEqual((r.status_code, r.headers["Content-Type"], len(r.content)), (206, "video/mp4", 1024))
		self.assertEqual(r.content[4:8], b"ftyp")
		r = client.raw("GET", client.get(f"/lens/assets/{odd['asset']['id']}/original").headers["Location"])
		self.assertEqual(
			hashlib.sha256(r.content).hexdigest(), hashlib.sha256(mkv).hexdigest(), "original kept"
		)

		# One video frame with longer audio (as some phones write): the poster falls back to that frame.
		still = self.upload(client, "still.mov", "video/quicktime", fixture("still.mov"))
		self.assertTrue(self.processed(client, still["asset"]["id"])["thumb"])

		# BMP: decoded by ffmpeg's bitmap decoder only, then the normal image path.
		bmp = self.upload(client, "scan.bmp", "image/bmp", fixture("photo.bmp"))
		done = self.processed(client, bmp["asset"]["id"])
		self.assertTrue(done["thumb"] and done["preview"])
		self.assertEqual((done["width"], done["height"]), (320, 240))

		# A corrupt file fails after its attempts and stays visible, without images.
		bad = self.upload(client, "broken.jpg", "image/jpeg", fixture("broken.jpg"))
		b = self.processed(client, bad["asset"]["id"], want="failed")
		self.assertIsNone(b["thumb"])
		# A playlist posing as a video never reaches ffmpeg (it could pull in other files): it fails at once.
		trick = b"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nfile:///run/secrets/media\n#EXT-X-ENDLIST\n"
		trick = self.upload(client, "trick.mp4", "video/mp4", trick)
		self.assertIsNone(self.processed(client, trick["asset"]["id"], want="failed")["thumb"])

		# Timeline: months newest first, counts, order inside a month.
		buckets = client.get("/lens/timeline").json()["buckets"]
		months = [x["month"] for x in buckets]
		self.assertEqual(months, sorted(months, reverse=True))
		self.assertEqual({x["month"]: x["count"] for x in buckets}["2024-06"], 2)
		self.assertEqual(self.ids(client, "2024-06"), [similar["asset"]["id"], a["id"]])
		self.assertEqual(client.get("/lens/timeline/2024-13").status_code, 404)

		# Favorites, archive, trash, restore, delete forever.
		r = client.call("PATCH", f"/lens/assets/{a['id']}", {"favorite": True})
		self.assertTrue(r.json()["favorite"])
		self.assertEqual(self.ids(client, "2024-06", "favorites"), [a["id"]])
		client.call("PATCH", f"/lens/assets/{similar['asset']['id']}", {"archived": True})
		self.assertEqual(self.ids(client, "2024-06"), [a["id"]], "archived photos leave the timeline")
		self.assertEqual(self.ids(client, "2024-06", "archive"), [similar["asset"]["id"]])
		r = client.post("/lens/assets/bulk", {"ids": [p["id"]], "action": "delete"})
		self.assertEqual(problem(r)["code"], "not_in_trash")
		self.assertEqual(
			client.post("/lens/assets/bulk", {"ids": [p["id"], b["id"]], "action": "trash"}).json()[
				"changed"
			],
			2,
		)
		self.assertNotIn("2023-03", [x["month"] for x in client.get("/lens/timeline").json()["buckets"]])
		trash_month = client.get("/lens/timeline?view=trash").json()["buckets"][0]["month"]
		self.assertEqual(set(self.ids(client, trash_month, "trash")), {p["id"], b["id"]})
		client.post("/lens/assets/bulk", {"ids": [p["id"]], "action": "restore"})
		self.assertIn(p["id"], self.ids(client, "2023-03"))
		self.assertEqual(client.post("/lens/trash/empty").json()["deleted"], 1)
		self.assertEqual(client.get(f"/lens/assets/{b['id']}").status_code, 404)

		# Albums: create with photos, idempotent adds, cover rules, album view, deleting keeps photos.
		r = client.post("/lens/albums", {"title": "  Summer   2024 ", "asset_ids": [a["id"]]})
		self.assertEqual(r.status_code, 201, r.text)
		album = r.json()
		self.assertEqual((album["title"], album["count"]), ("Summer 2024", 1))
		self.assertEqual(album["cover"]["id"], a["id"])
		self.assertEqual(
			client.post(f"/lens/albums/{album['id']}/assets", {"ids": [a["id"], v["id"]]}).json()["added"], 1
		)
		r = client.call("PATCH", f"/lens/albums/{album['id']}", {"cover_asset": p["id"]})
		self.assertEqual(problem(r)["code"], "not_in_album")
		r = client.call("PATCH", f"/lens/albums/{album['id']}", {"cover_asset": v["id"], "title": "Summer"})
		self.assertEqual((r.json()["title"], r.json()["cover"]["id"]), ("Summer", v["id"]))
		self.assertEqual(self.ids(client, "2024-06", "album", album["id"]), [a["id"]])
		detail = client.get(f"/lens/assets/{a['id']}").json()
		self.assertEqual([x["title"] for x in detail["albums"]], ["Summer"])
		client.post(f"/lens/albums/{album['id']}/assets/remove", {"ids": [v["id"]]})
		self.assertEqual(
			client.get(f"/lens/albums/{album['id']}").json()["cover"]["id"], a["id"], "cover falls back"
		)
		self.assertEqual(client.call("DELETE", f"/lens/albums/{album['id']}").status_code, 204)
		self.assertEqual(client.get(f"/lens/assets/{a['id']}").status_code, 200)

		# Isolation: another account sees none of it.
		other, _ = self.person("other")
		for path in (f"/lens/assets/{a['id']}", f"/lens/assets/{a['id']}/original"):
			self.assertEqual(other.get(path).status_code, 404, path)
		self.assertEqual(other.post(f"/lens/assets/{a['id']}/download", {}).status_code, 404)
		self.assertEqual(other.get("/lens/timeline").json()["buckets"], [])
		r = other.post("/lens/assets/bulk", {"ids": [a["id"]], "action": "trash"})
		self.assertEqual(r.status_code, 404)

		# Thumbnails and originals end with the session they were issued in: a sign-out ends them
		# within the re-check interval, while a second session keeps its own links.
		thumb = client.get(f"/lens/assets/{a['id']}").json()["thumb"]
		original = client.get(f"/lens/assets/{a['id']}/original").headers["Location"]
		self.assertEqual(client.raw("GET", thumb).status_code, 200)
		self.assertEqual(client.raw("GET", original, headers={"Range": "bytes=0-9"}).status_code, 206)
		second = Client()
		self.assertEqual(second.login(owner, s.PASSWORD).status_code, 200)
		other_thumb = second.get(f"/lens/assets/{a['id']}").json()["thumb"]
		self.assertNotEqual(other_thumb, thumb, "links are per session")
		self.assertEqual(client.post("/auth/logout").status_code, 204)
		time.sleep(6)
		self.assertEqual(Client().raw("GET", thumb).status_code, 403, "thumbnail after sign-out")
		self.assertEqual(Client().raw("GET", original).status_code, 403, "original after sign-out")
		self.assertEqual(second.raw("GET", other_thumb).status_code, 200)
		# Deleting the photo ends its thumbnail links at once, before they expire.
		for action in ("trash", "delete"):
			r = second.post("/lens/assets/bulk", {"ids": [a["id"]], "action": action})
			self.assertEqual(r.status_code, 200, r.text)
		time.sleep(6)
		self.assertIn(second.raw("GET", other_thumb).status_code, (403, 404), "thumbnail after deletion")


class TestDriveThumbnails(Base):
	def test_drive_photos_get_thumbnails(self):
		client, _ = self.person("both", apps=("lens", "drive"))
		root = client.get("/drive/root").json()["id"]
		data = fixture("plain.png")
		r = client.post(
			"/drive/uploads",
			{"parent_id": root, "name": "scan.png", "size": len(data), "content_type": "image/png"},
		)
		self.assertEqual(r.status_code, 201, r.text)
		ticket = r.json()
		s.SECRETS_SEEN.add(ticket["ticket"])
		created = requests.post(
			UPLOADS,
			headers={**TUS, "Upload-Length": str(len(data)), "Cloudy-Upload-Ticket": ticket["ticket"]},
			timeout=30,
		)
		s.SECRETS_SEEN.add(created.headers["Cloudy-Upload-Token"])
		requests.patch(
			UPLOADS + ticket["upload_id"],
			data=data,
			headers={
				**TUS,
				"Cloudy-Upload-Token": created.headers["Cloudy-Upload-Token"],
				"Content-Type": "application/offset+octet-stream",
				"Upload-Offset": "0",
			},
			timeout=60,
		)
		node = client.get(f"/drive/uploads/{ticket['upload_id']}").json()["node"]
		deadline = time.monotonic() + PROCESS_TIMEOUT
		while time.monotonic() < deadline and not node.get("thumb"):
			time.sleep(1)
			node = client.get(f"/drive/nodes/{node['id']}").json()
		self.assertTrue(node.get("thumb"), "Drive photo got no thumbnail")
		self.assertEqual(client.raw("GET", node["thumb"]).headers["Content-Type"], "image/webp")
		# The same bytes uploaded to Lens reuse the Blob and its processing (no second job).
		r = self.upload(client, "scan.png", "image/png", data)
		self.assertEqual(r["status"], "completed")
		self.assertEqual(r["asset"]["processing"], "ready")


class TestImport(Base):
	"""The library import tool (tools/import) on a synthetic library: tickets from Core, bytes through
	transfer, resumable, Live Photos and albums linked, every original verified by SHA-256."""

	def load_tool(self, library: str):
		import base64
		import importlib.util
		import json

		spec = importlib.util.spec_from_file_location(
			"immich_import", "/workspace/cloudy/tools/import/immich_import.py"
		)
		tool = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(tool)
		tool.SECRET = base64.b64decode(frappe.conf.get("cloudy_transfer_service_secret"))
		tool.CORE, tool.TUS, tool.LIBRARY = "http://127.0.0.1:8000", UPLOADS, library
		tool.CORE_HOST = frappe.local.site
		return tool, json

	def unzip(self, response) -> list[str]:
		import io
		import zipfile

		self.assertEqual(response.status_code, 200, response.text[:300])
		url = response.json()["url"]
		s.SECRETS_SEEN.add(url.rsplit("/", 1)[-1])
		r = requests.get(s.EDGE + url, timeout=60)
		self.assertEqual(r.status_code, 200, r.text[:300])
		with zipfile.ZipFile(io.BytesIO(r.content)) as z:
			self.assertIsNone(z.testzip())
			return z.namelist()

	def code(self, response, status: int) -> str:
		self.assertEqual(response.status_code, status, response.text[:300])
		return problem(response)["code"]

	def test_import_tool(self):
		import sys
		import tempfile

		client, owner = self.person("importer")
		work = tempfile.mkdtemp(prefix="cloudy-import-test-")
		lib = os.path.join(work, "library", "u1")
		os.makedirs(lib)
		files = {
			"a1": ("IMG_0001.JPG", "photo.jpg"),
			"a2": ("IMG_0001.MOV", "clip.mp4"),
			"a3": ("Scan.png", "plain.png"),
		}
		for name, fx in files.values():
			with open(os.path.join(lib, name), "wb") as f:
				f.write(fixture(fx))

		def item(key, kind, visibility="timeline", live=None):
			return {"id": f"00000000-0000-4000-8000-00000000000{key[-1]}", "type": kind, "name": files[key][0],
				"path": f"/data/library/u1/{files[key][0]}", "created": "2020-01-02T03:04:05.000Z",
				"favorite": key == "a3", "visibility": visibility, "live": live, "size": None}  # fmt: skip

		photo = item("a1", "IMAGE", live="00000000-0000-4000-8000-000000000002")
		manifest = {
			"user": "u1",
			"assets": [photo, item("a2", "VIDEO", "hidden"), item("a3", "IMAGE"),
				{**item("a3", "IMAGE"), "id": "00000000-0000-4000-8000-000000000009", "path": "/data/library/../../etc/passwd"}],
			"albums": [{"id": "00000000-0000-4000-8000-0000000000a1", "title": "Imported album",
				"cover": "00000000-0000-4000-8000-000000000003", "assets": ["00000000-0000-4000-8000-000000000003"]}],
		}  # fmt: skip
		tool, json = self.load_tool(os.path.join(work, "library"))
		path = os.path.join(work, "manifest.json")
		with open(path, "w") as f:
			json.dump(manifest, f)
		argv = ["x", "--manifest", path, "--user", owner, "--progress", os.path.join(work, "progress.jsonl")]
		sys.argv = argv
		self.assertEqual(
			tool.main(), 1, "the file outside the library is refused, so the run reports a failure"
		)
		with open(os.path.join(work, "progress.jsonl")) as f:
			lines = [json.loads(x) for x in f]
		self.assertEqual(
			[e["status"] for e in lines if e.get("source")],
			["imported", "imported", "imported", "failed"],
		)
		self.assertEqual(lines[-1]["verified"], 3)

		# The Live Photo shows once, with its motion part; the PNG keeps its favorite and its album.
		buckets = client.get("/lens/timeline").json()["buckets"]
		self.assertEqual(sum(b["count"] for b in buckets), 2, buckets)
		items = [a for b in buckets for a in client.get(f"/lens/timeline/{b['month']}").json()["items"]]
		live = next(a for a in items if a["filename"] == "IMG_0001.JPG")
		png = next(a for a in items if a["filename"] == "Scan.png")
		self.assertTrue(live["live"])
		self.assertTrue(png["favorite"])
		motion = client.get(f"/lens/assets/{live['id']}").json()["live_video"]
		self.assertEqual(client.get(f"/lens/assets/{motion}").json()["kind"], "video")
		albums = client.get("/lens/albums").json()["albums"]
		self.assertEqual([(a["title"], a["count"]) for a in albums], [("Imported album", 1)])

		# ZIP downloads: an album, and a selection (a Live Photo brings its motion part).
		self.assertEqual(
			sorted(self.unzip(client.post("/lens/archive", {"album": albums[0]["id"]}))), ["Scan.png"]
		)
		self.assertEqual(
			sorted(self.unzip(client.post("/lens/archive", {"ids": [live["id"]]}))),
			["IMG_0001.JPG", "IMG_0001.MOV"],
		)
		self.assertEqual(
			client.post("/lens/archive", {"ids": ["00000000-0000-4000-8000-0000000000ff"]}).status_code, 404
		)

		# Re-running resumes: nothing is stored twice.
		manifest["assets"].pop()
		with open(path, "w") as f:
			json.dump(manifest, f)
		self.assertEqual(tool.main(), 0)
		with open(os.path.join(work, "progress.jsonl")) as f:
			lines = [json.loads(x) for x in f]
		self.assertEqual([e["status"] for e in lines[-4:-1]], ["done", "done", "done"])
		self.assertEqual(len(client.get("/lens/albums").json()["albums"]), 1)

		# Actions on a Live Photo include its motion part.
		self.assertEqual(
			client.post("/lens/assets/bulk", {"ids": [live["id"]], "action": "trash"}).status_code, 200
		)
		self.assertTrue(client.get(f"/lens/assets/{motion}").json()["trashed"])
		self.assertEqual(client.post("/lens/trash/empty", {}).status_code, 200)
		self.assertEqual(client.get(f"/lens/assets/{motion}").status_code, 404)

		# The import routes are internal: the edge does not route them, and unsigned calls are refused.
		self.assertEqual(client.post("/internal/lens/import/start", {}).status_code, 404)
		r = requests.post(
			"http://127.0.0.1:8000/api/method/cloudy_core.api.v1.dispatch",
			json={"user": owner},
			headers={"Host": frappe.local.site, "X-Cloudy-Api-Route": "internal/lens/import/verify"},
			timeout=30,
		)
		self.assertEqual(r.status_code, 401)

	def forget_snapshot(self, snap: str):
		from cloudy_lens import importer

		known = importer._snapshot_cache()
		if known.pop(snap, None):
			frappe.cache.set_value(importer.SNAPSHOTS_KEY, known, expires_in_sec=importer.SNAPSHOT_TTL)

	def forget_job(self, job: str):
		frappe.db.delete("Lens Import Error", {"lens_import": job})
		frappe.db.delete("Lens Import", job)
		frappe.db.commit()

	def test_import_service(self):
		"""Administration > Lens import: snapshot reported by the importer, job started by an administrator,
		pause and resume, duplicates of manual uploads, errors recorded, a resumed job skips what was copied."""
		import tempfile
		import uuid

		client, owner = self.person("import-target")
		admin = Client()
		admin_address = s.make_user("import-admin", admin=True)
		self.assertEqual(admin.login(admin_address).status_code, 200)
		manual = self.upload(client, "Manual.png", "image/png", fixture("plain.png"))
		self.assertEqual(manual["status"], "completed", manual)

		work = tempfile.mkdtemp(prefix="cloudy-import-service-")
		lib = os.path.join(work, "library", "u2")
		os.makedirs(lib)
		for name, fx in (
			("IMG_0100.JPG", "photo.jpg"),
			("IMG_0100.MOV", "clip.mp4"),
			("Copy.png", "plain.png"),
		):
			with open(os.path.join(lib, name), "wb") as f:
				f.write(fixture(fx))

		def item(n, kind, name, **extra):
			return {"id": f"00000000-0000-4000-9000-00000000010{n}", "type": kind, "name": name,
				"path": f"/data/library/u2/{name}", "created": "2021-05-06T07:08:09.000Z", "favorite": False,
				"visibility": "timeline", "live": None, "size": None, **extra}  # fmt: skip

		assets = [
			item(1, "IMAGE", "IMG_0100.JPG", live="00000000-0000-4000-9000-000000000102"),
			item(2, "VIDEO", "IMG_0100.MOV", visibility="hidden"),
			item(3, "IMAGE", "Copy.png"),
			{**item(4, "IMAGE", "Gone.png"), "path": "/data/library/u2/../../etc/hostname"},
		]
		tool, json = self.load_tool(os.path.join(work, "library"))
		tool.IMPORT_DIR = work
		os.makedirs(tool.snapshot_dir())
		snap = str(uuid.uuid4())
		self.addCleanup(self.forget_snapshot, snap)
		path = os.path.join(tool.snapshot_dir(), snap + ".json")

		def write(items):
			with open(path, "w") as f:
				json.dump({"user": "u2", "account": {"name": "Synthetic", "email": "synthetic@example.org"},
					"assets": items, "albums": []}, f)  # fmt: skip

		write(assets)
		tool.serve(once=True)  # reports the snapshot; nothing to claim yet
		s.fresh()
		overview = admin.get("/admin/lens/imports").json()
		listed = next(x for x in overview["snapshots"] if x["id"] == snap)
		self.assertEqual(
			(listed["items"], listed["live"], listed["account_email"]), (3, 1, "synthetic@example.org")
		)
		self.assertEqual(client.get("/admin/lens/imports").status_code, 403)

		r = admin.post("/admin/lens/imports", {"snapshot": snap, "user": owner})
		self.assertEqual(r.status_code, 201, r.text)
		job = r.json()["id"]
		self.addCleanup(self.forget_job, job)
		self.assertEqual(r.json()["state"], "queued")
		self.assertEqual(
			self.code(admin.post("/admin/lens/imports", {"snapshot": snap, "user": owner}), 409),
			"import_in_progress",
		)
		self.assertEqual(
			self.code(admin.post("/admin/lens/imports", {"snapshot": str(uuid.uuid4()), "user": owner}), 404),
			"snapshot_not_found",
		)
		self.assertEqual(admin.post(f"/admin/lens/imports/{job}/pause", {}).json()["state"], "paused")
		tool.serve(once=True)  # a paused job is not handed out
		s.fresh()
		self.assertEqual(admin.post(f"/admin/lens/imports/{job}/resume", {}).json()["state"], "queued")

		tool.serve(once=True)
		s.fresh()
		view = next(j for j in admin.get("/admin/lens/imports").json()["jobs"] if j["id"] == job)
		self.assertEqual(view["state"], "failed", view)
		self.assertEqual(
			(view["processed"], view["imported"], view["duplicate"], view["failed"]), (4, 2, 1, 1), view
		)
		self.assertEqual(view["live_linked"], 1)
		errors = admin.get(f"/admin/lens/imports/{job}/errors").json()["errors"]
		self.assertEqual([e["source"] for e in errors], ["immich:00000000-0000-4000-9000-000000000104"])

		# The manual upload stays as it was, and the copy of it was not stored twice.
		buckets = client.get("/lens/timeline").json()["buckets"]
		items = [a for b in buckets for a in client.get(f"/lens/timeline/{b['month']}").json()["items"]]
		self.assertEqual(sorted(a["filename"] for a in items), ["IMG_0100.JPG", "Manual.png"])

		# Resume after fixing the snapshot: what was copied is skipped, nothing is stored twice.
		write(assets[:3])
		tool.serve(once=True)
		s.fresh()
		self.assertEqual(admin.post(f"/admin/lens/imports/{job}/resume", {}).json()["state"], "queued")
		tool.serve(once=True)
		s.fresh()
		view = next(j for j in admin.get("/admin/lens/imports").json()["jobs"] if j["id"] == job)
		self.assertEqual(view["state"], "completed", view)
		self.assertEqual(view["imported"], 0, view)
		self.assertEqual(view["failed"], 0, view)
		self.assertGreaterEqual(view["done_before"], 2, view)
		self.assertEqual(view["mismatched"], 0, view)
		self.assertEqual(sum(b["count"] for b in client.get("/lens/timeline").json()["buckets"]), 2)
		self.assertEqual(self.code(admin.post(f"/admin/lens/imports/{job}/cancel", {}), 409), "invalid_state")


class TestSharingAndSearch(Base):
	def test_shared_albums_search_places_memories(self):
		owner_client, owner = self.person("owner")
		friend, friend_email = self.person("friend")
		stranger, _ = self.person("stranger")
		photo = self.upload(owner_client, "geneva.jpg", "image/jpeg", fixture("photo.jpg"))["asset"]
		photo = self.processed(owner_client, photo["id"])
		album = owner_client.post("/lens/albums", {"title": "Trip", "asset_ids": [photo["id"]]}).json()

		# Share link of the album: no account, no location data, view-only blocks originals, deleting
		# the album ends the link.
		link = owner_client.post(
			"/links", {"target_type": "lens_album", "target_id": album["id"], "allow_download": False}
		).json()
		token = link["url"][3:]
		s.SECRETS_SEEN.add(token)
		visitor = Client()
		shown = visitor.get(f"/public/links/{token}/content").json()
		self.assertEqual(
			(shown["kind"], shown["title"], [i["id"] for i in shown["items"]]),
			("album", "Trip", [photo["id"]]),
		)
		self.assertNotIn("46.20", str(shown))
		self.assertNotIn("latitude", str(shown))
		self.assertEqual(visitor.raw("GET", shown["items"][0]["thumb"]).status_code, 200)
		self.assertEqual(
			problem(visitor.post(f"/public/links/{token}/download", {"item_id": photo["id"]}))["code"],
			"download_not_allowed",
		)
		single = owner_client.post("/links", {"target_type": "lens_asset", "target_id": photo["id"]}).json()
		s.SECRETS_SEEN.add(single["url"][3:])
		self.assertEqual(
			visitor.get(f"/public/links/{single['url'][3:]}/content").json()["item"]["id"], photo["id"]
		)
		self.assertEqual(
			problem(stranger.post("/links", {"target_type": "lens_album", "target_id": album["id"]}))["code"],
			"not_found",
		)

		# Search, places, memories (the fixture was taken on 2024-06-01 at 46.2044, 6.1432).
		ids = lambda r: [a["id"] for a in r.json()["items"]]  # noqa: E731
		self.assertEqual(ids(owner_client.get("/lens/search?mode=metadata&q=geneva")), [photo["id"]])
		self.assertEqual(
			ids(owner_client.get("/lens/search?mode=metadata&q=Cam%201")), [photo["id"]], "camera model"
		)
		self.assertEqual(
			ids(owner_client.get("/lens/search?mode=metadata&q=%25")), [], "LIKE wildcards are literal"
		)
		self.assertEqual(ids(owner_client.get("/lens/search?kind=video")), [])
		self.assertEqual(ids(owner_client.get("/lens/search?from=2024-06-01&to=2024-06-01")), [photo["id"]])
		self.assertEqual(ids(owner_client.get("/lens/search?bbox=46,6,46.5,6.5")), [photo["id"]])
		self.assertEqual(ids(owner_client.get("/lens/search?bbox=10,170,20,-170")), [], "antimeridian box")
		self.assertEqual(owner_client.get("/lens/search?bbox=1,2").status_code, 400)
		deadline = time.monotonic() + 60  # place names come from a background job after processing
		while True:
			places = owner_client.get("/lens/places").json()
			if (places["places"] and places["places"][0][0]) or time.monotonic() > deadline:
				break
			time.sleep(1)
		self.assertEqual([p[:3] for p in places["points"]], [[photo["id"], 46.2044, 6.1432]])
		self.assertEqual(places["places"][places["points"][0][4]], ["Geneva", "Geneva", "CH"])
		self.assertEqual((places["counts"]["located"], places["counts"]["unlocated"]), (1, 0))
		cities = owner_client.get("/lens/places/collections").json()
		self.assertEqual([(c["country"], c["count"]) for c in cities["countries"]], [("CH", 1)])
		self.assertEqual([(c["name"], c["count"]) for c in cities["cities"]], [("Geneva", 1)])
		self.assertEqual(ids(owner_client.get("/lens/search?country=CH&place=Geneva")), [photo["id"]])

		# Location corrections live in Cloudy only: set (a searched place), hide, restore the file's.
		found = owner_client.get("/lens/places/search?q=Z%C3%BCrich").json()["places"]
		zurich = next(p for p in found if p["country"] == "CH")
		self.assertEqual(owner_client.get("/lens/places/search?q=Genf").json()["places"][0]["name"], "Geneva")
		r = owner_client.post(
			"/lens/assets/location", {"ids": [photo["id"]], "mode": "set", "place": zurich["id"]}
		)
		self.assertEqual(r.json().get("changed"), 1, r.text)
		meta = owner_client.get(f"/lens/assets/{photo['id']}").json()["metadata"]
		self.assertEqual((meta["location_source"], meta["place"]["name"]), ("manual", "Zürich"))
		self.assertEqual(ids(owner_client.get("/lens/search?bbox=46,6,46.5,6.5")), [], "no longer in Geneva")
		self.assertEqual(ids(owner_client.get("/lens/search?mode=metadata&q=Z%C3%BCrich")), [photo["id"]])
		r = owner_client.post(
			"/lens/assets/location",
			{"ids": [photo["id"]], "mode": "set", "latitude": 46.2, "longitude": 6.15},
		)
		self.assertEqual(
			owner_client.get(f"/lens/assets/{photo['id']}").json()["metadata"]["place"]["name"], "Geneva"
		)
		owner_client.post("/lens/assets/location", {"ids": [photo["id"]], "mode": "remove"})
		meta = owner_client.get(f"/lens/assets/{photo['id']}").json()["metadata"]
		self.assertEqual(
			(meta["location_source"], meta["latitude"], meta["file_location"]), ("removed", None, True)
		)
		self.assertEqual(owner_client.get("/lens/places").json()["counts"]["unlocated"], 1)
		self.assertEqual(ids(owner_client.get("/lens/search?location=without")), [photo["id"]])
		owner_client.post("/lens/assets/location", {"ids": [photo["id"]], "mode": "reset"})
		meta = owner_client.get(f"/lens/assets/{photo['id']}").json()["metadata"]
		self.assertEqual((meta["location_source"], meta["latitude"]), ("file", 46.2044))
		r = owner_client.post(
			"/lens/assets/location", {"ids": [photo["id"]], "mode": "set", "latitude": 0, "longitude": 0}
		)
		self.assertEqual(r.status_code, 400)
		self.assertEqual(
			stranger.post("/lens/assets/location", {"ids": [photo["id"]], "mode": "remove"}).json()[
				"changed"
			],
			0,
		)
		self.assertEqual(stranger.get("/lens/places").json()["points"], [])
		self.assertTrue(owner_client.get("/lens/places/cities").json()["cities"])
		from cloudy_lens import lens as service

		frappe.set_user(owner)
		try:
			memories = service.memories(owner, "2026-06-02")
		finally:
			frappe.set_user("Administrator")
		self.assertEqual([(m["year"], m["years_ago"], len(m["items"])) for m in memories], [(2024, 2, 1)])

		# Sharing: the friend sees the album and its photo, read-only; strangers see nothing.
		path = f"/lens/albums/{album['id']}"
		self.assertEqual(owner_client.post(path + "/shares", {"email": owner}).status_code, 409)
		r = owner_client.post(path + "/shares", {"email": "nobody@cloudy-test.example"})
		self.assertEqual(problem(r)["code"], "recipient_not_found")
		r = owner_client.post(path + "/shares", {"email": friend_email, "role": "viewer"})
		self.assertEqual([x["role"] for x in r.json()["shares"]], ["viewer"])
		shared = friend.get("/lens/albums").json()["albums"]
		self.assertEqual([(a["id"], a["role"], a["count"]) for a in shared], [(album["id"], "viewer", 1)])
		self.assertEqual(
			friend.get(f"/lens/timeline?view=album&album={album['id']}").json()["buckets"][0]["count"], 1
		)
		owner_client.call("PATCH", f"/lens/assets/{photo['id']}", {"favorite": True})
		seen = friend.get(f"/lens/assets/{photo['id']}").json()
		self.assertFalse(seen["mine"])
		self.assertFalse(seen["favorite"], "the owner's favorites stay private")
		self.assertEqual(friend.raw("GET", seen["thumb"]).status_code, 200)
		original = friend.get(f"/lens/assets/{photo['id']}/original").headers["Location"]
		self.assertEqual(friend.raw("GET", original, headers={"Range": "bytes=0-9"}).status_code, 206)
		self.assertEqual(
			friend.call("PATCH", f"/lens/assets/{photo['id']}", {"favorite": True}).status_code, 404
		)
		self.assertEqual(
			friend.post("/lens/assets/bulk", {"ids": [photo["id"]], "action": "trash"}).status_code, 404
		)
		self.assertEqual(
			friend.get("/lens/timeline").json()["buckets"], [], "not in the friend's own library"
		)
		self.assertEqual(friend.call("PATCH", path, {"title": "Mine now"}).status_code, 404)
		self.assertEqual(friend.get(path + "/shares").status_code, 404)
		self.assertEqual(stranger.get(f"/lens/assets/{photo['id']}").status_code, 404)
		self.assertEqual(stranger.get(path).status_code, 404)

		# A viewer cannot add; a contributor adds their own items and removes only those.
		mine = self.upload(friend, "mine.png", "image/png", fixture("plain.png"))["asset"]
		self.assertEqual(
			problem(friend.post(path + "/assets", {"ids": [mine["id"]]}))["code"], "album_read_only"
		)
		owner_client.post(path + "/shares", {"email": friend_email, "role": "contributor"})
		self.assertEqual(friend.post(path + "/assets", {"ids": [mine["id"]]}).status_code, 200)
		self.assertEqual(owner_client.get(path).json()["count"], 2)
		self.assertEqual(friend.post(path + "/assets/remove", {"ids": [photo["id"]]}).status_code, 403)
		self.assertEqual(
			owner_client.get(f"/lens/assets/{mine['id']}").status_code, 200, "owner sees contributions"
		)

		# Unsharing ends the friend's access and their links (after the transfer re-check interval).
		self.assertEqual(owner_client.post(path + "/shares/remove", {"email": friend_email}).status_code, 204)
		self.assertEqual(friend.get(path).status_code, 404)
		self.assertEqual(friend.get(f"/lens/assets/{photo['id']}").status_code, 404)
		time.sleep(6)
		self.assertIn(friend.raw("GET", seen["thumb"]).status_code, (403, 404), "thumbnail after unsharing")
		self.assertIn(friend.raw("GET", original).status_code, (403, 404), "original after unsharing")

		# Deleting the album ends its share link.
		self.assertEqual(owner_client.call("DELETE", f"/lens/albums/{album['id']}").status_code, 204)
		self.assertEqual(problem(visitor.get(f"/public/links/{token}"))["code"], "link_unavailable")


class TestHoverPreviews(Base):
	def test_video_hover_preview(self):
		"""Videos get motion.mp4 (short, small, silent) after their thumbnails; listings link to it."""
		client, _ = self.person()
		clip = self.upload(client, "clip.mp4", "video/mp4", fixture("clip.mp4"))["asset"]
		self.processed(client, clip["id"])
		deadline = time.monotonic() + PROCESS_TIMEOUT
		motion = None
		while time.monotonic() < deadline and not motion:
			motion = client.get(f"/lens/assets/{clip['id']}").json().get("motion")
			time.sleep(1)
		self.assertTrue(motion, "hover preview made")
		r = client.raw("GET", motion, headers={"Range": "bytes=0-11"})
		self.assertEqual(
			(r.status_code, r.headers["Content-Type"], r.content[4:8]), (206, "video/mp4", b"ftyp")
		)
		month = client.get("/lens/timeline?view=timeline").json()["buckets"][0]["month"]
		items = client.get(f"/lens/timeline/{month}?view=timeline").json()["items"]
		self.assertTrue(next(a for a in items if a["id"] == clip["id"])["motion"])
		stranger, _ = self.person("other")
		self.assertEqual(
			stranger.get(f"/lens/assets/{clip['id']}").status_code, 404, "nobody else gets the link"
		)
		# Preferences: on unless turned off.
		prefs = client.get("/account").json()["preferences"]
		self.assertEqual((prefs["hover_video"], prefs["hover_live"]), (True, True))
		client.call("PATCH", "/account", {"preferences": {"hover_video": False}})
		self.assertFalse(client.get("/account").json()["preferences"]["hover_video"])


class TestPeople(Base):
	"""People with synthetic embeddings (no face images anywhere): the worker's report is simulated, the
	recognition, corrections, merging, search and isolation are real."""

	def faces_settle(self, asset_id: str):
		# The live workers may scan the synthetic photos first (and find nobody); wait for them.
		wait_state(asset_id)

	def report(self, asset_id: str, faces: list[tuple[list, object]]):
		from cloudy_lens import faces as service

		frappe.db.set_value("Lens Asset", asset_id, "faces_state", "processing")
		answer = service.report(
			{
				"asset": asset_id,
				"faces": [
					{
						"box": box,
						"score": 0.9,
						"embedding": base64.b64encode(vec.astype("<f4").tobytes()).decode(),
						"thumb": "",
					}
					for box, vec in faces
				],
			}
		)
		frappe.db.commit()
		self.assertTrue(answer["accepted"])

	def test_people(self):
		import numpy as np
		from cloudy_lens import faces as service

		owner_client, owner = self.person("people")
		friend, _ = self.person("peoplefriend")
		rng = np.random.default_rng(7)
		base = {k: rng.normal(size=512) for k in "ABN"}
		for k in base:
			base[k] /= np.linalg.norm(base[k])

		def face(k):
			v = base[k] + rng.normal(size=512) * 0.012
			return v / np.linalg.norm(v)

		assets = []
		for name, ct, data in (
			("p1.jpg", "image/jpeg", fixture("photo.jpg")),
			("p2.jpg", "image/jpeg", fixture("similar.jpg")),
			("p3.png", "image/png", fixture("plain.png")),
			("p4.bmp", "image/bmp", fixture("photo.bmp")),
		):
			a = self.upload(owner_client, name, ct, data)["asset"]
			self.processed(owner_client, a["id"])
			self.faces_settle(a["id"])
			assets.append(a["id"])
		box = lambda i: [0.1 + 0.2 * i, 0.1, 0.25 + 0.2 * i, 0.3]  # noqa: E731
		self.report(assets[0], [(box(0), face("A")), (box(1), face("B"))])
		self.report(assets[1], [(box(0), face("A")), (box(1), face("B")), (box(2), face("N"))])
		self.report(assets[2], [(box(0), face("A")), (box(1), face("B"))])
		self.report(assets[3], [(box(0), face("A"))])
		result = service.recognize(owner)
		frappe.db.commit()
		self.assertEqual(result.get("created"), 2, result)

		answer = owner_client.get("/lens/people").json()
		people = sorted(answer["people"], key=lambda p: -p["faces"])
		self.assertEqual([(p["faces"], p["assets"]) for p in people], [(4, 4), (3, 3)])
		self.assertEqual(answer["unassigned_faces"], 1, "a face seen once waits")
		ada, bob = people

		# Naming, search by name, the person's timeline.
		r = owner_client.call("PATCH", f"/lens/people/{ada['id']}", {"name": "  Ada   Lovelace "})
		self.assertEqual(r.json()["name"], "Ada Lovelace")
		owner_client.call("PATCH", f"/lens/people/{bob['id']}", {"name": "Bob"})
		found = owner_client.get("/lens/search?q=lovelace&mode=metadata").json()["items"]
		self.assertEqual(sorted(a["id"] for a in found), sorted(assets))
		self.assertEqual(len(owner_client.get(f"/lens/search?person={bob['id']}").json()["items"]), 3)
		buckets = owner_client.get(f"/lens/timeline?view=person&person={ada['id']}").json()["buckets"]
		self.assertEqual(sum(b["count"] for b in buckets), 4)
		self.assertEqual(
			[p["name"] for p in owner_client.get("/lens/people/search?q=bo").json()["people"]], ["Bob"]
		)

		# The details panel lists the faces of a photo with their people.
		in_photo = owner_client.get(f"/lens/assets/{assets[1]}/faces").json()["faces"]
		self.assertEqual(
			sorted((f["person"] or {}).get("name", "?") for f in in_photo), ["?", "Ada Lovelace", "Bob"]
		)
		self.assertNotIn("embedding", str(in_photo))

		# Corrections: move a face, take one off (it then stays out of automatic recognition).
		bob_faces = owner_client.get(f"/lens/people/{bob['id']}/faces").json()["faces"]
		r = owner_client.post("/lens/faces/assign", {"faces": [bob_faces[0]["id"]], "person": ada["id"]})
		self.assertEqual(r.json()["person"]["faces"], 5)
		r = owner_client.post("/lens/faces/assign", {"faces": [bob_faces[1]["id"]], "person": None})
		self.assertIsNone(r.json()["person"])
		service.recognize(owner)
		frappe.db.commit()
		self.assertIsNone(
			frappe.db.get_value("Lens Face", bob_faces[1]["id"], "person"), "a removed face stays removed"
		)
		unassigned = owner_client.get("/lens/people/unassigned/faces").json()["faces"]
		self.assertEqual(len(unassigned), 2)
		r = owner_client.post("/lens/faces/assign", {"faces": [unassigned[0]["id"]], "name": "Carol"})
		carol = r.json()["person"]
		self.assertEqual((carol["name"], carol["faces"]), ("Carol", 1))

		# A re-scan matches faces by position: names and corrections survive.
		before = frappe.db.get_value("Lens Face", {"asset": assets[0], "x1": box(0)[0]}, ["name", "person"])
		self.report(assets[0], [(box(0), face("A")), (box(1), face("B"))])
		after = frappe.db.get_value("Lens Face", {"asset": assets[0], "x1": box(0)[0]}, ["name", "person"])
		self.assertEqual(before, after)

		# Cover, hide, merge (Bob's last face into Ada), not-same suggestions.
		ada_face = owner_client.get(f"/lens/people/{ada['id']}/faces").json()["faces"][-1]["id"]
		self.assertEqual(
			owner_client.call("PATCH", f"/lens/people/{ada['id']}", {"cover_face": ada_face}).status_code,
			400,
			"faces without a thumbnail cannot be pictures",
		)
		r = owner_client.call("PATCH", f"/lens/people/{bob['id']}", {"hidden": True})
		self.assertTrue(r.json()["hidden"])
		r = owner_client.post(f"/lens/people/{ada['id']}/merge", {"ids": [bob["id"]]})
		self.assertEqual(r.json()["name"], "Ada Lovelace")
		self.assertEqual(owner_client.get(f"/lens/people/{bob['id']}").status_code, 404)
		self.assertEqual(owner_client.get("/lens/people/suggestions").status_code, 200)

		# Libraries are separate: nothing of this is visible to anyone else.
		self.assertEqual(friend.get("/lens/people").json()["people"], [])
		self.assertEqual(friend.get(f"/lens/people/{ada['id']}").status_code, 404)
		self.assertEqual(friend.get(f"/lens/assets/{assets[0]}/faces").status_code, 404)
		self.assertEqual(
			friend.post("/lens/faces/assign", {"faces": [ada_face], "person": None}).status_code, 404
		)
		self.assertEqual(friend.get(f"/lens/timeline?view=person&person={ada['id']}").status_code, 404)

		# Deleting a photo removes its faces; a person left without faces goes too.
		owner_client.post("/lens/assets/bulk", {"ids": [assets[3]], "action": "trash"})
		owner_client.post("/lens/assets/bulk", {"ids": [assets[3]], "action": "delete"})
		frappe.db.rollback()  # see what the server committed
		self.assertFalse(frappe.db.exists("Lens Face", {"asset": assets[3]}))
		self.assertEqual(owner_client.post("/lens/faces/rescan", {"ids": [assets[0]]}).json()["count"], 1)
		overview = service.admin_overview()
		self.assertIn("buffalo_l", overview["model"]["name"])


def wait_state(asset_id: str, field: str = "", timeout: int = 90):
	"""The live workers (faces, smart search, then duplicate detection) may handle synthetic photos first:
	wait until they are done with this one, so a simulated report does not race a real one for the row."""
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		states = frappe.db.get_value("Lens Asset", asset_id, ["faces_state", "clip_state", "dup_state"]) or ()
		if all(v in ("done", "failed", None, "") for v in states):
			break
		frappe.db.rollback()
		time.sleep(1)
	frappe.db.commit()  # a fresh snapshot: duplicate detection may have touched the row meanwhile


def unit(vector):
	import numpy as np

	v = np.asarray(vector, dtype=np.float32)
	return v / np.linalg.norm(v)


class TestSmartSearch(Base):
	"""Smart search with synthetic embeddings: the worker's report and the query's embedding are simulated
	(the query through Core's cache), the vector index, ranking, threshold, filters and isolation are real."""

	def embed(self, asset_id: str, vector):
		from cloudy_lens import clip

		wait_state(asset_id, "clip_state")
		frappe.db.set_value("Lens Asset", asset_id, "clip_state", "processing")
		raw = unit(vector).astype("<f4").tobytes()
		sig = base64.b64encode(os.urandom(clip.SIGNATURE_BYTES)).decode()
		answer = clip.report(
			{"results": [{"asset": asset_id, "embedding": base64.b64encode(raw).decode(), "signature": sig}]}
		)
		frappe.db.commit()
		self.assertEqual(answer["accepted"], 1)

	def cache_query(self, text: str, vector):
		from cloudy_lens import clip

		key = "cloudy:clip:q:" + hashlib.sha256(f"{clip.MODEL}\n{text.lower()}".encode()).hexdigest()
		frappe.cache.set_value(key, unit(vector).astype("<f4").tobytes(), expires_in_sec=600)

	def test_smart_search(self):
		import numpy as np
		from cloudy_lens import clip

		client, owner = self.person("smart")
		stranger, _ = self.person("smartother")
		rng = np.random.default_rng(3)
		basis = [rng.normal(size=clip.DIM) for _ in range(3)]
		assets = []
		for name, ct, data in (
			("s1.jpg", "image/jpeg", fixture("photo.jpg")),
			("s2.png", "image/png", fixture("plain.png")),
			("s3.jpg", "image/jpeg", fixture("similar.jpg")),
		):
			a = self.upload(client, name, ct, data)["asset"]
			self.processed(client, a["id"])
			assets.append(a["id"])
		for asset_id, v in zip(assets, basis, strict=True):
			self.embed(asset_id, v)
		# A query close to the second photo (and a little to the third).
		self.cache_query("synthetic sunrise", basis[1] + 0.15 * basis[2])
		r = client.get("/lens/search?q=synthetic%20sunrise")
		self.assertEqual(r.status_code, 200, r.text)
		page = r.json()
		self.assertEqual(page["mode"], "smart")
		self.assertEqual(page["items"][0]["id"], assets[1], "best match first")
		self.assertNotIn(assets[0], [a["id"] for a in page["items"]], "unrelated photos stay out (threshold)")
		self.assertNotIn("distance", str(page["items"][0].keys()), "no scores or embeddings leave the server")
		# Filters apply to smart results; text that matches a name is offered as a filter.
		self.assertEqual(client.get("/lens/search?q=synthetic%20sunrise&kind=video").json()["items"], [])
		self.assertEqual(
			[a["id"] for a in client.get("/lens/search?q=synthetic%20sunrise&mode=metadata").json()["items"]],
			[],
		)
		# Another library: nothing indexed there, so no smart results and nothing of the owner's.
		other = stranger.get("/lens/search?q=synthetic%20sunrise").json()
		# Context search does not answer with another kind of search (D-095): it says why it cannot run.
		self.assertEqual((other["mode"], other["items"], other.get("smart")), ("context", [], "not_indexed"))
		# An invalid embedding is refused and retried; a purged photo leaves the index.
		frappe.db.set_value("Lens Asset", assets[0], {"clip_state": "processing", "clip_attempts": 1})
		bad = base64.b64encode((np.ones(clip.DIM, dtype="<f4") * 2).tobytes()).decode()
		sig = base64.b64encode(bytes(clip.SIGNATURE_BYTES)).decode()
		self.assertEqual(
			clip.report({"results": [{"asset": assets[0], "embedding": bad, "signature": sig}]})["accepted"],
			0,
		)
		# An embedding without its pixel signature (an outdated worker) is refused too.
		frappe.db.set_value("Lens Asset", assets[0], {"clip_state": "processing", "clip_attempts": 1})
		good = base64.b64encode(unit(basis[0]).astype("<f4").tobytes()).decode()
		self.assertEqual(clip.report({"results": [{"asset": assets[0], "embedding": good}]})["accepted"], 0)
		self.assertEqual(frappe.db.get_value("Lens Asset", assets[0], "clip_state"), "pending")
		frappe.db.commit()
		for action in ("trash", "delete"):
			r = client.post("/lens/assets/bulk", {"ids": [assets[2]], "action": action})
			self.assertEqual((r.status_code, r.json().get("changed")), (200, 1), r.text)
		frappe.db.rollback()
		self.assertFalse(frappe.db.sql(f"select 1 from `{clip.TABLE}` where asset = %s", assets[2]))
		self.assertEqual(clip.indexed(owner), 2, "a refused report keeps the earlier embedding")
		overview = clip.admin_overview()
		self.assertEqual(overview["model"]["name"], clip.MODEL)
		self.assertIn("Apache-2.0", overview["model"]["licence"])


def signature(name: str) -> bytes:
	"""What the clip worker reports for a photo: its upright picture reduced to 32x32 grey levels."""
	import io

	from PIL import Image, ImageOps

	with Image.open(io.BytesIO(fixture(name))) as img:
		return ImageOps.exif_transpose(img).convert("L").resize((32, 32), Image.Resampling.BOX).tobytes()


class TestDuplicates(Base):
	"""Duplicate review end to end with synthetic photos: real uploads, previews and pixel signatures (from
	the fixtures), simulated embeddings; detection, levels, recommendation, metadata transfer, trash-only
	resolution, undo, "not duplicates", review later, bulk review, stacks and library isolation."""

	def embed(self, asset_id: str, vector, sig: bytes):
		from cloudy_lens import clip

		# Take the job before the live worker can (it may also have it already: its later report is ignored
		# once this one is in), in a fresh snapshot.
		frappe.db.commit()
		frappe.db.sql(
			"""update `tabLens Asset` set clip_state = 'processing', clip_attempts = 1,
			clip_leased_until = now() + interval 15 minute where name = %s""",
			asset_id,
		)
		raw = unit(vector).astype("<f4").tobytes()
		answer = clip.report(
			{
				"results": [
					{
						"asset": asset_id,
						"embedding": base64.b64encode(raw).decode(),
						"signature": base64.b64encode(sig).decode(),
					}
				]
			}
		)
		frappe.db.commit()
		self.assertEqual(answer["accepted"], 1)

	def settle(self, user: str):
		from cloudy_lens import dupes

		frappe.db.commit()
		for _ in range(10):  # a live worker's report may deadlock a run, which then reschedules itself
			if dupes.run(user)["groups"] is not None:
				break
			time.sleep(1)
		frappe.db.commit()

	def test_duplicate_review(self):
		import numpy as np
		from cloudy_lens import clip, dupes

		client, owner = self.person("dupes")
		stranger, stranger_user = self.person("dupesother")
		rng = np.random.default_rng(11)
		base = rng.normal(size=clip.DIM)

		def near(scale):  # cosine distance about scale**2 / 2 from base
			return base + scale * rng.normal(size=clip.DIM)

		files = {
			"photo": ("photo.jpg", "image/jpeg", base),
			"export": ("export.jpg", "image/jpeg", near(0.14)),
			"half": ("half.webp", "image/webp", near(0.1)),
			"burst": ("burst.jpg", "image/jpeg", near(0.25)),
			"plain": ("plain.png", "image/png", rng.normal(size=clip.DIM)),
		}
		ids = {}
		for key, (name, ct, _) in files.items():
			ids[key] = self.upload(client, f"d-{name}", ct, fixture(name))["asset"]["id"]
		for key, (name, _, vector) in files.items():
			self.processed(client, ids[key])
			self.embed(ids[key], vector, signature(name))
		self.settle(owner)

		# Levels: the stripped export and the resized WebP are copies; the burst frame is another shot.
		pairs = {
			frozenset((r.a, r.b)): r.level
			for r in frappe.db.sql(
				f"select a, b, level from `{dupes.PAIRS}` where owner_user = %s", owner, as_dict=True
			)
		}
		self.assertEqual(pairs.get(frozenset((ids["photo"], ids["export"]))), "identical")
		self.assertIn(pairs.get(frozenset((ids["photo"], ids["half"]))), ("identical", "near"))
		self.assertEqual(
			pairs.get(frozenset((ids["photo"], ids["burst"]))), "similar", "a burst is not a copy"
		)
		self.assertNotIn(ids["plain"], {x for p in pairs for x in p})

		overview = client.get("/lens/duplicates").json()
		self.assertEqual(len(overview["groups"]), 1, overview)
		group = overview["groups"][0]
		self.assertEqual((group["level"], group["count"], group["trash_count"]), ("duplicate", 3, 2))
		self.assertEqual(group["keep"], [ids["photo"]])
		self.assertGreater(group["reclaimable"], 0)
		detail = client.get(f"/lens/duplicates/{group['id']}").json()
		by_id = {a["id"]: a for a in detail["items"]}
		self.assertEqual(set(by_id), {ids["photo"], ids["export"], ids["half"]})
		self.assertTrue(by_id[ids["photo"]]["recommended"])
		self.assertIn("original", by_id[ids["photo"]]["reasons"], "the camera original beats the export")
		self.assertEqual(by_id[ids["export"]]["origin"], "export")
		self.assertEqual(by_id[ids["export"]]["similarity"]["match"], "identical")
		self.assertNotIn("embedding", str(detail), "no embeddings or signatures leave the server")
		# Other libraries see nothing of it.
		self.assertEqual(stranger.get(f"/lens/duplicates/{group['id']}").status_code, 404)
		self.assertEqual(stranger.get("/lens/duplicates").json()["groups"], [])

		# The trashed copies' albums and favorite move to the kept copy (preview first).
		album = client.post("/lens/albums", {"title": "Dupes album", "asset_ids": [ids["export"]]}).json()
		client.call("PATCH", f"/lens/assets/{ids['half']}", {"favorite": True})
		keep, trash = [ids["photo"]], [ids["export"], ids["half"]]
		r = client.post(f"/lens/duplicates/{group['id']}/preview", {"keep": keep, "trash": trash})
		self.assertEqual(r.status_code, 200, r.text)
		plan = r.json()
		self.assertEqual((plan["keep"], plan["trash"]), (1, 2))
		self.assertEqual([a["id"] for a in plan["merge"]["albums"]], [album["id"]])
		self.assertTrue(plan["merge"]["favorite"])
		self.assertIsNone(plan["merge"]["location"], "the kept copy has its own location")
		# Every item must be decided, and keeping nothing needs an explicit confirmation.
		r = client.post(f"/lens/duplicates/{group['id']}/resolve", {"keep": keep, "trash": [ids["export"]]})
		self.assertEqual(problem(r)["code"], "group_changed")
		r = client.post(f"/lens/duplicates/{group['id']}/resolve", {"keep": [], "trash": keep + trash})
		self.assertEqual(problem(r)["code"], "keeps_nothing")
		self.assertEqual(
			stranger.post(
				f"/lens/duplicates/{group['id']}/resolve", {"keep": keep, "trash": trash}
			).status_code,
			404,
		)

		r = client.post(f"/lens/duplicates/{group['id']}/resolve", {"keep": keep, "trash": trash})
		self.assertEqual(r.status_code, 200, r.text)
		result = r.json()
		self.assertEqual((result["kept"], result["trashed"]), (1, 2))
		self.assertEqual((result["merged"]["albums"], result["merged"]["favorite"]), (1, True))
		frappe.db.rollback()
		self.assertTrue(frappe.db.exists("Lens Album Item", {"album": album["id"], "asset": ids["photo"]}))
		self.assertEqual(frappe.db.get_value("Lens Asset", ids["photo"], "favorite"), 1)
		self.assertEqual({frappe.db.get_value("Lens Asset", x, "trashed") for x in trash}, {1}, "trash only")
		self.assertEqual(frappe.db.get_value("Lens Duplicate Group", group["id"], "state"), "resolved")
		self.settle(owner)
		self.assertEqual(client.get("/lens/duplicates").json()["groups"], [])
		# Without its copies, the photo and the burst frame are offered as similar shots.
		similar = client.get("/lens/duplicates?level=similar").json()["groups"]
		self.assertEqual(len(similar), 1)
		self.assertEqual(
			set(client.get(f"/lens/duplicates/{similar[0]['id']}").json()["recommended"]),
			{ids["photo"], ids["burst"]},
		)

		# Undo: the copies come back, the merged album and favorite are taken back, the group reopens.
		r = client.post("/lens/duplicates/undo", {"token": result["undo"]})
		self.assertEqual(r.status_code, 200, r.text)
		self.assertEqual(r.json()["restored"], 2)
		frappe.db.rollback()
		self.assertFalse(frappe.db.exists("Lens Album Item", {"album": album["id"], "asset": ids["photo"]}))
		self.assertEqual(frappe.db.get_value("Lens Asset", ids["photo"], "favorite"), 0)
		self.assertEqual({frappe.db.get_value("Lens Asset", x, "trashed") for x in trash}, {0})
		self.assertEqual(
			problem(client.post("/lens/duplicates/undo", {"token": result["undo"]}))["code"], "not_found"
		)
		self.settle(owner)
		groups = client.get("/lens/duplicates").json()["groups"]
		self.assertEqual([(g["id"], g["count"]) for g in groups], [(group["id"], 3)], "same group, same id")

		# Review later keeps the group; "not duplicates" closes it for good (undoable).
		self.assertEqual(
			client.post(f"/lens/duplicates/{group['id']}/state", {"state": "skipped"}).json()["state"],
			"skipped",
		)
		self.assertEqual(client.get("/lens/duplicates").json()["groups"][0]["state"], "skipped")
		dismissed = client.post(f"/lens/duplicates/{group['id']}/state", {"state": "dismissed"}).json()
		self.settle(owner)
		self.assertEqual(client.get("/lens/duplicates").json()["groups"], [])
		frappe.db.rollback()
		self.assertTrue(
			frappe.db.sql(f"select 1 from `{dupes.PAIRS}` where owner_user = %s and dismissed = 1", owner)
		)
		client.post("/lens/duplicates/undo", {"token": dismissed["undo"]})
		self.settle(owner)
		groups = client.get("/lens/duplicates").json()["groups"]
		self.assertEqual(len(groups), 1)

		# Bulk review with the recommendations, then undo of the whole batch.
		bulk = client.post("/lens/duplicates/bulk", {"ids": [groups[0]["id"]], "mode": "recommended"}).json()
		self.assertEqual((bulk["resolved"], bulk["trashed"]), (1, 2))
		client.post("/lens/duplicates/undo", {"token": bulk["undo"]})
		frappe.db.rollback()
		self.assertEqual({frappe.db.get_value("Lens Asset", x, "trashed") for x in trash}, {0})

		# Nothing in another library was touched, and nothing was deleted.
		self.assertEqual(frappe.db.count("Lens Asset", {"owner_user": owner}), 5)
		self.assertEqual(frappe.db.count("Lens Duplicate Group", {"owner_user": stranger_user}), 0)
		self.assertTrue(client.get("/lens/utilities").json()["items"] >= 5)

	def test_stacks_and_large_files(self):
		client, _ = self.person("stacks")
		other, _ = self.person("stacksother")
		ids = [
			self.upload(client, f"st-{n}", ct, fixture(n))["asset"]["id"]
			for n, ct in (
				("photo.jpg", "image/jpeg"),
				("burst.jpg", "image/jpeg"),
				("plain.png", "image/png"),
			)
		]
		for i in ids:
			self.processed(client, i)
		month = client.get(f"/lens/assets/{ids[0]}").json()["taken_at"][:7]
		r = client.post("/lens/stacks", {"ids": ids[:2], "cover": ids[0]})
		self.assertEqual(r.status_code, 201, r.text)
		stack = r.json()
		self.assertEqual((stack["count"], stack["cover"], stack["items"][0]["id"]), (2, ids[0], ids[0]))
		timeline = self.ids(client, month)
		self.assertIn(ids[0], timeline)
		self.assertNotIn(ids[1], timeline, "the timeline shows the cover only")
		item = next(
			a
			for a in client.get(f"/lens/timeline/{month}?view=timeline").json()["items"]
			if a["id"] == ids[0]
		)
		self.assertEqual(item["stack"]["count"], 2)
		# Other libraries cannot see or change it.
		self.assertEqual(other.get(f"/lens/stacks/{stack['id']}").status_code, 404)
		self.assertEqual(other.post("/lens/stacks", {"ids": ids[:2]}).status_code, 404)
		# A new cover; trashing the cover hands over; restoring keeps it in the stack.
		self.assertEqual(
			client.call("PATCH", f"/lens/stacks/{stack['id']}", {"cover": ids[1]}).json()["cover"], ids[1]
		)
		self.assertIn(ids[1], self.ids(client, month))
		client.post("/lens/assets/bulk", {"ids": [ids[1]], "action": "trash"})
		self.assertIn(ids[0], self.ids(client, month), "the remaining member stands for the stack")
		client.post("/lens/assets/bulk", {"ids": [ids[1]], "action": "restore"})
		self.assertEqual(client.get(f"/lens/stacks/{stack['id']}").json()["count"], 2)
		# Adding a third item through a new stack merges; removing down to one dissolves the stack.
		merged = client.post("/lens/stacks", {"ids": [ids[2], ids[0]]}).json()
		self.assertEqual((merged["id"], merged["count"]), (stack["id"], 3))
		left = client.post(f"/lens/stacks/{stack['id']}/remove", {"ids": [ids[2], ids[1]]}).json()
		self.assertIsNone(left["stack"])
		self.assertTrue(
			set(ids[:2]) <= set(self.ids(client, month)), "out of the stack, back in the timeline"
		)
		frappe.db.rollback()
		self.assertFalse(frappe.db.exists("Lens Stack", stack["id"]))
		# Unstack: nothing about the members changes but the grouping, and only the owner can do it.
		again = client.post("/lens/stacks", {"ids": ids[:2]}).json()
		client.call("PATCH", f"/lens/assets/{ids[1]}", {"favorite": True, "description": "kept"})
		album = client.post("/lens/albums", {"title": "Stacked", "asset_ids": [ids[1]]}).json()["id"]
		frappe.db.rollback()  # read what the server committed, not this connection's older snapshot
		kept = ["ref", "blob", "sha256", "size", "taken_at", "favorite", "description"]
		before = frappe.db.get_value("Lens Asset", ids[1], kept, as_dict=True)
		self.assertEqual((before.favorite, before.description), (1, "kept"))
		self.assertEqual(other.call("DELETE", f"/lens/stacks/{again['id']}").status_code, 404)
		self.assertEqual(client.call("DELETE", f"/lens/stacks/{again['id']}").json()["unstacked"], 2)
		self.assertTrue(set(ids[:2]) <= set(self.ids(client, month)))
		frappe.db.rollback()
		after = frappe.db.get_value("Lens Asset", ids[1], kept, as_dict=True)
		self.assertEqual(after, before)
		in_album = client.get(f"/lens/timeline/{month}?view=album&album={album}").json()["items"]
		self.assertIn(ids[1], [a["id"] for a in in_album], "still in its album")
		self.assertEqual(client.get(f"/lens/assets/{ids[1]}").json()["description"], "kept")

		# Large files: largest first, Live Photo motion parts counted, only the caller's.
		large = client.get("/lens/large-files").json()
		sizes = [a["total_size"] for a in large["items"]]
		self.assertEqual(sizes, sorted(sizes, reverse=True))
		self.assertEqual(set(a["id"] for a in large["items"]), set(ids))
		self.assertEqual(other.get("/lens/large-files").json()["items"], [])


class TestManualFaces(Base):
	"""Faces drawn by the user: assignment, "not a face", undo, rescans, the worker's thumbnail."""

	def test_manual_faces(self):
		from cloudy_lens import faces as service

		client, owner = self.person("manualfaces")
		stranger, _ = self.person("manualother")
		a = self.upload(client, "m1.jpg", "image/jpeg", fixture("photo.jpg"))["asset"]
		self.processed(client, a["id"])
		wait_state(a["id"], "faces_state")
		base = len(client.get(f"/lens/assets/{a['id']}/faces").json()["faces"])
		box = [0.3, 0.2, 0.5, 0.45]

		# Draw a face for a new person, then undo: face and person are gone.
		r = client.post(f"/lens/assets/{a['id']}/faces", {"box": box, "name": "Dora"})
		self.assertEqual(r.status_code, 200, r.text)
		added = r.json()
		self.assertEqual(added["face"]["person"]["name"], "Dora")
		self.assertTrue(added["face"]["manual"])
		dora = added["face"]["person"]["id"]
		self.assertEqual(client.post("/lens/faces/undo", {"token": added["undo"]}).status_code, 200)
		self.assertEqual(len(client.get(f"/lens/assets/{a['id']}/faces").json()["faces"]), base)
		self.assertEqual(client.get(f"/lens/people/{dora}").status_code, 404)
		self.assertEqual(client.post("/lens/faces/undo", {"token": added["undo"]}).status_code, 404, "once")

		# Draw one without a name; mark it "not a face" and undo that.
		face = client.post(f"/lens/assets/{a['id']}/faces", {"box": box}).json()["face"]
		rejected = client.post("/lens/faces/reject", {"faces": [face["id"]]}).json()
		ids = [f["id"] for f in client.get(f"/lens/assets/{a['id']}/faces").json()["faces"]]
		self.assertNotIn(face["id"], ids)
		client.post("/lens/faces/undo", {"token": rejected["undo"]})
		ids = [f["id"] for f in client.get(f"/lens/assets/{a['id']}/faces").json()["faces"]]
		self.assertIn(face["id"], ids)

		# A scan never removes a drawn face, and tells the worker to keep its thumbnail.
		frappe.db.rollback()
		frappe.db.set_value("Lens Asset", a["id"], "faces_state", "processing")
		answer = service.report({"asset": a["id"], "faces": []})
		frappe.db.commit()
		self.assertTrue(answer["accepted"])
		self.assertTrue(frappe.db.exists("Lens Face", face["id"]))

		# The live face worker makes the drawn face's thumbnail (crop job, contract 2).
		deadline = time.monotonic() + 120
		thumb = None
		while time.monotonic() < deadline and not thumb:
			frappe.db.rollback()
			thumb = frappe.db.get_value("Lens Face", face["id"], "thumb")
			time.sleep(1)
		self.assertTrue(thumb, "thumbnail made for the drawn face")
		link = next(
			f for f in client.get(f"/lens/assets/{a['id']}/faces").json()["faces"] if f["id"] == face["id"]
		)["thumb"]
		r = client.raw("GET", link)
		self.assertEqual((r.status_code, r.headers["Content-Type"]), (200, "image/webp"))

		# Validation and isolation.
		self.assertEqual(
			client.post(f"/lens/assets/{a['id']}/faces", {"box": [0.5, 0.5, 0.4, 0.6]}).status_code, 400
		)
		self.assertEqual(stranger.post(f"/lens/assets/{a['id']}/faces", {"box": box}).status_code, 404)
		self.assertEqual(stranger.post("/lens/faces/reject", {"faces": [face["id"]]}).status_code, 404)
		self.assertEqual(stranger.post("/lens/faces/undo", {"token": rejected["undo"]}).status_code, 404)
		self.assertTrue(owner)


def wait_ocr(asset_id: str, timeout: int = 180):
	"""The live OCR worker reads synthetic photos too: wait until it is done with this one."""
	wait_state(asset_id)
	deadline = time.monotonic() + timeout
	while time.monotonic() < deadline:
		if frappe.db.get_value("Lens Asset", asset_id, "ocr_state") in ("done", "failed"):
			break
		frappe.db.rollback()
		time.sleep(1)
	frappe.db.commit()


class TestExploreAndSearch(Base):
	"""The shared filter contract, search modes (OCR through simulated worker reports), descriptions,
	folders, Explore, Recently added and the places directory, each limited to its own library."""

	def read_text(self, asset_id: str, lines: list[str]):
		from cloudy_lens import ocr

		wait_ocr(asset_id)
		frappe.db.set_value(
			"Lens Asset",
			asset_id,
			{"ocr_state": "processing", "ocr_leased_until": "2999-01-01 00:00:00", "ocr_attempts": 1},
		)
		box = [0.1, 0.1, 0.9, 0.1, 0.9, 0.2, 0.1, 0.2]
		answer = ocr.report(
			{
				"results": [
					{"asset": asset_id, "lines": [{"text": t, "score": 0.9, "box": box} for t in lines]}
				]
			}
		)
		frappe.db.commit()
		self.assertEqual(answer["accepted"], 1)

	def test_explore_and_search(self):
		from cloudy_lens import ocr

		ids = lambda r: [a["id"] for a in r.json()["items"]]  # noqa: E731
		client, _ = self.person("explore")
		stranger, other = self.person("exploreother")
		geneva = self.upload(client, "geneva-lake.jpg", "image/jpeg", fixture("photo.jpg"))["asset"]["id"]
		plain = self.upload(
			client, "scan.png", "image/png", fixture("plain.png"), folder="Trips/../2024 Summer/./"
		)["asset"]["id"]
		third = self.upload(client, "third.jpg", "image/jpeg", fixture("similar.jpg"))["asset"]["id"]
		theirs = self.upload(stranger, "theirs.png", "image/png", fixture("plain.png"))["asset"]["id"]
		for a in (geneva, plain, third):
			self.processed(client, a)
		self.processed(stranger, theirs)
		# The third photo's location is removed (a correction): it counts as without a location everywhere.
		r = client.post("/lens/assets/location", {"ids": [third], "mode": "remove"})
		self.assertEqual(r.json().get("changed"), 1, r.text)

		# Normalisation: case, Latin accents, Arabic marks and letter forms.
		self.assertEqual(ocr.normalise("CAF\u00c9 de la Gare!"), "cafe de la gare")
		library = "\u0645\u0643\u062a\u0628\u0629 \u062c\u0627\u0645\u0639\u0629"
		marked = "\u0645\u064e\u0643\u0652\u062a\u064e\u0628\u064e\u0629 \u062c\u0627\u0645\u0640\u0639\u0629"
		self.assertEqual(ocr.normalise(marked), ocr.normalise(library))
		self.assertEqual(ocr.normalise("\u0623\u062d\u0645\u062f"), ocr.normalise("\u0627\u062d\u0645\u062f"))

		# Text in photos (simulated reports), searchable in the owner's library only.
		self.read_text(geneva, ["Caf\u00e9 de la Gare", "Ticket 2045"])
		self.read_text(plain, [marked])
		self.read_text(theirs, ["Cafe secret"])
		# The third photo has no text: its report too, so "pending" does not depend on the live worker.
		self.read_text(third, [])
		search = lambda c, q: c.get("/lens/search?mode=ocr&q=" + quote(q))  # noqa: E731
		self.assertEqual(ids(search(client, "cafe")), [geneva])
		self.assertEqual(ids(search(client, "CAF\u00c9 gare")), [geneva], "every word, any accent")
		self.assertEqual(ids(search(client, '"de la gare"')), [geneva], "a quoted phrase")
		self.assertEqual(ids(search(client, "2045")), [geneva])
		self.assertEqual(ids(search(client, "de")), [geneva], "short words too")
		self.assertEqual(ids(search(client, "gare secret")), [], "all words must match")
		self.assertEqual(ids(search(client, library)), [plain], "Arabic without marks finds marked text")
		self.assertEqual(ids(search(stranger, "cafe")), [theirs], "another library sees only its own")
		page = search(client, "cafe").json()
		self.assertEqual((page["mode"], page["total"], page["pending"]), ("ocr", 1, 0))
		detail = client.get(f"/lens/assets/{geneva}").json()
		self.assertEqual(
			[x["text"] for x in detail["text"]["lines"]], ["Caf\u00e9 de la Gare", "Ticket 2045"]
		)
		self.assertEqual(stranger.get(f"/lens/assets/{geneva}").status_code, 404)
		self.assertEqual(ocr.text_of(other, geneva), None)

		# Descriptions: edited by the owner, searchable, length-limited.
		r = client.call("PATCH", f"/lens/assets/{third}", {"description": "  Birthday at the lake  "})
		self.assertEqual(r.status_code, 200, r.text)
		self.assertEqual(client.get(f"/lens/assets/{third}").json()["description"], "Birthday at the lake")
		self.assertEqual(ids(client.get("/lens/search?mode=description&q=birthday%20lake")), [third])
		self.assertEqual(
			client.call("PATCH", f"/lens/assets/{third}", {"description": "x" * 2001}).status_code, 400
		)
		self.assertEqual(
			stranger.call("PATCH", f"/lens/assets/{third}", {"description": "mine"}).status_code, 404
		)

		# File names and folders: the folder is the owner's label, cleaned, never a server path.
		self.assertEqual(ids(client.get("/lens/search?mode=filename&q=lake")), [geneva])
		self.assertEqual(client.get(f"/lens/assets/{plain}").json()["folder"], "Trips/2024 Summer")
		self.assertEqual(ids(client.get("/lens/search?mode=path&q=summer")), [plain])
		self.assertNotIn("/srv", str(client.get(f"/lens/assets/{plain}").json()))

		# The filter contract: validation, kinds, camera, location, albums, people.
		for bad in (
			"mode=sql",
			"kind=gif",
			"sort=random",
			"archive=maybe",
			"people=x",
			"album=1",
			"from=2024-13-01",
		):
			self.assertEqual(client.get(f"/lens/search?{bad}").status_code, 400, bad)
		by_camera = ids(client.get("/lens/search?model=Cam%201"))
		self.assertIn(geneva, by_camera)
		self.assertNotIn(plain, by_camera, "a PNG without camera data")
		self.assertEqual(sorted(ids(client.get("/lens/search?location=without"))), sorted([plain, third]))
		self.assertEqual(ids(client.get("/lens/search?kind=live")), [])
		album = client.post("/lens/albums", {"title": "Lake", "asset_ids": [third]}).json()
		self.assertEqual(ids(client.get(f"/lens/search?album={album['id']}")), [third])
		self.assertNotIn(third, ids(client.get("/lens/search?no_album=1")))
		self.assertEqual(ids(stranger.get(f"/lens/search?album={album['id']}")), [], "not their album")
		missing = "00000000-0000-0000-0000-000000000000"
		self.assertEqual(ids(client.get(f"/lens/search?people={missing}")), [])
		total = client.get("/lens/search?sort=added").json()
		self.assertEqual(
			([a["id"] for a in total["items"]], total["total"]),
			([third, plain, geneva], 3),
			"newest added first",
		)

		# Places: the photo's place by country, region and city, then the directory and Explore.
		deadline = time.monotonic() + 60
		while not client.get("/lens/places/directory").json()["places"] and time.monotonic() < deadline:
			time.sleep(1)
		directory = client.get("/lens/places/directory").json()
		self.assertEqual(
			[(p["key"], p["count"]) for p in directory["places"]], [("CH|Geneva|Geneva", 1)], directory
		)
		self.assertTrue(directory["places"][0]["thumb"])
		self.assertEqual(stranger.get("/lens/places/directory").json(), {"places": [], "total": 0})
		self.assertEqual(ids(client.get("/lens/search?country=CH&region=Geneva&city=Geneva")), [geneva])
		self.assertEqual(ids(client.get("/lens/search?country=-")), [], "located without a country name")
		options = client.get("/lens/search/options").json()
		self.assertIn("Cam 1", str(options["cameras"]))
		self.assertNotIn("Cam 1", str(stranger.get("/lens/search/options").json()))
		explore = client.get("/lens/explore").json()
		self.assertEqual([p["key"] for p in explore["places"]], ["CH|Geneva|Geneva"])
		self.assertEqual([a["id"] for a in explore["recent"]], [third, plain, geneva])
		self.assertEqual(explore["people"], [], "no named people yet")
		self.assertEqual([a["id"] for a in stranger.get("/lens/explore").json()["recent"]], [theirs])
		recent = client.get("/lens/recent").json()
		self.assertEqual(([a["id"] for a in recent["items"]], recent["next"]), ([third, plain, geneva], None))
		self.assertTrue(all(a["added_at"] for a in recent["items"]))

		# Deleting a photo removes its text; the worker contract keeps outdated workers out.
		client.post("/lens/assets/bulk", {"ids": [geneva], "action": "trash"})
		self.assertEqual(ids(search(client, "cafe")), [], "trashed photos are not found")
		client.post("/lens/assets/bulk", {"ids": [geneva], "action": "delete"})
		frappe.db.rollback()
		self.assertFalse(frappe.db.sql(f"select 1 from `{ocr.TABLE}` where asset = %s", geneva))
		outdated = ocr.claim({"worker": "test-ocr-old", "contract": 0, "tasks": ["ocr"]})
		self.assertEqual((outdated["jobs"], outdated.get("outdated")), ([], True))
		overview = ocr.admin_overview()
		self.assertIn("Apache-2.0", overview["model"]["licence"])
		self.assertNotIn("Caf", str(overview), "no extracted text in Administration")

	def tearDown(self):
		from cloudy_core.storage import workers

		for key in list((frappe.cache.hgetall(workers.REGISTRY) or {}).keys()):
			if ":test-" in str(key):
				frappe.cache.hdel(workers.REGISTRY, key)
		super().tearDown()


class TestWorkerContracts(Base):
	"""Workers older than Core get no work; unknown jobs go back untouched; a re-derive keeps the
	playback copy and hover preview (D-081)."""

	def tearDown(self):
		# The fake workers of this test must not linger in Administration (listed for 15 minutes).
		from cloudy_core.storage import workers

		for key in list((frappe.cache.hgetall(workers.REGISTRY) or {}).keys()):
			if ":test-" in str(key):
				frappe.cache.hdel(workers.REGISTRY, key)
		super().tearDown()

	def test_contracts(self):
		from cloudy_core.storage import media, workers

		self.assertEqual(media.claim(1, "test-old-worker", "derive"), [], "no contract: no work")
		entry = next(w for w in workers.listing() if w["worker"] == "test-old-worker")
		self.assertEqual(entry["status"], "outdated")
		self.assertEqual(media.claim(1, "test-partial", "play", contract=2, tasks=["derive"]), [])

		client, _ = self.person("contracts")
		clip = self.upload(client, "c.mp4", "video/mp4", fixture("clip.mp4"))["asset"]
		self.processed(client, clip["id"])
		blob = frappe.db.get_value("Lens Asset", clip["id"], "blob")
		frappe.db.rollback()
		# A job given back is not charged an attempt and waits for a compatible worker.
		frappe.db.set_value(
			"Cloudy Media Item",
			blob,
			{"motion": "processing", "motion_attempts": 1, "motion_leased_until": None},
		)
		media.release(blob, "motion", "test-old-worker", "derive")
		self.assertEqual(
			frappe.db.get_value("Cloudy Media Item", blob, ["motion", "motion_attempts"]), ("pending", 0)
		)
		# A re-derive keeps derivatives of other tasks.
		frappe.db.set_value(
			"Cloudy Media Item",
			blob,
			{
				"state": "processing",
				"variants": "thumb,preview,play,motion",
				"playback": "ready",
				"motion": "ready",
			},
		)
		media.done(
			blob,
			{"width": 64, "height": 48, "duration": 2, "variants": ["thumb", "preview"], "playable": False},
		)
		item = frappe.db.get_value(
			"Cloudy Media Item", blob, ["variants", "playback", "motion"], as_dict=True
		)
		frappe.db.commit()
		self.assertEqual(set(item.variants.split(",")), {"thumb", "preview", "play", "motion"})
		self.assertEqual((item.playback, item.motion), ("ready", "ready"))

		# Full metadata ("meta", contract 3): only for workers that declare it, kept to known keys, and
		# released untouched by older ones.
		import json

		allowed = workers.check_in("media", "test-contract2", 2, ["derive", "play", "motion", "doc", "meta"])
		self.assertNotIn("meta", allowed, "a contract-2 worker never gets metadata jobs")
		frappe.db.set_value(
			"Cloudy Media Item", blob, {"meta": "pending", "meta_attempts": 0, "motion": "ready"}
		)
		frappe.db.commit()
		jobs = []
		for _ in range(50):  # other items may wait for their metadata too: take jobs until this one comes
			jobs = media._claim_meta(frappe.utils.now_datetime())
			if jobs and jobs[0]["job"] == blob:
				break
			if jobs:
				media.release(jobs[0]["job"], "meta", "test-meta", "derive")
			else:  # the live media worker took it first: hand it back to this test
				frappe.db.set_value("Cloudy Media Item", blob, {"meta": "pending", "meta_leased_until": None})
				frappe.db.commit()
		self.assertTrue(jobs and jobs[0]["job"] == blob and jobs[0]["task"] == "meta", jobs)
		media.meta_done(
			blob, {"make": "Synthetic", "iso": 100, "frame_rate": 25.0, "secret_path": "/x", "flag": True}
		)
		stored = json.loads(frappe.db.get_value("Cloudy Media Item", blob, "exif"))
		self.assertEqual(
			stored, {"make": "Synthetic", "iso": 100, "frame_rate": 25.0}, "unknown keys are dropped"
		)
		self.assertEqual(frappe.db.get_value("Cloudy Media Item", blob, "meta"), "ready")
		frappe.db.commit()

		# Gallery tiles ("tile", contract 4): the variant is added, and nothing is analysed again (the
		# picture did not change).
		self.assertNotIn("tile", workers.check_in("media", "test-contract3", 3, ["derive", "meta", "tile"]))
		asset = frappe.db.get_value(
			"Lens Asset", {"blob": blob}, ["name", "faces_state", "clip_state"], as_dict=True
		)
		frappe.db.set_value("Cloudy Media Item", blob, {"tile": "processing", "tile_attempts": 1})
		media.tile_done(blob)
		item = frappe.db.get_value("Cloudy Media Item", blob, ["tile", "variants"], as_dict=True)
		self.assertEqual(item.tile, "ready")
		self.assertIn("tile", item.variants.split(","))
		self.assertEqual(
			frappe.db.get_value("Lens Asset", asset.name, ["faces_state", "clip_state"]),
			(asset.faces_state, asset.clip_state),
		)
		frappe.db.commit()
		view = client.get(f"/lens/assets/{asset.name}").json()
		self.assertTrue(view["tile"], "listings link the tile")


class TestRules(Base):
	def test_access_and_validation(self):
		client, _ = self.person()
		drive_only, _ = self.person("driveonly", apps=("drive",))
		self.assertEqual(problem(drive_only.get("/lens/timeline"))["code"], "app_access_denied")
		r = client.post(
			"/lens/uploads", {"filename": "notes.pdf", "size": 10, "content_type": "application/pdf"}
		)
		self.assertEqual(problem(r)["code"], "unsupported_media")
		r = client.post("/lens/albums", {"title": "   "})
		self.assertEqual(r.status_code, 400)
		self.assertEqual(client.get("/lens/timeline?view=album").status_code, 404)
		self.assertEqual(client.get("/lens/timeline?view=bogus").status_code, 400)
		# The worker protocol is internal: not reachable with a user session.
		self.assertIn(
			client.post("/internal/media/claim", {"limit": 1, "worker": "x"}).status_code, (401, 403, 404)
		)
		self.assertIn(
			client.raw("GET", "/transfer/derived/c1.e30.AAAA").status_code,
			(403,),
			"forged derived links are refused",
		)


if __name__ == "__main__":
	unittest.main()
