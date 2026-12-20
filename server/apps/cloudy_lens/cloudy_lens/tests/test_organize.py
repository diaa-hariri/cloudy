"""Library organisation rules (D-175 part 4) on synthetic facts: device evidence, video container marks, names
and frame text decide; uncertain items go to review. No database needed beyond the test site."""

import unittest

from cloudy_lens import organize


def facts(**kw) -> dict:
	base = {
		"name": "a1",
		"filename": "IMG_0001.JPG",
		"folder": "",
		"content_type": "image/jpeg",
		"kind": "photo",
		"width": 4032,
		"height": 3024,
		"duration": None,
		"camera_make": None,
		"tags": {},
		"origin": {},
		"ocr": "",
		"smart": False,
		"ocr_done": True,
		"dup_group": None,
		"dup_state": None,
		"dup_level": None,
	}
	base.update(kw)
	return base


def decide(prob=None, **kw) -> organize.Decisions:
	d = organize.Decisions()
	organize.classify(facts(**kw), prob or {}, d)
	d.settle()
	return d


def video(marks="", **kw) -> dict:
	out = {
		"kind": "video",
		"content_type": "video/mp4",
		"filename": "clip.mp4",
		"width": 1080,
		"height": 1920,
		"duration": 20,
		"tags": {"video_marks": marks, "signals": 1},
	}
	out.update(kw)
	return out


class TestOrganizeRules(unittest.TestCase):
	def test_device_evidence_comes_first(self):
		d = decide(origin={"subtypes": ["screenshot"], "app_albums": ["whatsapp"]})
		self.assertIn("a1", d.sure["screenshot"])
		self.assertIn("a1", d.sure["whatsapp"])
		self.assertIn("device-subtype", " ".join(d.why["a1"]))
		self.assertIn("a1", decide(origin={"app_albums": ["messenger"]}).sure["facebook"])

	def test_names_and_tags(self):
		self.assertIn("a1", decide(filename="IMG-20240101-WA0001.jpg").sure["whatsapp"])
		self.assertIn("a1", decide(filename="Screenshot 2024-01-01 at 10.00.00.png").sure["screenshot"])
		self.assertIn("a1", decide(filename="photo_2024-01-01_10-00-00.jpg").sure["telegram"])
		self.assertIn("a1", decide(tags={"software": "TEEditor"}).sure["tiktok"])
		png = decide(content_type="image/png", width=1179, height=2556)
		self.assertIn("a1", png.sure["screenshot"])

	def test_a_camera_photo_is_left_alone(self):
		d = decide(camera_make="Apple", tags={"make": "Apple", "date_original": "2024:01:01 10:00:00"})
		self.assertFalse(any(d.sure.values()))

	def test_uncertain_goes_to_review_until_settled(self):
		d = decide(width=1179, height=2556, smart=True, prob={"screenshot": 0.2})
		self.assertIn("a1", d.sure["review"])
		self.assertNotIn("a1", d.sure["screenshot"])
		d = decide(width=1179, height=2556, smart=True, prob={"screenshot": 0.9})
		self.assertIn("a1", d.sure["screenshot"])
		self.assertNotIn("a1", d.sure["review"])

	def test_videos_by_container_marks(self):
		self.assertIn("a1", decide(**video("apple_cam,gps")).sure["v_personal"])
		self.assertIn("a1", decide(**video("tiktok_id,lavf")).sure["v_tiktok"])
		self.assertIn("a1", decide(**video("lavf", width=1920, height=1080)).sure["v_downloaded"])
		self.assertIn("a1", decide(**video("", ocr="follow @someone.here on instagram")).sure["v_instagram"])
		self.assertIn("a1", decide(**video("", ocr="tiktok youtube")).sure["v_social"])

	def test_a_camera_video_with_a_platform_mark_is_reviewed(self):
		d = decide(**video("apple_cam", ocr="tiktok"))
		self.assertIn("a1", d.sure["v_review"])
		self.assertNotIn("a1", d.sure["v_personal"])

	def test_screen_recordings(self):
		d = decide(**video("", origin={"subtypes": ["screen_recording"]}))
		self.assertIn("a1", d.sure["screenrec"])
		self.assertFalse(d.sure["v_personal"] | d.sure["v_downloaded"])
		self.assertIn(
			"a1",
			decide(**video("", filename="RPReplay_Final1.mp4", width=886, height=1920)).sure["screenrec"],
		)

	def test_short_and_duplicates(self):
		self.assertIn("a1", decide(**{**video("apple_cam"), "duration": 1.5}).sure["short"])
		self.assertIn("a1", decide(dup_group="g", dup_state="open", dup_level="similar").sure["similar"])
		self.assertIn("a1", decide(dup_group="g", dup_state="open", dup_level="exact").sure["duplicates"])
		self.assertFalse(decide(dup_group="g", dup_state="resolved", dup_level="exact").sure["duplicates"])

	def test_titles_are_localised_and_legacy_titles_known(self):
		for key, titles in organize.TITLES.items():
			self.assertEqual(len(titles), 3, key)
			self.assertTrue(all(titles), key)
		self.assertEqual(organize.LEGACY_TITLES["Captures d'écran"], "screenshot")
		self.assertEqual(organize.LEGACY_TITLES["WhatsApp"], "whatsapp")
		self.assertEqual(organize.LEGACY_TITLES["Videos to Review"], "v_review")
