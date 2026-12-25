"""Where videos come from (D-217) and the re-evaluation an administrator starts. Made-up facts and accounts only."""

import json
import unittest
import uuid
from unittest import mock

import frappe
from frappe.tests import IntegrationTestCase

from cloudy_lens import organize, recheck, sources

# Ways of writing a file, as the media worker reports them.
EXPORT = {"brands": "mp42.1.isommp41mp42", "handler": "Core Media Video", "encoder": "", "video": "h264 High", "audio": "aac LC 44100 2", "dated": True, "width": 720, "height": 1280}  # fmt: skip
WHATSAPP = {"brands": "mp42.0.mp42isom", "handler": "", "encoder": "", "video": "h264 Baseline", "audio": "aac LC 44100 2", "dated": False, "width": 464, "height": 832}  # fmt: skip
OLD_WHATSAPP = {**EXPORT, "video": "h264 Baseline", "width": 848, "height": 480}
REMUX = {"brands": "isom.512.isomiso2avc1mp41", "handler": "VideoHandler", "encoder": "Lavf", "video": "h264 High", "audio": "aac LC 44100 2", "dated": False, "width": 720, "height": 1280, "marks": "lavf"}  # fmt: skip


def frame(*apps, accounts=()):
	return {"apps": list(apps), "accounts": list(accounts)}


def judge(learned=None, **kw):
	f = {
		"name": "IMG_1234.MP4",
		"content_type": "video/mp4",
		"vertical": True,
		"frames": [frame(), frame(), frame()],
	}
	return sources.judge({**f, **kw}, learned)


class TestJudge(unittest.TestCase):
	def test_shape_length_and_an_iphone_name_prove_nothing(self):
		v = judge(look=EXPORT)
		self.assertEqual(
			(v["origin"], v["via"], v["level"], v["categories"]), (None, None, "unknown", ["v_review"])
		)

	def test_the_closing_card_of_instagram(self):
		v = judge(look=EXPORT, frames=[frame(), frame(), frame("instagram", accounts=["a"])])
		self.assertEqual((v["origin"], v["via"], v["level"]), ("instagram", "instagram", "high"))
		self.assertEqual(v["categories"], ["v_instagram"])

	def test_somebody_who_mentions_instagram_on_tiktok(self):
		v = judge(
			look={**REMUX, "marks": "tiktok_id,lavf"},
			frames=[frame("instagram"), frame("tiktok", accounts=["a"])],
		)
		self.assertEqual(v["origin"], "tiktok")

	def test_whatsapp_is_known_by_the_way_it_writes(self):
		for look in (WHATSAPP, OLD_WHATSAPP):
			v = judge(look=look)
			self.assertEqual((v["origin"], v["via"], v["categories"]), (None, "whatsapp", ["whatsapp"]))
		self.assertIsNone(judge(look={**OLD_WHATSAPP, "width": 1280, "height": 720})["via"])

	def test_an_instagram_video_that_came_through_whatsapp_is_both(self):
		v = judge(look=WHATSAPP, frames=[frame("instagram", accounts=["a"]), frame()])
		self.assertEqual((v["origin"], v["via"]), ("instagram", "whatsapp"))
		self.assertEqual(v["categories"], ["v_instagram", "whatsapp"])

	def test_cameras_and_contradictions(self):
		self.assertEqual(judge(camera=True)["origin"], "camera")
		self.assertEqual(judge(name="20190412_101500.mp4")["origin"], "camera")
		v = judge(camera=True, frames=[frame("tiktok", accounts=["a"])])
		self.assertEqual((v["level"], v["categories"]), ("unknown", ["v_review"]))

	def test_a_download_service(self):
		self.assertEqual(judge(look=REMUX, name="video.mp4")["origin"], "download")
		v = judge(look=REMUX, name="SnapInsta.to_1.mp4")
		self.assertEqual((v["origin"], v["via"], v["level"]), ("instagram", "download", "high"))

	def test_answers_teach_only_what_they_show(self):
		learned = sources.Learned()
		for _ in range(2):
			learned.add("instagram", None, EXPORT)
		self.assertIsNone(judge(learned, look=EXPORT)["origin"])  # two examples are not enough
		for _ in range(20):
			learned.add("instagram", None, EXPORT, accounts=["friend"], group="g1")
		v = judge(learned, look=EXPORT)
		self.assertEqual(
			(v["origin"], v["level"], v["why"]), ("instagram", "probable", ["written_like_yours"])
		)
		self.assertEqual(
			judge(learned, look=EXPORT, frames=[frame(accounts=["friend"])])["level"], "confirmed"
		)
		self.assertEqual(judge(learned, look=WHATSAPP)["origin"], None)
		self.assertEqual(
			judge(learned, look=WHATSAPP, group="g1")["origin"], "instagram"
		)  # a copy: same content
		self.assertEqual(judge(learned, look=WHATSAPP, group="g1")["via"], "whatsapp")  # its own arrival
		for _ in range(22):
			learned.add(None, "whatsapp", EXPORT)
		self.assertIsNone(judge(learned, look=EXPORT)["origin"])  # both write like this: it no longer tells

	def test_a_persons_answer_wins(self):
		v = judge(look=REMUX, name="tiktok_1.mp4", label="instagram")
		self.assertEqual(
			(v["origin"], v["level"], v["by"], v["via"]), ("instagram", "confirmed", "person", "download")
		)
		self.assertEqual(judge(look=EXPORT, label="whatsapp")["categories"], ["whatsapp"])
		self.assertEqual(judge(look=REMUX, label="unknown")["categories"], [])
		self.assertEqual(judge(name="tiktok_1.mp4", not_origins={"tiktok"})["origin"], None)

	def test_text_on_screen_is_not_kept(self):
		got = sources.read_text(["lnstagram", "@Some.One follow me"], "salt")
		self.assertEqual(got["apps"], ["instagram"])
		self.assertNotIn("some", json.dumps(got).lower())
		self.assertEqual(got["accounts"], sources.read_text(["by @some.one"], "salt")["accounts"])
		self.assertNotEqual(got["accounts"], sources.read_text(["@some.one"], "other account")["accounts"])
		self.assertEqual(sources.read_text(["mail me@example.org"], "s")["accounts"], [])

	def test_only_known_values_of_a_look_are_kept(self):
		got = sources.clean_look({**EXPORT, "comment": "private", "handler": "x" * 200})
		self.assertNotIn("comment", got)
		self.assertLessEqual(len(got["handler"]), 60)


class TestLibrary(IntegrationTestCase):
	"""Albums, answers and re-evaluations on a made-up library."""

	def setUp(self):
		from cloudy_core.tests.utils import make_user

		organize.ensure_tables()
		sources.ensure_tables()
		recheck.ensure_tables()
		frappe.db.sql(f"delete from `{recheck.ITEMS}`")
		frappe.db.sql(f"delete from `{recheck.RUNS}`")
		self.user, self.admin = make_user("sorted"), make_user("runner")
		frappe.db.sql(
			f"insert into `{organize.STATE}` (user, enabled) values (%s, 1) on duplicate key update enabled = 1",
			self.user,
		)
		self.made = []
		for target, value in (
			("cloudy_lens.recheck._busy", None),
			("cloudy_lens.recheck._schedule", None),
			("cloudy_lens.organize.schedule", None),
			("cloudy_lens.organize._probabilities", {}),
		):
			p = mock.patch(target, return_value=value)
			p.start()
			self.addCleanup(p.stop)

	def tearDown(self):
		if self.made:
			organize.on_assets_purged(self.made)
			frappe.db.delete("Lens Album Item", {"asset": ("in", self.made)})
			frappe.db.delete("Lens Asset", {"name": ("in", self.made)})
			frappe.db.delete("Cloudy Media Item", {"name": ("in", self.made)})
		frappe.db.delete("Lens Album", {"owner_user": self.user})
		organize.forget_user(self.user)
		frappe.db.commit()

	def item(self, kind="video", look=None, frames=None, filename="IMG_1234.MP4", user=None) -> str:
		name = str(uuid.uuid4())
		frappe.get_doc(
			{
				"doctype": "Cloudy Media Item",
				"name": name,
				"object_key": uuid.uuid4().hex,
				"kind": "video" if kind == "video" else "image",
				"content_type": "video/mp4" if kind == "video" else "image/jpeg",
				"state": "ready",
				"exif": json.dumps({"signals": 1}),
			}
		).db_insert()
		frappe.db.set_value("Cloudy Media Item", name, "meta", "ready")  # a document has its own `meta`
		frappe.get_doc(
			{
				"doctype": "Lens Asset",
				"name": name,
				"blob": name,
				"owner_user": user or self.user,
				"filename": filename,
				"kind": kind,
				"content_type": "video/mp4" if kind == "video" else "image/jpeg",
				"sha256": uuid.uuid4().hex * 2,
				"taken_at": "2026-05-01 10:00:00",
				"taken_source": "upload",
				"media_state": "ready",
				"ocr_state": "done",
				"width": 720,
				"height": 1280,
			}
		).db_insert()
		self.made.append(name)
		if look:
			frappe.db.sql(
				f"insert into `{sources.TABLE}` (asset, user, look, frames, look_state) values (%s, %s, %s, %s, 'ready')",
				(name, user or self.user, json.dumps(look), json.dumps(frames or [])),
			)
		return name

	def seen(self):
		"""As in a library organised by an earlier release: evaluated, with no result kept."""
		fps = organize._fingerprints(self.user)
		organize._remember(self.user, fps, set(fps))

	def album(self, cat):
		album = organize.album_of(self.user, cat)
		return (
			set(frappe.get_all("Lens Album Item", filters={"album": album}, pluck="asset"))
			if album
			else set()
		)

	def finish(self):
		for _ in range(30):
			if recheck.run().get("state") not in ("running",):
				break
		return recheck.overview(self.user)

	def test_an_update_evaluates_nothing_and_new_videos_are_sorted(self):
		old = self.item(look=WHATSAPP)
		self.seen()
		frappe.db.commit()
		from cloudy_lens import install

		install.after_migrate()
		recheck.resume()
		organize.resume()
		self.assertEqual(organize.run(self.user)["evaluated"], 0)
		self.assertFalse(frappe.db.sql(f"select 1 from `{recheck.RUNS}`"))
		self.assertIsNone(sources.view_of(old))
		new = self.item(look=WHATSAPP)
		frappe.db.commit()
		self.assertEqual(organize.run(self.user)["evaluated"], 1)
		self.assertEqual(self.album("whatsapp"), {new})

	def test_a_new_video_waits_for_the_look_once(self):
		new = self.item()
		frappe.db.commit()
		self.assertEqual(organize.run(self.user)["evaluated"], 0)
		self.assertEqual(sources.stored([new])[new].look_state, "asked")
		with mock.patch("cloudy_lens.ocr.settings", return_value={"enabled": True}):
			job = str(uuid.uuid4())
			sources.on_looks("lens", new, self.user, {"job": job, "rendered": 2, "look": EXPORT})
		jobs = [j for j in sources.ocr_claim() if new in j["asset"]]
		self.assertEqual(
			[j["image"] for j in jobs], [f".scanpages/{job}/page-1.png", f".scanpages/{job}/page-2.png"]
		)
		self.assertTrue(sources.ocr_report({"asset": jobs[0]["asset"], "lines": []}))
		self.assertEqual(organize.run(self.user)["evaluated"], 0)
		self.assertTrue(
			sources.ocr_report(
				{"asset": jobs[1]["asset"], "lines": [{"text": "Instagram"}, {"text": "@someone"}]}
			)
		)
		self.assertEqual(organize.run(self.user)["evaluated"], 1)
		self.assertEqual(self.album("v_instagram"), {new})
		self.assertEqual(sources.view_of(new)["by"], "auto")

	def test_an_answer_moves_the_video_and_survives_everything(self):
		a = self.item(look=WHATSAPP)
		frappe.db.commit()
		organize.run(self.user)
		self.assertEqual(self.album("whatsapp"), {a})
		out = sources.answer(self.user, [a], "instagram")
		self.assertEqual(out["sources"][a]["level"], "confirmed")
		self.assertEqual(
			(self.album("v_instagram"), self.album("whatsapp")), ({a}, {a})
		)  # it did come through WhatsApp
		recheck.start(self.admin, {"user": self.user, "scope": "all"})
		self.assertEqual(self.finish()["last"]["state"], "done")
		self.assertEqual(sources.view_of(a), {"origin": "instagram", "via": "whatsapp", "level": "confirmed", "by": "person", "why": ["your_answer"]})  # fmt: skip
		sources.answer(self.user, [a], None)
		self.assertEqual(self.album("v_instagram"), set())
		other = self.item(user=self.admin)
		with self.assertRaises(Exception):
			sources.answer(self.user, [other], "instagram")

	def test_albums_answer_too(self):
		from cloudy_lens import lens

		known = [self.item(look=EXPORT) for _ in range(4)]
		album = organize._album(self.user, "v_instagram", create=True)
		lens.add_to_album(album, self.user, known)
		like, out = self.item(look=EXPORT), self.item(look=REMUX, filename="tiktok_1.mp4")
		frappe.db.commit()
		organize.run(self.user)
		self.assertEqual(self.album("v_instagram"), {*known, like})
		self.assertEqual(sources.view_of(like)["level"], "probable")
		self.assertEqual(self.album("v_tiktok"), {out})
		lens.remove_from_album(organize.album_of(self.user, "v_tiktok"), self.user, [out])
		recheck.start(self.admin, {"user": self.user, "scope": "all", "kind": "video"})
		self.finish()
		self.assertEqual(self.album("v_tiktok"), set())
		self.assertNotEqual(sources.view_of(out)["origin"], "tiktok")

	def test_a_run_pauses_resumes_cancels_and_is_alone(self):
		items = [self.item(look=WHATSAPP) for _ in range(3)] + [
			self.item("photo", filename="IMG-20240101-WA0001.jpg")
		]
		self.seen()
		frappe.db.commit()
		got = recheck.start(self.admin, {"user": self.user, "scope": "all"})
		self.assertEqual((got["run"]["total"], got["run"]["left"]), (4, 4))
		with self.assertRaises(Exception):
			recheck.start(self.admin, {"user": self.user, "scope": "all"})
		recheck.control("pause")
		self.assertEqual(recheck.run()["state"], "paused")
		self.assertEqual(self.album("whatsapp"), set())
		recheck.control("resume")
		end = self.finish()
		self.assertEqual((end["run"], end["last"]["state"], end["last"]["done"]), (None, "done", 4))
		self.assertEqual(end["last"]["changes"]["added"]["whatsapp"], 4)
		self.assertEqual(self.album("whatsapp"), set(items))
		self.assertEqual(
			(end["videos"]["whatsapp"], end["videos"]["evaluated"], end["photos"]["evaluated"]), (3, 3, 1)
		)
		recheck.start(self.admin, {"user": self.user, "scope": "all"})
		recheck.control("cancel")
		self.assertEqual(recheck.overview(self.user)["last"]["state"], "cancelled")

	def test_a_busy_server_makes_it_wait(self):
		self.item(look=WHATSAPP)
		frappe.db.commit()
		recheck.start(self.admin, {"user": self.user, "scope": "all"})
		with mock.patch.object(recheck, "_busy", return_value="transfers"):
			self.assertEqual(recheck.run(), {"waiting": "transfers"})
		self.assertEqual(recheck.overview(self.user)["run"]["waiting"], "transfers")

	def test_one_album_the_unclassified_and_the_unsure(self):
		wa, unknown = self.item(look=WHATSAPP), self.item(look=EXPORT)
		photo = self.item("photo", filename="IMG_1.JPG")
		self.seen()
		frappe.db.commit()
		recheck.start(self.admin, {"user": self.user, "scope": "album", "category": "v_review"})
		end = self.finish()
		self.assertEqual(
			(end["last"]["total"], self.album("v_review"), self.album("whatsapp")), (2, {unknown}, set())
		)
		got = recheck.start(self.admin, {"user": self.user, "scope": "unclassified"})
		self.assertEqual(got["run"]["total"], 2)  # the unknown video and the photo
		self.finish()
		got = recheck.start(self.admin, {"user": self.user, "scope": "uncertain"})
		self.assertEqual((got["run"] or got["last"])["total"], 1)
		self.finish()
		self.assertTrue(wa and photo)

	def test_deleted_shared_and_manual_albums_are_respected(self):
		from cloudy_lens import lens

		a, b = self.item(look=WHATSAPP), self.item(look=WHATSAPP)
		own = lens.create_album(self.user, "Holiday", [a])
		frappe.db.commit()
		organize.run(self.user)
		album = organize.album_of(self.user, "whatsapp")
		frappe.db.delete("Lens Album Item", {"album": album})
		frappe.db.delete("Lens Album", {"name": album})
		recheck.start(self.admin, {"user": self.user, "scope": "all"})
		self.finish()
		self.assertIsNone(organize.album_of(self.user, "whatsapp"))
		recheck.start(self.admin, {"user": self.user, "scope": "all", "recreate": True})
		self.finish()
		self.assertEqual(self.album("whatsapp"), {a, b})
		c = self.item(look=WHATSAPP)
		frappe.db.commit()
		with mock.patch.object(organize, "_shared", return_value=True):
			recheck.start(self.admin, {"user": self.user, "scope": "all"})
			end = self.finish()
		self.assertEqual((end["last"]["changes"]["held"], c in self.album("whatsapp")), (1, False))
		self.assertEqual(frappe.get_all("Lens Album Item", filters={"album": own}, pluck="asset"), [a])

	def test_only_accounts_with_the_organiser_on(self):
		with self.assertRaises(Exception):
			recheck.start(self.admin, {"user": self.admin, "scope": "all"})
		self.assertNotIn(self.admin, [p["id"] for p in recheck.accounts()])
