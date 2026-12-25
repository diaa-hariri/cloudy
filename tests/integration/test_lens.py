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
import struct
import time
import unittest
import uuid
from urllib.parse import quote

import frappe
import requests
from cloudy_core.storage import workers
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


def as_whatsapp(data: bytes) -> bytes:
	"""The same video with the header WhatsApp writes: its brands, no handler name (every offset stays)."""
	size = int.from_bytes(data[:4], "big")
	head = (24).to_bytes(4, "big") + b"ftypmp42" + bytes(4) + b"mp42isom"
	return head + (size - 24).to_bytes(4, "big") + b"free" + bytes(size - 32) + data[size:].replace(b"VideoHandler", bytes(12))


def mp4_video(data: bytes) -> dict:
	"""The video track of an MP4: shown size and whether its matrix is upright (tkhd), its colour transfer
	(colr nclx: 1 is BT.709, 18 HLG) and whether x264 encoded it (its SEI note)."""
	facts = {"size": None, "upright": None, "transfer": None, "x264": b"x264 - core" in data}
	at = 0
	while (at := data.find(b"tkhd", at) + 1) > 0:
		box = at - 1
		v1 = data[box + 4] == 1
		matrix = box + 4 + 4 + (32 if v1 else 20) + 16
		w, h = struct.unpack(">II", data[matrix + 36 : matrix + 44])
		if w:
			a, b = struct.unpack(">ii", data[matrix : matrix + 8])
			facts["size"], facts["upright"] = (w >> 16, h >> 16), (a, b) == (0x10000, 0)
	if (c := data.find(b"colrnclx")) >= 0:
		facts["transfer"] = struct.unpack(">H", data[c + 10 : c + 12])[0]
	return facts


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

		# Older formats: thumbnails, then a converted copy; the original is kept byte for byte. The DVD title
		# (720x576, 16:9, interlaced) is shown at its real shape.
		for name, ctype, size in (
			("legacy.avi", "video/x-msvideo", (320, 240)),
			("legacy.wmv", "video/x-ms-wmv", (320, 240)),
			("legacy.vob", "video/mpeg", (1024, 576)),
		):
			data = fixture(name)
			old = self.upload(client, name, ctype, data)
			v = self.processed(client, old["asset"]["id"])
			self.assertEqual((v["kind"], (v["width"], v["height"])), ("video", size), name)
			self.assertAlmostEqual(v["duration"], 2.0, delta=0.3, msg=name)
			self.assertEqual(client.raw("GET", v["thumb"]).status_code, 200, name)
			deadline = time.monotonic() + PROCESS_TIMEOUT
			while (detail := client.get(f"/lens/assets/{v['id']}").json())["playback"] in (
				"pending",
				"processing",
			):
				self.assertLess(time.monotonic(), deadline, f"{name}: conversion")
				time.sleep(1)
			self.assertEqual(detail["playback"], "ready", name)
			r = client.raw("GET", detail["play"], headers={"Range": "bytes=0-11"})
			self.assertEqual(
				(r.status_code, r.headers["Content-Type"], r.content[4:8]), (206, "video/mp4", b"ftyp")
			)
			r = client.raw("GET", client.get(f"/lens/assets/{v['id']}/original").headers["Location"])
			self.assertEqual(
				hashlib.sha256(r.content).hexdigest(), hashlib.sha256(data).hexdigest(), f"{name} kept"
			)

		# iPhone HDR (HEVC 10-bit HLG, 60 fps), upright and turned: an SDR copy (BT.709), upright, on the GPU
		# when the media worker has one (D-170: every HDR video fell back to software once).
		gpu = any(
			e.get("family") == "media" and "+vaapi" in (e.get("version") or "")
			for e in (frappe.cache.hgetall(workers.REGISTRY) or {}).values()
		)
		for name, shown in (("hdr.mov", (640, 360)), ("hdr-turned.mov", (360, 640))):
			data = fixture(name)
			hdr = self.upload(client, name, "video/quicktime", data)
			v = self.processed(client, hdr["asset"]["id"])
			deadline = time.monotonic() + PROCESS_TIMEOUT
			while (detail := client.get(f"/lens/assets/{v['id']}").json())["playback"] in (
				"pending",
				"processing",
			):
				self.assertLess(time.monotonic(), deadline, f"{name}: conversion")
				time.sleep(1)
			self.assertEqual(detail["playback"], "ready", name)
			copy = client.raw("GET", detail["play"]).content
			facts = mp4_video(copy)
			self.assertEqual((facts["size"], facts["upright"], facts["transfer"]), (shown, True, 1), name)
			if gpu:
				self.assertFalse(facts["x264"], f"{name}: encoded on the GPU")
			r = client.raw("GET", client.get(f"/lens/assets/{v['id']}/original").headers["Location"])
			self.assertEqual(
				hashlib.sha256(r.content).digest(), hashlib.sha256(data).digest(), f"{name} kept"
			)

		# One video frame with longer audio (as some phones write): the poster falls back to that frame.
		still = self.upload(client, "still.mov", "video/quicktime", fixture("still.mov"))
		self.assertTrue(self.processed(client, still["asset"]["id"])["thumb"])

		# BMP: decoded by ffmpeg's bitmap decoder only, then the normal image path.
		bmp = self.upload(client, "scan.bmp", "image/bmp", fixture("photo.bmp"))
		done = self.processed(client, bmp["asset"]["id"])
		self.assertTrue(done["thumb"] and done["preview"])
		self.assertEqual((done["width"], done["height"]), (320, 240))
		self.assertNotIn(
			b"ICCP", client.raw("GET", done["preview"]).content[:64], "no profile: sRGB, stripped"
		)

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


class TestWideColour(Base):
	def test_avi_from_an_iphone(self):
		"""iOS calls AVI `video/avi`: backed up like any video, once, and kept byte for byte (server 1.5.0)."""
		client, address = self.person("avi")
		data, source = fixture("legacy.avi"), "ios:AVI1.L0.001"
		first = self.upload(client, "IMG_0042.AVI", "video/avi", data, source=source, taken_hint="2009-05-06T07:08:09Z")
		v = self.processed(client, first["asset"]["id"])
		self.assertEqual((v["kind"], v["content_type"], v["size"]), ("video", "video/x-msvideo", len(data)))
		self.assertEqual(client.raw("GET", v["thumb"]).status_code, 200)
		self.assertIn(v["id"], [a["id"] for a in client.get("/lens/recent").json()["items"]])
		# Sent again (the item an older server refused, or an answer that was lost): the same asset.
		for name in ("video/avi", "video/x-msvideo"):
			again = client.post(
				"/lens/uploads",
				{"filename": "IMG_0042.AVI", "size": len(data), "content_type": name, "source": source, "sha256": hashlib.sha256(data).hexdigest()},
			).json()
			self.assertEqual((again["status"], again["asset"]["id"]), ("duplicate", v["id"]), name)
		late = self.upload(client, "IMG_0042.AVI", "video/avi", data, with_sha=False, source=source)
		self.assertEqual((late["status"], late["asset"]["id"]), ("duplicate", v["id"]))
		s.fresh()
		self.assertEqual(frappe.db.count("Lens Asset", {"owner_user": address}), 1)
		# The original, with what a client needs to prove it is whole.
		link = client.post(f"/lens/assets/{v['id']}/download", {}).json()
		self.assertEqual((link["size"], link["sha256"]), (len(data), hashlib.sha256(data).hexdigest()))
		got = client.raw("GET", link["url"])
		self.assertEqual((got.content, got.headers["Content-Type"]), (data, "video/x-msvideo"))
		half = client.raw("GET", link["url"], headers={"Range": f"bytes={len(data) // 2}-", "If-Match": got.headers["ETag"]})
		self.assertEqual((half.status_code, half.content), (206, data[len(data) // 2 :]))
		self.assertEqual(client.raw("GET", link["url"], headers={"Range": "bytes=0-9", "If-Match": '"other"'}).status_code, 412)
		# Someone else neither sees nor fetches it.
		other, _ = self.person("avi-other")
		self.assertEqual(other.post(f"/lens/assets/{v['id']}/download", {}).status_code, 404)

		# A codec nothing here can read: no picture, but the backup is accepted and the file is whole.
		odd = data
		for codec in (b"FMP4", b"XVID", b"DIVX", b"DX50", b"mp4v", b"MJPG"):
			odd = odd.replace(codec, b"ZZZZ")
		self.assertNotEqual(odd, data)
		kept = self.upload(client, "old-camera.avi", "video/avi", odd)
		deadline = time.monotonic() + PROCESS_TIMEOUT
		while (d := client.get(f"/lens/assets/{kept['asset']['id']}").json())["processing"] in ("pending", "processing"):
			self.assertLess(time.monotonic(), deadline, d)
			time.sleep(1)
		link = client.post(f"/lens/assets/{d['id']}/download", {}).json()
		self.assertEqual(client.raw("GET", link["url"]).content, odd)

		# The check on types is as strict as before.
		for name in ("application/x-msdownload", "text/html", "video/avi-x", "application/avi"):
			r = client.post("/lens/uploads", {"filename": "x.avi", "size": 10, "content_type": name})
			self.assertEqual((r.status_code, r.json()["code"]), (415, "unsupported_media"), name)

	def test_display_p3_photos_keep_their_colours(self):
		"""D-181: a Display P3 photo (as iPhones write them) keeps its profile in its preview and thumbnail
		(WebP ICCP chunk), so browsers show its real colours instead of a washed-out version."""
		client, _ = self.person("widecolour")
		p3 = self.processed(
			client, self.upload(client, "p3.jpg", "image/jpeg", fixture("p3.jpg"))["asset"]["id"]
		)
		for variant in ("preview", "thumb"):
			head = client.raw("GET", p3[variant]).content[:64]
			self.assertEqual((head[:4], head[8:16]), (b"RIFF", b"WEBPVP8X"), variant)
			self.assertIn(b"ICCP", head, f"{variant} keeps the Display P3 profile")

	def test_older_previews_are_made_again_with_their_profile(self):
		"""D-181 refresh: a photo processed before contract 10 has its preview, thumbnail and tile made again by
		the "recolour" task; it stays ready throughout and nothing is analysed again."""
		from cloudy_core.storage import media

		client, _ = self.person("recolour")
		asset = self.upload(client, "p3.jpg", "image/jpeg", fixture("p3.jpg"))["asset"]["id"]
		self.processed(client, asset)
		item = frappe.db.get_value("Lens Asset", asset, "blob")
		deadline = time.time() + 120  # the profile is known once the idle lane has read the metadata
		while time.time() < deadline:
			frappe.db.rollback()
			if frappe.db.get_value("Cloudy Media Item", item, "meta") == "ready":
				break
			time.sleep(1)
		before = frappe.db.get_value(
			"Cloudy Media Item", item, ["modified", "thumbhash", "variants"], as_dict=True
		)
		plan = media.queue_recolour(items=[item])
		self.assertEqual((plan["candidates"], plan["queued"]), (1, 0), plan)  # a dry run changes nothing
		self.assertEqual(plan["profiles"][0][1], 1)
		self.assertEqual(media.queue_recolour(items=[item], dry_run=False)["queued"], 1)
		frappe.db.commit()
		deadline = time.time() + 120
		state = None
		while time.time() < deadline:
			frappe.db.rollback()
			state = frappe.db.get_value(
				"Cloudy Media Item", item, ["tile", "state", "modified", "variants"], as_dict=True
			)
			if state.tile == "ready":
				break
			self.assertEqual(state.state, "ready")  # links stay valid while it is redone
			time.sleep(1)
		self.assertEqual(state.tile, "ready", "the recolour job ran")
		self.assertEqual(
			(state.modified, state.variants), (before.modified, before.variants), "nothing else changed"
		)
		self.assertTrue(frappe.db.get_value("Cloudy Media Item", item, "thumbhash"))
		head = client.raw("GET", self.processed(client, asset)["preview"]).content[:64]
		self.assertIn(b"ICCP", head)
		self.assertEqual(media.queue_recolour(items=[item], before=str(before.modified))["candidates"], 0)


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
		self.assertEqual(
			places["places"][places["points"][0][4]], ["Geneva", "Geneva", "CH", "CH|Geneva|Geneva"]
		)
		self.assertEqual((places["counts"]["located"], places["counts"]["unlocated"]), (1, 0))
		cities = owner_client.get("/lens/places/collections").json()
		self.assertEqual([(c["country"], c["count"]) for c in cities["countries"]], [("CH", 1)])
		self.assertEqual([(c["name"], c["count"]) for c in cities["cities"]], [("Geneva", 1)])
		self.assertEqual(ids(owner_client.get("/lens/search?country=CH&place=Geneva")), [photo["id"]])
		# Names in the reader's language (GeoNames alternate names); the key stays the stored English one.
		for lang, city in (("fr-CH,en;q=0.8", "Genève"), ("ar", "جنيف"), ("de-DE,en;q=0.5", "Geneva")):
			entry = owner_client.get("/lens/places/directory", headers={"Accept-Language": lang}).json()[
				"places"
			][0]
			self.assertEqual((entry["key"], entry["name"]), ("CH|Geneva|Geneva", city), lang)
			detail = owner_client.get(f"/lens/assets/{photo['id']}", headers={"Accept-Language": lang}).json()
			self.assertEqual(detail["metadata"]["place"]["name"], city, lang)
			self.assertEqual(detail["metadata"]["place"]["key"], "CH|Geneva|Geneva", lang)
			h = {"Accept-Language": lang}
			# Map points, collections, location search and map labels: shown names localized, keys stable.
			located = owner_client.get("/lens/places", headers=h).json()
			self.assertEqual(
				located["places"][located["points"][0][4]][0::3], [city, "CH|Geneva|Geneva"], lang
			)
			found = owner_client.get("/lens/places/collections", headers=h).json()["cities"]
			self.assertEqual([(c["key"], c["name"]) for c in found], [("CH|Geneva|Geneva", city)], lang)
			world = owner_client.get("/lens/places/search?q=Genf", headers=h).json()["places"][0]
			self.assertEqual(
				(world["name"], world.get("original_name", world["name"])), (city, "Geneva"), lang
			)
			labels = owner_client.get("/lens/places/cities", headers=h).json()["cities"]
			self.assertIn(city, [c[0] for c in labels if c[1] == "CH"], lang)
			# Filter options: stored names as values, localized labels.
			option = next(
				p for p in owner_client.get("/lens/search/options", headers=h).json()["places"] if p["name"]
			)
			self.assertEqual((option["name"], option["label"]), ("Geneva", city), lang)
			# Search by the name in the reader's language finds what is stored as "Geneva".
			typed = quote(city)
			r = owner_client.get(f"/lens/search?mode=metadata&q={typed}", headers=h).json()
			self.assertEqual([a["id"] for a in r["items"]], [photo["id"]], lang)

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


class TestLinkVisibility(Base):
	"""CLD-05 (Server 1.1.1): a public link never serves a photo after it is locked, trashed or removed from
	the album, through any path (listing, single download by id, album ZIP, thumbnails, previews, Live
	Photo motion, URLs and ZIP links issued before the change). Legitimate sharing keeps working."""

	def zip_names(self, url: str) -> list[str]:
		import io
		import zipfile

		s.SECRETS_SEEN.add(url.rsplit("/", 1)[-1])
		r = requests.get(s.EDGE + url, timeout=60)
		self.assertEqual(r.status_code, 200, r.text[:300])
		with zipfile.ZipFile(io.BytesIO(r.content)) as z:
			self.assertIsNone(z.testzip())
			return sorted(z.namelist())

	def refused(self, url: str, what: str):
		self.assertIn(Client().raw("GET", url).status_code, (403, 404), what)

	def test_locked_trashed_and_removed_photos_leave_public_links(self):
		owner, _ = self.person("cld05")
		keep = self.processed(
			owner, self.upload(owner, "keep.jpg", "image/jpeg", fixture("photo.jpg"))["asset"]["id"]
		)
		secret = self.processed(
			owner, self.upload(owner, "secret.png", "image/png", fixture("plain.png"))["asset"]["id"]
		)
		motion = self.upload(
			owner,
			"LIVE.MKV",
			"video/x-matroska",
			fixture("clip.mkv"), source="ios:CLD05.L0.001.motion"
		)["asset"]
		still = self.upload(
			owner, "LIVE.jpg", "image/jpeg", fixture("similar.jpg"), source="ios:CLD05.L0.001"
		)["asset"]
		pair = owner.post(
			"/lens/backup/live",
			{"pairs": [{"photo": "ios:CLD05.L0.001", "video": "ios:CLD05.L0.001.motion"}]},
		)
		self.assertEqual(pair.json(), {"linked": 1, "missing": 0}, pair.text)
		self.processed(owner, still["id"])
		self.processed(owner, motion["id"])
		# The motion part needs a browser copy for a "play" URL (4:2:2 Matroska is always converted).
		deadline = time.monotonic() + PROCESS_TIMEOUT
		while owner.get(f"/lens/assets/{motion['id']}").json()["playback"] in ("pending", "processing"):
			self.assertLess(time.monotonic(), deadline, "conversion")
			time.sleep(1)
		ids = [keep["id"], secret["id"], still["id"]]
		album = owner.post("/lens/albums", {"title": "Shared", "asset_ids": ids}).json()
		link = owner.post("/links", {"target_type": "lens_album", "target_id": album["id"]}).json()
		token = link["url"][3:]
		s.SECRETS_SEEN.add(token)
		single = owner.post("/links", {"target_type": "lens_asset", "target_id": keep["id"]}).json()
		s.SECRETS_SEEN.add(single["url"][3:])
		visitor = Client()
		content = lambda: visitor.get(f"/public/links/{token}/content").json()  # noqa: E731
		download = lambda i: visitor.post(f"/public/links/{token}/download", {"item_id": i})  # noqa: E731
		archive = lambda: visitor.post(f"/public/links/{token}/archive", {}).json()["url"]  # noqa: E731

		# Before: everything is shared, as before 1.1.1.
		shown = content()
		self.assertEqual((shown["total"], sorted(i["id"] for i in shown["items"])), (3, sorted(ids)))
		before = {i["id"]: i for i in shown["items"]}
		self.assertTrue(before[still["id"]]["live"] and before[still["id"]]["live_play"])
		self.assertEqual(Client().raw("GET", before[secret["id"]]["thumb"]).status_code, 200)
		self.assertEqual(
			Client().raw("GET", before[still["id"]]["live_play"]).status_code in (200, 206), True
		)
		old_download = download(secret["id"]).json()["url"]
		self.assertEqual(Client().raw("GET", old_download, headers={"Range": "bytes=0-9"}).status_code, 206)
		self.assertEqual(self.zip_names(archive()), ["LIVE.MKV", "LIVE.jpg", "keep.jpg", "secret.png"])
		self.assertEqual(problem(download(motion["id"]))["code"], "not_found", "a motion part is not an item")
		zip_issued_before = archive()  # a ZIP link the visitor obtained before the lock, fetched after it

		# The owner moves one photo, then the Live Photo, into the Locked Folder.
		self.assertEqual(
			owner.call("PUT", "/lens/locked/pin", {"pin": "2468", "password": s.PASSWORD}).status_code, 200
		)
		for item in (secret, still):
			r = owner.post("/lens/locked/move", {"ids": [item["id"]], "locked": True})
			self.assertEqual(r.json(), {"changed": 1}, r.text)
		shown = content()
		self.assertEqual((shown["total"], [i["id"] for i in shown["items"]]), (1, [keep["id"]]))
		for item in (secret, still, motion):
			self.assertEqual(problem(download(item["id"]))["code"], "not_found", item["id"])
		self.assertEqual(self.zip_names(archive()), ["keep.jpg"])
		self.assertEqual(self.zip_names(zip_issued_before), ["keep.jpg"], "ZIP link issued before the lock")
		self.assertEqual(
			self.zip_names(owner.post("/lens/archive", {"album": album["id"]}).json()["url"]), ["keep.jpg"]
		)
		time.sleep(6)  # the transfer re-check interval
		self.refused(before[secret["id"]]["thumb"], "thumbnail issued before the lock")
		self.refused(before[secret["id"]]["preview"], "preview issued before the lock")
		self.refused(old_download, "original issued before the lock")
		self.refused(before[still["id"]]["live_play"], "Live Photo motion issued before the lock")
		self.assertEqual(visitor.get(f"/public/links/{single['url'][3:]}/content").status_code, 200)

		# Out of the Locked Folder: shared again, with new URLs.
		for item in (secret, still):
			self.assertEqual(
				owner.post("/lens/locked/move", {"ids": [item["id"]], "locked": False}).status_code, 200
			)
		self.assertEqual(content()["total"], 3)
		self.assertEqual(self.zip_names(archive()), ["LIVE.MKV", "LIVE.jpg", "keep.jpg", "secret.png"])
		fresh = download(secret["id"]).json()["url"]
		self.assertEqual(Client().raw("GET", fresh, headers={"Range": "bytes=0-9"}).status_code, 206)

		# Removed from the album, or trashed: gone from the link at once, old URLs refused.
		self.assertEqual(
			owner.post(f"/lens/albums/{album['id']}/assets/remove", {"ids": [secret["id"]]}).status_code, 200
		)
		self.assertEqual(problem(download(secret["id"]))["code"], "not_found")
		keep_thumb = content()["items"]
		keep_thumb = next(i["thumb"] for i in keep_thumb if i["id"] == keep["id"])
		self.assertEqual(
			owner.post("/lens/assets/bulk", {"ids": [keep["id"]], "action": "trash"}).status_code, 200
		)
		self.assertEqual(sorted(i["id"] for i in content()["items"]), [still["id"]])
		self.assertEqual(problem(download(keep["id"]))["code"], "not_found")
		self.assertEqual(self.zip_names(archive()), ["LIVE.MKV", "LIVE.jpg"])
		time.sleep(6)
		self.refused(fresh, "original after removal from the album")
		self.refused(keep_thumb, "thumbnail after trashing")

		# View-only links still refuse downloads and ZIPs.
		owner.call("PATCH", f"/links/{link['id']}", {"allow_download": False})
		self.assertEqual(problem(download(still["id"]))["code"], "download_not_allowed")
		self.assertEqual(
			problem(visitor.post(f"/public/links/{token}/archive", {}))["code"], "download_not_allowed"
		)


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
		base = {k: rng.normal(size=service.DIM) for k in "ABN"}
		for k in base:
			base[k] /= np.linalg.norm(base[k])

		def face(k):
			v = base[k] + rng.normal(size=service.DIM) * 0.012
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
		self.assertEqual(overview["model"]["name"], "yunet-sface")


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


def wait_ocr(asset_id: str, timeout: int = 420):
	"""The live OCR worker reads synthetic photos and videos too: wait until it is done with this one. A
	simulated report sent while the worker still holds the asset would be overwritten by the worker's own
	report, so a timeout fails here rather than later on a missing text."""
	wait_state(asset_id)
	deadline = time.monotonic() + timeout
	while frappe.db.get_value("Lens Asset", asset_id, "ocr_state") not in ("done", "failed"):
		if time.monotonic() > deadline:
			raise AssertionError(f"the OCR worker did not finish {asset_id} within {timeout} s (backlog?)")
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
		# A place as a timeline (the native Places collections): its months and items, the owner's only.
		place = "/lens/timeline?view=place&place=CH%7CGeneva%7CGeneva"
		buckets = client.get(place).json()["buckets"]
		self.assertEqual(sum(b["count"] for b in buckets), 1, buckets)
		self.assertEqual(
			[
				a["id"]
				for a in client.get(place.replace("timeline?", f"timeline/{buckets[0]['month']}?")).json()[
					"items"
				]
			],
			[geneva],
		)
		self.assertEqual(stranger.get(place).json()["buckets"], [], "another library has nothing there")
		self.assertEqual(
			client.get("/lens/timeline?view=place&place=CH%7C%7CGeneva").json()["buckets"],
			[],
			"the region must match",
		)
		self.assertEqual(client.get("/lens/timeline?view=place&place=Geneva").status_code, 400)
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
		# "Ready" comes after the first task: the live worker may still run this item's other tasks (tile,
		# metadata, playback, motion), which update the same row. Take the row over only once it has none left,
		# or the writes below collide with the worker's (MariaDB 1020).
		deadline = time.monotonic() + PROCESS_TIMEOUT
		busy = ("pending", "processing")
		while any(
			v in busy
			for v in frappe.db.get_value(
				"Cloudy Media Item", blob, ["state", "playback", "motion", "meta", "tile"]
			)
		):
			self.assertLess(time.monotonic(), deadline, "the worker did not finish this item's tasks")
			time.sleep(1)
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
		allowed = workers.check_in("media", "test-contract8", 8, ["derive", "play", "motion", "doc", "meta"])
		self.assertNotIn("meta", allowed, "metadata comes with video source marks from contract 9 (D-175)")
		allowed = workers.check_in(
			"media", "test-contract9", 9, ["derive", "play", "motion", "doc", "meta", "tile"]
		)
		self.assertTrue(
			{"derive", "tile"}.isdisjoint(allowed) and "meta" in allowed,
			"images and tiles keep colour profiles from contract 10 (D-181)",
		)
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


class TestBackup(Base):
	def assertMatchesSchema(self, method: str, route: str, body):
		"""The answer matches the response schema in the OpenAPI document (what the apps decode)."""
		import jsonschema
		from cloudy_core.api.openapi import build

		if not hasattr(TestBackup, "_spec"):
			TestBackup._spec = build()
		op = TestBackup._spec["paths"]["/" + route][method.lower()]
		jsonschema.validate(body, op["responses"]["200"]["content"]["application/json"]["schema"])

	"""Automatic photo backup from the native app: identity by source, reconciliation, Live Photo pairs."""

	def test_source_identity_state_and_live_pairs(self):
		def aid(answer):  # an upload answer's asset id (the helper returns the asset's view)
			asset = answer["asset"]
			return asset["id"] if isinstance(asset, dict) else asset

		client, _ = self.person("backup")
		other, _ = self.person("backup2")
		photo = fixture("photo.jpg")
		first = self.upload(client, "IMG_0001.HEIC.jpg", "image/jpeg", photo, source="ios:A1B2-C3D4.L0.001")
		self.assertEqual(first["status"], "completed")
		# The same library item again (a retry, a reinstall): answered from the source, no transfer.
		again = client.post(
			"/lens/uploads",
			{
				"filename": "IMG_0001.jpg",
				"size": len(photo),
				"content_type": "image/jpeg",
				"source": "ios:A1B2-C3D4.L0.001",
			},
		)
		self.assertEqual(again.status_code, 200, again.text)
		self.assertEqual(again.json()["status"], "duplicate")
		self.assertEqual(again.json()["asset"]["id"], aid(first))
		# Content already in the library under no source takes the backup source (no second asset).
		plain = fixture("burst.jpg")
		manual = self.upload(client, "manual.jpg", "image/jpeg", plain)
		adopted = self.upload(client, "IMG_0002.jpg", "image/jpeg", plain, source="ios:E5F6.L0.001")
		self.assertEqual(adopted["status"], "duplicate")
		self.assertEqual(aid(adopted), aid(manual))

		state = client.post(
			"/lens/backup/state", {"sources": ["ios:A1B2-C3D4.L0.001", "ios:E5F6.L0.001", "ios:NEW.L0.001"]}
		)
		self.assertEqual(state.status_code, 200, state.text)
		self.assertEqual(
			state.json()["assets"], {"ios:A1B2-C3D4.L0.001": aid(first), "ios:E5F6.L0.001": aid(manual)}
		)
		self.assertMatchesSchema("POST", "lens/backup/state", state.json())
		self.assertMatchesSchema("GET", "lens/known-apps", client.get("/lens/known-apps").json())
		# Sources are per library: another account sees none of them.
		self.assertEqual(
			other.post("/lens/backup/state", {"sources": ["ios:A1B2-C3D4.L0.001"]}).json()["assets"], {}
		)
		# Paths, spaces and other shapes are refused.
		for bad in ("ios:../etc", "ios:a/b", "IOS:x", "ios:" + "x" * 65, "nosource"):
			self.assertEqual(client.post("/lens/backup/state", {"sources": [bad]}).status_code, 400, bad)

		# Live Photo: still and motion uploaded with their sources, then paired.
		video = self.upload(
			client, "IMG_0003.MOV", "video/quicktime", fixture("still.mov"), source="ios:LIVE.L0.001.motion"
		)
		still = self.upload(
			client, "IMG_0003.jpg", "image/jpeg", fixture("plain.png"), source="ios:LIVE.L0.001"
		)
		r = client.post(
			"/lens/backup/live",
			{
				"pairs": [
					{"photo": "ios:LIVE.L0.001", "video": "ios:LIVE.L0.001.motion"},
					{"photo": "ios:GONE.L0.001", "video": "ios:GONE.L0.001.motion"},
				]
			},
		)
		self.assertEqual(r.status_code, 200, r.text)
		self.assertEqual(r.json(), {"linked": 1, "missing": 1})
		self.assertMatchesSchema("POST", "lens/backup/live", r.json())
		self.assertEqual(frappe.db.get_value("Lens Asset", aid(still), "live_video"), aid(video))
		self.assertEqual(frappe.db.get_value("Lens Asset", aid(video), "hidden"), 1)
		# Another account cannot pair (or learn about) these sources.
		self.assertEqual(
			other.post(
				"/lens/backup/live",
				{"pairs": [{"photo": "ios:LIVE.L0.001", "video": "ios:LIVE.L0.001.motion"}]},
			).json(),
			{"linked": 0, "missing": 1},
		)

		# Match: an item uploaded elsewhere (no source) is a likely match for a pending item of the same name
		# taken within a time-zone difference; a different time, a different name or another library is not.
		elsewhere = self.upload(client, "IMG_7001.MOV", "video/quicktime", fixture("recorded.mov"))
		self.processed(client, aid(elsewhere))  # the time comes from the file's metadata
		frappe.db.rollback()
		taken = frappe.db.get_value("Lens Asset", aid(elsewhere), "taken_at")
		self.assertTrue(taken)
		near = (taken + dt.timedelta(hours=2)).isoformat() + "Z"
		far = (taken + dt.timedelta(days=3)).isoformat() + "Z"
		items = [
			{"source": "ios:M1.L0.001", "name": "img_7001.mov", "taken": near},
			{"source": "ios:M2.L0.001", "name": "IMG_7001.MOV", "taken": far},
			{"source": "ios:M3.L0.001", "name": "IMG_7002.MOV", "taken": near},
			{"source": "ios:M4.L0.001", "name": "IMG_7001.MOV", "taken": "not a time"},
		]
		r = client.post("/lens/backup/match", {"items": items})
		self.assertEqual(r.status_code, 200, r.text)
		self.assertEqual(r.json(), {"likely": ["ios:M1.L0.001"]})
		self.assertMatchesSchema("POST", "lens/backup/match", r.json())
		self.assertEqual(other.post("/lens/backup/match", {"items": items}).json(), {"likely": []})

		# Alternates: a RAW file and the unedited original stay behind the photo; a later edit becomes the
		# main photo, the earlier rendering stays in the stack.
		photo = self.upload(
			client, "IMG_0004.jpg", "image/jpeg", fixture("export.jpg"), source="ios:ALT.L0.001"
		)
		raw = self.upload(
			client, "IMG_0004.dng", "image/jpeg", fixture("similar.jpg"), source="ios:ALT.L0.001.r"
		)
		r = client.post(
			"/lens/backup/alternates",
			{
				"items": [
					{"photo": "ios:ALT.L0.001", "part": "ios:ALT.L0.001.r", "kind": "raw"},
					{"photo": "ios:NOPE.L0.001", "part": "ios:NOPE.L0.001.r", "kind": "raw"},
				]
			},
		)
		self.assertEqual(r.status_code, 200, r.text)
		self.assertEqual(r.json(), {"stacked": 1, "missing": 1})
		self.assertMatchesSchema("POST", "lens/backup/alternates", r.json())
		frappe.db.rollback()  # a fresh snapshot: the server committed in its own transaction
		stack = frappe.db.get_value("Lens Asset", aid(photo), "stack")
		self.assertTrue(stack)
		self.assertEqual(frappe.db.get_value("Lens Stack", stack, "cover"), aid(photo))
		self.assertEqual(frappe.db.get_value("Lens Asset", aid(raw), "stack_hidden"), 1)
		edit = self.upload(
			client,
			"IMG_0004 edited.jpg",
			"image/png",
			fixture("phone-screen.png"),
			source="ios:ALT.L0.001.e1",
		)
		r = client.post(
			"/lens/backup/alternates",
			{"items": [{"photo": "ios:ALT.L0.001", "part": "ios:ALT.L0.001.e1", "kind": "edit"}]},
		)
		self.assertEqual(r.json(), {"stacked": 1, "missing": 0})
		frappe.db.rollback()
		self.assertEqual(frappe.db.get_value("Lens Stack", stack, "cover"), aid(edit))
		self.assertEqual(frappe.db.get_value("Lens Stack", stack, "size"), 3)
		self.assertEqual(frappe.db.get_value("Lens Asset", aid(photo), "stack_hidden"), 1)
		# A RAW sent after the edit keeps the edit as the main photo.
		r = client.post(
			"/lens/backup/alternates",
			{"items": [{"photo": "ios:ALT.L0.001", "part": "ios:ALT.L0.001.r", "kind": "raw"}]},
		)
		frappe.db.rollback()
		self.assertEqual(frappe.db.get_value("Lens Stack", stack, "cover"), aid(edit))
		# Another account cannot stack (or learn about) these sources; unknown kinds are refused.
		self.assertEqual(
			other.post(
				"/lens/backup/alternates",
				{"items": [{"photo": "ios:ALT.L0.001", "part": "ios:ALT.L0.001.r", "kind": "raw"}]},
			).json(),
			{"stacked": 0, "missing": 1},
		)
		self.assertEqual(
			client.post(
				"/lens/backup/alternates",
				{"items": [{"photo": "ios:ALT.L0.001", "part": "ios:ALT.L0.001.r", "kind": "copy"}]},
			).status_code,
			400,
		)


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


class TestDeviceAlbumSync(Base):
	"""D-175: device libraries, album synchronization and origin evidence, with synthetic photos only."""

	def photos(self, client, count: int) -> list[str]:
		base = fixture("photo.jpg")
		out = []
		for i in range(count):
			data = base + f"cloudy-sync-test-{i}-{time.time_ns()}".encode()  # distinct bytes after EOI
			got = self.upload(client, f"IMG_{i}.jpg", "image/jpeg", data, source=f"ios:SYNC-{i}")
			out.append(asset_id(got))
		return out

	def apply(self, address):
		from cloudy_lens import devicesync

		frappe.db.commit()
		# The site's worker may be applying the same account (the job is queued on every change): wait for it,
		# then apply what is left, as the next job would.
		deadline = time.monotonic() + 60
		while devicesync.apply(address).get("busy") and time.monotonic() < deadline:
			time.sleep(0.3)
		frappe.db.commit()

	def items(self, client, album) -> set[str]:
		frappe.db.rollback()  # see the server's committed state
		return set(frappe.get_all("Lens Album Item", filters={"album": album}, pluck="asset"))

	def test_sync_keeps_manual_changes_and_never_deletes(self):
		client, address = self.person("sync")
		assets = self.photos(client, 4)
		lib = str(uuid.uuid4())
		r = client.call("PUT", f"/lens/device-libraries/{lib}", {"label": "Test iPhone", "platform": "ios"})
		self.assertEqual(r.status_code, 200, r.text)
		r = client.post(
			f"/lens/device-libraries/{lib}/albums",
			{"albums": [{"key": "LOCAL-1", "title": "Holidays", "count": 3, "selected": True}]},
		)
		self.assertEqual(r.status_code, 200, r.text)
		dalbum = r.json()["albums"][0]
		album = dalbum["album"]["id"]
		path = f"/lens/device-libraries/{lib}/albums/{dalbum['id']}"
		r = client.post(
			path + "/members", {"base_version": 0, "add": [{"key": f"ios:SYNC-{i}"} for i in range(3)]}
		)
		self.assertEqual(r.status_code, 200, r.text)
		self.apply(address)
		self.assertEqual(self.items(client, album), set(assets[:3]))
		# A stale diff is refused.
		r = client.post(path + "/members", {"base_version": 0, "remove": ["ios:SYNC-0"]})
		self.assertEqual(r.status_code, 409, r.text)
		# Manual changes in Cloudy: remove one synced item (exclusion), add one by hand (manual).
		self.assertEqual(
			client.post(f"/lens/albums/{album}/assets/remove", {"ids": [assets[0]]}).status_code, 200
		)
		self.assertEqual(client.post(f"/lens/albums/{album}/assets", {"ids": [assets[3]]}).status_code, 200)
		# The device now lists 0 and 1 only: 0 stays excluded, 2 leaves, 3 (manual) stays.
		r = client.post(
			path + "/members",
			{"full": {"epoch": 2, "last": True}, "add": [{"key": "ios:SYNC-0"}, {"key": "ios:SYNC-1"}]},
		)
		self.assertEqual(r.status_code, 200, r.text)
		self.apply(address)
		self.assertEqual(self.items(client, album), {assets[1], assets[3]})
		# Add back the excluded item.
		r = client.post(path + "/action", {"action": "add_back"})
		self.assertEqual(r.status_code, 200, r.text)
		self.apply(address)
		self.assertEqual(self.items(client, album), {assets[0], assets[1], assets[3]})
		# Rename on the device follows; after a rename in Cloudy it is only offered.
		client.post(
			f"/lens/device-libraries/{lib}/albums", {"albums": [{"key": "LOCAL-1", "title": "Holidays 2026"}]}
		)
		frappe.db.rollback()
		self.assertEqual(frappe.db.get_value("Lens Album", album, "title"), "Holidays 2026")
		self.assertEqual(client.call("PATCH", f"/lens/albums/{album}", {"title": "Mine"}).status_code, 200)
		r = client.post(
			f"/lens/device-libraries/{lib}/albums", {"albums": [{"key": "LOCAL-1", "title": "Summer"}]}
		)
		self.assertEqual(r.json()["albums"][0]["renamed_on_device"], "Summer")
		frappe.db.rollback()
		self.assertEqual(frappe.db.get_value("Lens Album", album, "title"), "Mine")
		# The album lists its device; the device disappears: everything stays.
		listed = {a["id"]: a for a in client.get("/lens/albums").json()["albums"]}
		self.assertEqual(listed[album]["synced_from"][0]["label"], "Test iPhone")
		self.assertEqual(client.post(path + "/gone", {}).status_code, 200)
		self.assertEqual(client.call("DELETE", f"/lens/device-libraries/{lib}").status_code, 200)
		self.assertEqual(self.items(client, album), {assets[0], assets[1], assets[3]})
		for a in assets:
			self.assertEqual(frappe.db.get_value("Lens Asset", a, "trashed"), 0)
		# Another account cannot see or claim the library id.
		other, _ = self.person("sync-other")
		self.assertEqual(other.get(f"/lens/device-libraries/{lib}/albums").status_code, 404)

	def test_member_from_another_device_resolves_by_hash(self):
		client, address = self.person("sync-hash")
		data = fixture("photo.jpg") + f"hash-{time.time_ns()}".encode()
		lib = str(uuid.uuid4())
		client.call("PUT", f"/lens/device-libraries/{lib}", {"label": "Phone B"})
		d = client.post(
			f"/lens/device-libraries/{lib}/albums",
			{"albums": [{"key": "K", "title": "Family", "selected": True}]},
		).json()["albums"][0]
		sha = hashlib.sha256(data).hexdigest()
		client.post(
			f"/lens/device-libraries/{lib}/albums/{d['id']}/members",
			{"base_version": 0, "add": [{"key": "ios:OTHER-1", "sha256": sha}]},
		)
		# Backed up later from another phone under another key: the membership resolves, no second upload.
		asset = asset_id(self.upload(client, "x.jpg", "image/jpeg", data, source="ios:FROM-PHONE-A"))
		self.apply(address)
		self.assertEqual(self.items(client, d["album"]["id"]), {asset})
		# Deleting the album in Cloudy keeps the photo and stops syncing that device album.
		self.assertEqual(client.call("DELETE", f"/lens/albums/{d['album']['id']}").status_code, 204)
		again = client.get(f"/lens/device-libraries/{lib}/albums").json()["albums"][0]
		self.assertTrue(again["never"])
		self.assertIsNone(again["album"])
		self.assertEqual(frappe.db.get_value("Lens Asset", asset, "trashed"), 0)

	def test_origin_evidence(self):
		client, _ = self.person("evidence")
		self.assertEqual(client.get("/lens/known-apps").json()["version"], 1)
		origin = {
			"v": 1,
			"client": "ios",
			"subtypes": ["screenshot", "bogus"],
			"app_albums": ["whatsapp", "nope"],
		}
		data = fixture("photo.jpg") + f"origin-{time.time_ns()}".encode()
		asset = asset_id(
			self.upload(client, "o.jpg", "image/jpeg", data, source="ios:ORIGIN-1", origin=origin)
		)
		frappe.db.rollback()
		stored = frappe.db.get_value("Lens Asset", asset, "origin")
		self.assertEqual(json_loads(stored)["subtypes"], ["screenshot"])
		self.assertEqual(json_loads(stored)["app_albums"], ["whatsapp"])
		r = client.post(
			"/lens/backup/evidence",
			{
				"items": [
					{"source": "ios:ORIGIN-1", "origin": {"v": 1, "subtypes": ["screen_recording"]}},
					{"source": "ios:NONE", "origin": {"v": 1}},
				]
			},
		)
		self.assertEqual(r.json(), {"updated": 1, "unknown": 1})
		frappe.db.rollback()
		self.assertEqual(
			json_loads(frappe.db.get_value("Lens Asset", asset, "origin"))["subtypes"], ["screen_recording"]
		)
		features = client.get("/discovery").json()["capabilities"]["features"]
		self.assertIn("lens.album_sync_v1", features)


def json_loads(value):
	import json

	return json.loads(value)


def asset_id(got: dict) -> str:
	a = got["asset"]
	return a["id"] if isinstance(a, dict) else a


class TestSmartAlbumsAndPins(TestDeviceAlbumSync):
	"""D-196: iOS smart collections synced by their stable type, one Lens album for every iPhone of the account,
	never a person's own album of the same name; pinned albums as the account's ordered preference."""

	def library(self, client, label):
		lib = str(uuid.uuid4())
		self.assertEqual(
			client.call(
				"PUT", f"/lens/device-libraries/{lib}", {"label": label, "platform": "ios"}
			).status_code,
			200,
		)
		return lib

	def smart(self, client, lib, key, title="Favoris", selected=True):
		r = client.post(
			f"/lens/device-libraries/{lib}/albums",
			{"albums": [{"key": key, "title": title, "kind": "smart", "count": 2, "selected": selected}]},
		)
		self.assertEqual(r.status_code, 200, r.text)
		return r.json()["albums"]

	def test_one_album_per_collection_for_every_iphone(self):
		client, address = self.person("smart")
		assets = self.photos(client, 3)
		own = client.post("/lens/albums", {"title": "Favorites"}).json()["id"]  # the person's own album
		a, b = self.library(client, "iPhone A"), self.library(client, "iPhone B")
		da = self.smart(client, a, "smart:favorites")[0]
		db = self.smart(client, b, "smart:favorites", title="Favorites")[0]
		album = da["album"]["id"]
		self.assertEqual(db["album"]["id"], album, "the second iPhone feeds the same album")
		self.assertNotEqual(album, own, "never an album found by its name")
		frappe.db.rollback()
		self.assertEqual(
			frappe.db.get_value("Lens Album", album, "title"), "Favorites"
		)  # the account's language
		# Members from both phones; one leaves A but stays on B: it stays, and no photo is deleted.
		pa, pb = (
			f"/lens/device-libraries/{a}/albums/{da['id']}",
			f"/lens/device-libraries/{b}/albums/{db['id']}",
		)
		client.post(
			pa + "/members", {"base_version": 0, "add": [{"key": "ios:SYNC-0"}, {"key": "ios:SYNC-1"}]}
		)
		client.post(
			pb + "/members", {"base_version": 0, "add": [{"key": "ios:SYNC-1"}, {"key": "ios:SYNC-2"}]}
		)
		self.apply(address)
		self.assertEqual(self.items(client, album), set(assets))
		client.post(pa + "/members", {"full": {"epoch": 2, "last": True}, "add": [{"key": "ios:SYNC-0"}]})
		self.apply(address)
		self.assertEqual(self.items(client, album), set(assets), "SYNC-1 is still a favourite on iPhone B")
		client.post(pb + "/members", {"full": {"epoch": 2, "last": True}, "add": [{"key": "ios:SYNC-2"}]})
		self.apply(address)
		self.assertEqual(self.items(client, album), {assets[0], assets[2]})
		for x in assets:
			self.assertEqual(frappe.db.get_value("Lens Asset", x, "trashed"), 0)
		# A title in another language from a phone never renames it; the list names the collection by type.
		self.smart(client, b, "smart:favorites", title="المفضلة")
		frappe.db.rollback()
		self.assertEqual(frappe.db.get_value("Lens Album", album, "title"), "Favorites")
		listed = {x["id"]: x for x in client.get("/lens/albums").json()["albums"]}
		self.assertEqual(listed[album]["smart"], "favorites")
		self.assertEqual(len(listed[album]["synced_from"]), 2)
		self.assertIsNone(listed[own]["smart"])
		# Deselected on A: what it brought stays; repeating the report creates nothing new.
		self.smart(client, a, "smart:favorites", selected=False)
		self.smart(client, b, "smart:favorites")
		self.apply(address)
		self.assertEqual(self.items(client, album), {assets[0], assets[2]})
		frappe.db.rollback()
		self.assertEqual(frappe.db.count("Lens Album", {"owner_user": address}), 2)
		# Unknown, hidden or deleted collections are never accepted (not even as a regular album).
		for key in ("smart:hidden", "smart:recently_deleted", "smart:whatever"):
			self.assertEqual(self.smart(client, a, key), [])
		frappe.db.rollback()
		self.assertEqual(frappe.db.count("Lens Album", {"owner_user": address}), 2)
		# Another account's iPhone never reaches this album.
		other, _ = self.person("smart-other")
		lo = self.library(other, "Other")
		self.assertNotEqual(self.smart(other, lo, "smart:favorites")[0]["album"]["id"], album)

	def test_screenshots_reuse_the_organize_album(self):
		from cloudy_lens import organize

		client, address = self.person("smart-shots")
		organize.ensure_tables()
		existing = client.post("/lens/albums", {"title": "Captures"}).json()["id"]
		organize.adopt_album(address, "screenshot", existing)
		frappe.db.commit()
		lib = self.library(client, "iPhone")
		shots = self.smart(client, lib, "smart:screenshots", title="Screenshots")[0]
		self.assertEqual(shots["album"]["id"], existing, "one Screenshots album, not two")
		# Screen recordings without an Organize album: a new one, which Organize then fills instead of a second.
		rec = self.smart(client, lib, "smart:screen_recordings", title="Screen Recordings")[0]["album"]["id"]
		frappe.db.rollback()
		self.assertEqual(organize.album_of(address, "screenrec"), rec)

	def test_pinned_albums(self):
		client, _address = self.person("pins")
		ids = [client.post("/lens/albums", {"title": f"Album {i}"}).json()["id"] for i in range(3)]

		def pinned():
			return {x["id"]: x["pinned"] for x in client.get("/lens/albums").json()["albums"]}

		self.assertEqual(set(pinned().values()), {None})
		r = client.call("PUT", "/lens/album-pins", {"albums": [ids[2], ids[0]]})
		self.assertEqual(r.status_code, 200, r.text)
		self.assertEqual(pinned(), {ids[2]: 0, ids[0]: 1, ids[1]: None})
		client.call("PUT", "/lens/album-pins", {"albums": [ids[0], ids[2]]})  # reordered
		self.assertEqual(pinned(), {ids[0]: 0, ids[2]: 1, ids[1]: None})
		# Another account's album cannot be pinned; the list is unchanged.
		other, _ = self.person("pins-other")
		theirs = other.post("/lens/albums", {"title": "Theirs"}).json()["id"]
		self.assertEqual(client.call("PUT", "/lens/album-pins", {"albums": [theirs]}).status_code, 404)
		self.assertEqual(pinned()[ids[0]], 0)
		# The preference is the account's own: the other account sees nothing pinned.
		self.assertIsNone({x["id"]: x["pinned"] for x in other.get("/lens/albums").json()["albums"]}[theirs])
		# A deleted album leaves the list; unpinning everything is an empty list.
		self.assertEqual(client.call("DELETE", f"/lens/albums/{ids[0]}").status_code, 204)
		self.assertEqual(pinned(), {ids[2]: 1, ids[1]: None})
		client.call("PUT", "/lens/album-pins", {"albums": []})
		self.assertEqual(set(pinned().values()), {None})


class TestOrganize(Base):
	"""D-175 part 4: library organisation keeps owner decisions (removed items, deleted and renamed albums) and
	adopts the external classifier's ledger. Synthetic photos only; facts are set directly so the run does not
	wait for the workers."""

	def photo(self, client, name: str, **extra) -> str:
		data = fixture("photo.jpg") + f"cloudy-organize-{name}-{time.time_ns()}".encode()
		return asset_id(self.upload(client, name, "image/jpeg", data, **extra))

	def ready(self, assets: list[str]) -> None:
		frappe.db.commit()
		frappe.db.sql(
			"""update `tabCloudy Media Item` m join `tabLens Asset` a on a.`blob` = m.name
			set m.state = 'ready', m.meta = 'ready', m.exif = '{}', m.camera_make = null, a.clip_state = null
			where a.name in %s""",
			(tuple(assets),),
		)
		frappe.db.commit()

	def organize(self, address) -> dict:
		from cloudy_lens import organize

		for _ in range(30):  # the background job the switch scheduled may hold the lock briefly
			frappe.db.commit()
			out = organize.run(address)
			if not out.get("busy"):
				frappe.db.commit()
				return out
			time.sleep(1)
		self.fail("organisation stayed busy")

	def album_of(self, address, key) -> str | None:
		frappe.db.rollback()
		row = frappe.db.sql(
			"select album from cloudy_lens_organize_album where user = %s and cat = %s and gone = 0",
			(address, key),
		)
		return row[0][0] if row else None

	def items(self, album) -> set[str]:
		frappe.db.rollback()
		return set(frappe.get_all("Lens Album Item", filters={"album": album}, pluck="asset"))

	def forget_seen(self, address) -> None:
		frappe.db.sql("delete from cloudy_lens_organize_seen where user = %s", address)
		frappe.db.commit()

	def test_organize_keeps_owner_decisions(self):
		client, address = self.person("organize")
		self.assertIn("lens.organize_v1", client.get("/discovery").json()["capabilities"]["features"])
		wa = self.photo(client, "IMG-20240101-WA0001.jpg")
		shot = self.photo(client, "Screenshot 2024-01-01 at 10.00.00.jpg")
		tg = self.photo(
			client,
			"IMG_0001.jpg",
			source="ios:ORG-1",
			origin={"v": 1, "client": "ios", "app_albums": ["telegram"]},
		)
		self.ready([wa, shot, tg])
		self.assertFalse(client.get("/lens/organize").json()["enabled"])
		self.assertEqual(client.post("/lens/organize/run", {}).status_code, 409)  # off by default
		r = client.call("PUT", "/lens/organize", {"enabled": True})
		self.assertEqual(r.status_code, 200, r.text)
		self.assertEqual(client.call("PUT", "/lens/organize", {"enabled": "yes"}).status_code, 400)
		self.organize(address)
		wa_album, shots, tg_album = (
			self.album_of(address, k) for k in ("whatsapp", "screenshot", "telegram")
		)
		self.assertEqual(self.items(wa_album), {wa})
		self.assertEqual(self.items(shots), {shot})
		self.assertEqual(self.items(tg_album), {tg}, "device album evidence")
		self.assertEqual(frappe.db.get_value("Lens Album", shots, "title"), "Screenshots")
		status = client.get("/lens/organize").json()
		keys = {a["key"] for a in status["albums"]}  # the synthetic photos also carry no camera data
		self.assertLessEqual({"whatsapp", "screenshot", "telegram", "nocamera"}, keys)

		# The owner removes an item, deletes an album and renames another: a full re-evaluation keeps all three.
		self.assertEqual(
			client.post(f"/lens/albums/{wa_album}/assets/remove", {"ids": [wa]}).status_code, 200
		)
		self.assertEqual(client.call("DELETE", f"/lens/albums/{shots}").status_code, 204)
		r = client.call("PATCH", f"/lens/albums/{tg_album}", {"title": "Chats"})
		self.assertIn(r.status_code, (200, 204), r.text)
		tg2 = self.photo(client, "photo_2024-02-02_10-00-00.jpg")
		self.ready([tg2])
		self.forget_seen(address)
		self.organize(address)
		self.assertEqual(self.items(wa_album), set(), "an item the owner removed is never added back")
		self.assertIsNone(self.album_of(address, "screenshot"), "a deleted album is never recreated")
		self.assertFalse(frappe.db.exists("Lens Album", {"owner_user": address, "title": "Screenshots"}))
		self.assertEqual(self.items(tg_album), {tg, tg2}, "a renamed album is followed by id")
		self.assertEqual(frappe.db.get_value("Lens Album", tg_album, "title"), "Chats")

		# Turned off: albums stay, nothing runs.
		self.assertEqual(client.call("PUT", "/lens/organize", {"enabled": False}).status_code, 200)
		self.assertEqual(client.post("/lens/organize/run", {}).status_code, 409)
		self.assertTrue(frappe.db.exists("Lens Album", tg_album))

	def test_organize_with_the_workers(self):
		"""The whole pipeline: the media worker reads container marks (contract 9) and the classifier files
		a TikTok save, an iPhone recording and a phone screenshot, without names that give them away."""
		client, address = self.person("organize-live")
		files = {
			"tiktok": ("IMG_0004.MP4", "video/mp4", "saved-tiktok.mp4"),
			"recorded": ("IMG_0006.MOV", "video/quicktime", "recorded.mov"),
			"screen": ("IMG_0001.PNG", "image/png", "phone-screen.png"),
		}
		ids = {k: asset_id(self.upload(client, n, ct, fixture(f))) for k, (n, ct, f) in files.items()}
		deadline = time.monotonic() + PROCESS_TIMEOUT * 2
		while time.monotonic() < deadline:  # metadata (with the marks) is read after the previews
			frappe.db.rollback()
			rows = frappe.db.sql(
				"""select a.name, m.meta, m.exif from `tabLens Asset` a join `tabCloudy Media Item` m
				on m.name = a.`blob` where a.name in %s""",
				(tuple(ids.values()),),
				as_dict=True,
			)
			if len(rows) == 3 and all(r.meta in ("ready", "failed") for r in rows):
				break
			time.sleep(2)
		marks = {r.name: frappe.parse_json(r.exif or "{}").get("video_marks") for r in rows}
		self.assertEqual(marks[ids["tiktok"]], "tiktok_id,lavf", marks)
		self.assertIn("apple_cam", marks[ids["recorded"]] or "", marks)
		organize = __import__("cloudy_lens.organize", fromlist=["organize"])
		organize.set_enabled(address, True)
		decided, rows = organize.evaluate(address, list(ids.values()))
		while len(rows) < len(ids) and time.monotonic() < deadline + PROCESS_TIMEOUT * 2:
			frappe.db.commit()  # what was asked of the workers: a video waits for a look at the file and its text (D-217)
			time.sleep(2)
			frappe.db.rollback()
			decided, rows = organize.evaluate(address, list(ids.values()))
		self.assertIn(ids["tiktok"], decided.sure["v_tiktok"], decided.why)
		self.assertIn(ids["recorded"], decided.sure["v_personal"], decided.why)
		self.assertIn(ids["screen"], decided.sure["screenshot"], decided.why)

	def test_where_videos_come_from_with_the_workers(self):
		"""The whole way: the media worker looks at the file and three of its frames, the text reader reads them, the
		video is filed, an administrator's re-evaluation goes through pause and end, and the originals stay the same."""
		from cloudy_lens import organize, recheck, sources

		client, address = self.person("sources-live")
		organize.set_enabled(address, True)
		frappe.db.commit()
		card, plain = fixture("reel-card.mp4"), fixture("reel-plain.mp4")
		files = {
			"card": ("IMG_0101.MP4", card),  # an ordinary iPhone name: only the closing card tells
			"plain": ("IMG_0102.MP4", plain),
			"whatsapp": ("IMG_0103.MP4", as_whatsapp(plain)),
			"both": ("IMG_0104.MP4", as_whatsapp(card)),
			"tiktok": ("IMG_0105.MP4", fixture("tiktok-mark.mp4")),
			"named": ("SnapInsta.to_12.mp4", fixture("clip.mp4")),
		}
		ids = {k: asset_id(self.upload(client, n, "video/mp4", data)) for k, (n, data) in files.items()}

		def wait(test, seconds, what):
			deadline = time.monotonic() + seconds
			while not test():
				self.assertLess(time.monotonic(), deadline, what)
				time.sleep(2)
				frappe.db.rollback()

		def looked():
			organize.run(address)  # as the queue does after every answer of a worker
			rows = sources.stored(list(ids.values()))
			return len(rows) == len(ids) and all(r.look_state == "ready" and r.level for r in rows.values())

		wait(looked, PROCESS_TIMEOUT * 4, "the workers answered")
		got = {k: client.get(f"/lens/assets/{i}").json()["video_source"] for k, i in ids.items()}
		places = {k: (v["origin"], v["via"]) for k, v in got.items()}
		self.assertEqual(places["card"][0], "instagram", got)
		self.assertEqual(places["plain"][0], None, got)
		self.assertEqual(places["whatsapp"], (None, "whatsapp"), got)
		self.assertEqual(places["both"], ("instagram", "whatsapp"), got)
		self.assertEqual(places["tiktok"][0], "tiktok", got)
		self.assertEqual(places["named"], ("instagram", "download"), got)
		self.assertNotIn("synthetic", str(sources.stored([ids["card"]])[ids["card"]]), "text on screen is not kept")
		reels = self.album_of(address, "v_instagram")
		self.assertEqual(self.items(reels), {ids["card"], ids["both"], ids["named"]})

		# The person's answer, then an administrator's re-evaluation of everything: the answer stays.
		r = client.post("/lens/video-sources", {"ids": [ids["plain"]], "source": "instagram"})
		self.assertEqual((r.status_code, r.json()["sources"][ids["plain"]]["by"]), (200, "person"), r.text)
		self.assertEqual(client.get("/admin/lens/organizer").status_code, 403)
		self.assertEqual(client.post("/admin/lens/organizer", {"user": address, "scope": "all"}).status_code, 403)
		frappe.db.rollback()
		recheck.start("Administrator", {"user": address, "scope": "all", "kind": "video"})
		recheck.control("pause")
		recheck.control("resume")
		frappe.db.commit()

		def ended():
			recheck.run()
			return not recheck.overview(address)["run"]

		wait(ended, PROCESS_TIMEOUT * 2, "the re-evaluation ends")
		last = recheck.overview(address)["last"]
		self.assertEqual((last["state"], last["total"], last["done"]), ("done", len(ids), len(ids)))
		# The WhatsApp copy of the video the person called Instagram may follow it: the same content, another way here.
		answered = {ids["card"], ids["both"], ids["named"], ids["plain"]}
		self.assertEqual(self.items(reels) - {ids["whatsapp"]}, answered)
		for k, (_, data) in files.items():
			original = client.raw("GET", client.get(f"/lens/assets/{ids[k]}/original").headers["Location"])
			self.assertEqual(original.content, data, f"{k}: the original is untouched")

	def test_import_ledger_adopts_the_external_classifier(self):
		import json
		import tempfile

		from cloudy_lens import lens, organize

		client, address = self.person("ledger")
		kept, removed = (
			self.photo(client, "IMG-20240301-WA0001.jpg"),
			self.photo(client, "IMG-20240301-WA0002.jpg"),
		)
		self.ready([kept, removed])
		frappe.set_user("Administrator")
		album = lens.create_album(address, "WhatsApp", [kept])  # as the external tool made it
		frappe.db.commit()
		ledger = {
			"_albums": {"WhatsApp": album, "Instagram": str(uuid.uuid4()), "Holiday": str(uuid.uuid4())},
			"WhatsApp": [kept, removed],  # `removed`: added by the tool, then removed by the owner
		}
		with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
			json.dump(ledger, f)
		try:
			plan = organize.import_ledger(address, [f.name])
			self.assertEqual(plan["albums"], {"whatsapp": album})
			self.assertEqual(plan["gone"], ["instagram"])
			self.assertEqual(plan["unknown_titles"], ["Holiday"])
			self.assertEqual(plan["pairs"], 2)
			self.assertFalse(
				frappe.db.sql("select 1 from cloudy_lens_organize_album where user = %s", address), "dry run"
			)
			organize.import_ledger(address, [f.name], apply=True)
			organize.import_ledger(address, [f.name], apply=True)  # idempotent
		finally:
			os.unlink(f.name)
		organize.set_enabled(address, True)
		frappe.db.commit()
		self.organize(address)
		self.assertEqual(self.items(album), {kept}, "the owner's removal survives the adoption")
		self.assertIsNone(self.album_of(address, "instagram"))
		self.assertEqual(
			frappe.db.count("Lens Album", {"owner_user": address, "title": "WhatsApp"}), 1, "no second album"
		)
