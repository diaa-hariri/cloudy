"""People: recognition rules, durable corrections, reassessment of automatic groups and pictures (D-172).

Synthetic faces only: embeddings are random unit vectors around a few random "identities" (no image, no
person, no biometric data); photos are synthetic uploads of random bytes.
"""

import base64
import hashlib
import time
import uuid
from unittest.mock import patch

import frappe
import numpy as np
from cloudy_core.api.router import ApiError
from cloudy_core.tests import test_storage
from cloudy_core.tests.utils import purge_test_app_data

from cloudy_lens import faces, lens

DIM = faces.DIM


class TestPeople(test_storage.StorageCase):
	def setUp(self):
		super().setUp()
		self.rng = np.random.default_rng(17)
		self.centres = {k: self.unit(self.rng.normal(size=DIM)) for k in "ABCD"}

	def tearDown(self):
		frappe.db.rollback()
		for table in (faces.REVIEWS, faces.REGROUP, faces.REJECTS):
			frappe.db.sql(f"delete from `{table}` where owner_user = %s", self.user)
		frappe.db.sql("delete from `tabCloudy Notification` where user = %s", self.user)
		frappe.db.commit()
		purge_test_app_data()
		super().tearDown()

	# --- synthetic library ---

	@staticmethod
	def unit(v):
		v = np.asarray(v, dtype=np.float32)
		return v / np.linalg.norm(v)

	def emb(self, who: str, spread: float = 0.1) -> str:
		"""A face of identity `who`: cosine distance to its centre about spread^2 / 2."""
		v = self.centres[who] + spread * self.unit(self.rng.normal(size=DIM))
		return base64.b64encode(self.unit(v).astype("<f4").tobytes()).decode()

	def photo(self) -> str:
		sha = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
		up = self.ticket(sha=sha, app="lens", content_type="image/jpeg")
		intent, done = self.finish(up["upload_id"], sha=sha)
		name = frappe.db.get_value("Lens Asset", {"owner_user": self.user, "blob": intent["blob_id"]}, "name")
		if not name:
			name, _ = lens.create_asset(self.user, frappe.get_doc("Cloudy Object Ref", done["ref_id"]))
		frappe.db.set_value("Lens Asset", name, {"width": 4000, "height": 3000}, update_modified=False)
		return name

	def face(
		self, asset: str, embedding: str, x: float = 0.1, person=None, quality=None, source="auto"
	) -> str:
		doc = frappe.get_doc(
			{
				"doctype": "Lens Face",
				"owner_user": self.user,
				"asset": asset,
				"x1": x,
				"y1": 0.1,
				"x2": x + 0.1,
				"y2": 0.25,
				"score": 0.95,
				"embedding": embedding,
				"model": faces.MODEL,
				"source": source,
				"thumb": uuid.uuid4().hex[:16],
				"person": person,
				"quality": quality or 0,
				"quality_at": frappe.utils.now_datetime() if quality is not None else None,
			}
		)
		doc.db_insert()
		return doc.name

	def library(self, counts: dict[str, int], spread: float = 0.1) -> dict[str, list[tuple[str, str]]]:
		"""Photos with one face each: {identity: [(asset, face), ...]}."""
		out = {}
		for who, n in counts.items():
			out[who] = []
			for _ in range(n):
				a = self.photo()
				out[who].append((a, self.face(a, self.emb(who, spread))))
		return out

	def person_of(self, face: str):
		return frappe.db.get_value("Lens Face", face, "person")

	def recognize(self):
		return faces._recognize(self.user)

	# --- recognition ---

	def test_recognition_groups_people_and_leaves_ambiguous_faces(self):
		lib = self.library({"A": 6, "B": 6})
		middle = self.photo()
		# Exactly between A and B: close to both, so neither may claim it.
		between = self.face(
			middle,
			base64.b64encode(
				self.unit(self.centres["A"] + self.centres["B"]).astype("<f4").tobytes()
			).decode(),
		)
		self.recognize()
		a = {self.person_of(f) for _, f in lib["A"]}
		b = {self.person_of(f) for _, f in lib["B"]}
		self.assertEqual(len(a), 1)
		self.assertEqual(len(b), 1)
		self.assertNotEqual(a, b)
		self.assertIsNone(self.person_of(between))

	def test_one_look_alike_does_not_pull_a_face_in(self):
		# Varied photos of A: centre plus a strong variation of their own (about 0.39 apart).
		ca = self.centres["A"]
		own = []
		for _ in range(6):
			u = self.rng.normal(size=DIM)
			own.append(self.unit(u - (u @ ca) * ca))
		enc = lambda v: base64.b64encode(self.unit(v).astype("<f4").tobytes()).decode()  # noqa: E731
		fa = [self.face(self.photo(), enc(ca + 0.8 * u)) for u in own]
		self.recognize()
		pa = self.person_of(fa[0])
		self.assertTrue(pa)
		self.assertEqual({self.person_of(f) for f in fa}, {pa})
		# Someone else who shares only the first photo's variation: close to that photo (0.38), far from
		# the others. The former single-link rule attached it to A; with support it stays unassigned.
		lone = self.face(self.photo(), enc(own[0]))
		self.recognize()
		self.assertIsNone(self.person_of(lone))

	# --- corrections ---

	def test_not_this_person_persists_through_recognition_and_rescans(self):
		lib = self.library({"A": 6})
		self.recognize()
		pa = self.person_of(lib["A"][0][1])
		wrong = lib["A"][:2]
		result = faces.correct(self.user, pa, [a for a, _ in wrong], "remove")
		self.assertEqual(result["changed"], 2)
		for asset, face in wrong:
			self.assertIsNone(self.person_of(face))
			self.assertTrue(frappe.db.exists("Lens Asset", {"name": asset, "trashed": 0}))  # photo kept
		self.recognize()
		for _, face in wrong:
			self.assertNotEqual(self.person_of(face), pa)
		# A rescan finds the same face again (same box): the record and its correction stay.
		asset, face = wrong[0]
		frappe.db.set_value("Lens Asset", asset, "faces_state", "processing", update_modified=False)
		row = frappe.db.get_value("Lens Face", face, ["x1", "y1", "x2", "y2", "embedding"], as_dict=True)
		faces.report(
			{
				"asset": asset,
				"faces": [
					{
						"box": [row.x1, row.y1, row.x2, row.y2],
						"score": 0.97,
						"embedding": row.embedding,
						"thumb": "",
					}
				],
			}
		)
		self.assertTrue(frappe.db.exists("Lens Face", face))
		self.recognize()
		self.assertNotEqual(self.person_of(face), pa)
		self.assertEqual(faces.person(self.user, pa)["faces"], 4)  # counts follow at once

	def test_photo_with_several_people_changes_only_that_persons_face(self):
		lib = self.library({"A": 5, "B": 5})
		group = self.photo()
		fa = self.face(group, self.emb("A"), x=0.1)
		fb = self.face(group, self.emb("B"), x=0.6)
		self.recognize()
		pa, pb = self.person_of(fa), self.person_of(fb)
		self.assertTrue(pa and pb and pa != pb)
		faces.correct(self.user, pa, [group], "remove")
		self.assertIsNone(self.person_of(fa))
		self.assertEqual(self.person_of(fb), pb)  # the other person in the photo is preserved
		self.assertEqual(self.person_of(lib["B"][0][1]), pb)

	def test_reassign_new_person_and_undo(self):
		lib = self.library({"A": 6, "B": 5})
		self.recognize()
		pa, pb = self.person_of(lib["A"][0][1]), self.person_of(lib["B"][0][1])
		moved = [a for a, _ in lib["A"][:2]]
		r = faces.correct(self.user, pa, moved, "move", target=pb)
		self.assertEqual(r["person"]["id"], pb)
		self.assertEqual({self.person_of(f) for _, f in lib["A"][:2]}, {pb})
		self.recognize()
		self.assertEqual({self.person_of(f) for _, f in lib["A"][:2]}, {pb})  # the user's choice holds
		r2 = faces.correct(self.user, pa, [lib["A"][2][0]], "new", name="Synthetic C")
		self.assertEqual(r2["person"]["name"], "Synthetic C")
		faces.undo(self.user, r2["undo"])
		self.assertEqual(self.person_of(lib["A"][2][1]), pa)
		faces.ensure_rejections()
		self.assertFalse(
			frappe.db.sql(f"select 1 from `{faces.REJECTS}` where face = %s", lib["A"][2][1])
		)  # undo also forgets the "not this person"

	def test_merge_keeps_corrections(self):
		lib = self.library({"A": 6, "B": 6})
		self.recognize()
		pa, pb = self.person_of(lib["A"][0][1]), self.person_of(lib["B"][0][1])
		face_off = lib["A"][0][1]
		faces.correct(self.user, pa, [lib["A"][0][0]], "remove")
		faces.merge(self.user, pb, [pa])  # the user says A and B are one person
		self.assertEqual(self.person_of(lib["A"][1][1]), pb)
		self.recognize()
		self.assertNotEqual(self.person_of(face_off), pb)  # "not A" now means "not the merged person"

	def test_merge_can_be_undone_with_names_corrections_and_covers(self):
		lib = self.library({"A": 6, "B": 6})
		self.recognize()
		pa, pb = self.person_of(lib["A"][0][1]), self.person_of(lib["B"][0][1])
		faces.update_person(self.user, pa, {"name": "Synthetic Ada"})
		faces.update_person(self.user, pb, {"name": "Synthetic Bea", "favorite": True})
		faces.correct(self.user, pa, [lib["A"][0][0]], "remove")  # "not Ada", kept through merge and undo
		faces.correct(self.user, pa, [lib["A"][3][0]], "cover")
		before_a = frappe.db.get_value("Lens Person", pa, ["label", "cover_face", "cover_manual"])
		merged = faces.merge(self.user, pb, [pa])
		self.assertFalse(frappe.db.exists("Lens Person", pa))
		frappe.cache.delete_keys("cloudy:")  # durable: kept in the database, not the cache
		self.assertEqual(faces.undo(self.user, merged["undo"])["restored"], 5)
		self.assertEqual(
			frappe.db.get_value("Lens Person", pa, ["label", "cover_face", "cover_manual"]), before_a
		)
		self.assertEqual({self.person_of(f) for _, f in lib["A"][1:]}, {pa})
		self.assertEqual({self.person_of(f) for _, f in lib["B"]}, {pb})
		self.assertEqual(frappe.db.get_value("Lens Person", pb, ["label", "favorite"]), ("Synthetic Bea", 1))
		self.recognize()
		self.assertNotEqual(self.person_of(lib["A"][0][1]), pa)  # "not Ada" holds again for Ada
		with self.assertRaises(ApiError):  # once only
			faces.undo(self.user, merged["undo"])

	def test_cover_choice_can_be_undone_and_undo_is_private_and_expires(self):
		assets = [self.photo() for _ in range(3)]
		fs = [self.face(x, self.emb("A"), quality=q) for x, q in zip(assets, (0.9, 0.2, 0.3), strict=True)]
		self.recognize()
		pa = self.person_of(fs[0])
		cover = lambda: frappe.db.get_value("Lens Person", pa, ["cover_face", "cover_manual"])  # noqa: E731
		chosen = faces.correct(self.user, pa, [assets[1]], "cover")
		self.assertEqual(cover(), (fs[1], fs[1]))
		self.assertNotIn("undo", chosen["person"])
		with self.assertRaises(ApiError):  # another account cannot use the token
			faces.undo("someone-else@cloudy-test.example", chosen["undo"])
		faces.undo(self.user, chosen["undo"])
		self.assertEqual(cover(), (fs[0], None))
		manual = faces.update_person(self.user, pa, {"cover_face": fs[2]})
		auto = faces.update_person(self.user, pa, {"cover_auto": True})
		self.assertEqual(cover(), (fs[0], None))
		faces.undo(self.user, auto["undo"])  # back to the photo chosen by hand
		self.assertEqual(cover(), (fs[2], fs[2]))
		self.assertNotIn("undo", faces.update_person(self.user, pa, {"favorite": True}))  # not a cover change
		frappe.db.sql(f"update `{faces.UNDOS}` set expires = '2000-01-01' where token = %s", manual["undo"])
		with self.assertRaises(ApiError):
			faces.undo(self.user, manual["undo"])
		faces.expire_undos()
		self.assertFalse(frappe.db.sql(f"select 1 from `{faces.UNDOS}` where token = %s", manual["undo"]))

	# --- reassessment of automatic groups ---

	def test_regroup_splits_untouched_groups_only_and_can_be_reverted(self):
		mixed = str(uuid.uuid4())
		named = str(uuid.uuid4())
		for name, label in ((mixed, None), (named, "Synthetic named")):
			frappe.get_doc(
				{"doctype": "Lens Person", "name": name, "owner_user": self.user, "label": label}
			).db_insert()
		a = [self.face(self.photo(), self.emb("A"), person=mixed) for _ in range(8)]
		c = [self.face(self.photo(), self.emb("C"), person=mixed) for _ in range(5)]
		kept_named = [self.face(self.photo(), self.emb(w), person=named) for w in "AAAACCCC"]
		result = faces.regroup(self.user, "test-run")
		self.assertEqual(result["split"], 1)
		self.assertEqual({self.person_of(f) for f in a}, {mixed})  # the largest part keeps the person
		others = {self.person_of(f) for f in c}
		self.assertEqual(len(others), 1)
		self.assertNotIn(mixed, others)
		self.assertEqual({self.person_of(f) for f in kept_named}, {named})  # named people are not touched
		self.assertEqual(faces.regroup(self.user, "test-run")["checked"], 0)  # resumable: nothing twice
		faces.regroup_revert(self.user, "test-run")
		self.assertEqual({self.person_of(f) for f in a + c}, {mixed})

	def check(self, pid: str) -> dict:
		"""Start a check and run its background job here (or wait for a worker that took it)."""
		started = faces.request_review(self.user, pid)
		frappe.db.commit()
		faces.run_review(started["run"])
		for _ in range(120):
			status = faces.review_status(self.user, pid)
			if not status["active"]:
				return status
			time.sleep(0.5)
		self.fail("check did not finish")

	def test_user_checks_a_group_confirmed_faces_stay_and_undo_restores(self):
		mixed = str(uuid.uuid4())
		frappe.get_doc(
			{"doctype": "Lens Person", "name": mixed, "owner_user": self.user, "label": "Synthetic mixed"}
		).db_insert()
		a = [self.face(self.photo(), self.emb("A"), person=mixed) for _ in range(5)]
		# The smaller part holds the faces the user confirmed: it is the person, the larger part leaves.
		c = [self.face(self.photo(), self.emb("C"), person=mixed, source="user") for _ in range(2)]
		c += [self.face(self.photo(), self.emb("C"), person=mixed) for _ in range(2)]
		status = self.check(mixed)
		self.assertEqual(status["state"], "done")
		self.assertEqual(status["result"]["people"], 1)
		# The owner is told the check finished (it ran in the background), with a link to the person.
		told = frappe.db.get_value(
			"Cloudy Notification",
			{"user": self.user, "kind": "lens.people.check_changed"},
			["category", "link"],
			as_dict=True,
		)
		self.assertEqual((told.category, told.link), ("processing", f"/lens/people/{mixed}"))
		self.assertEqual({self.person_of(f) for f in c}, {mixed})
		moved = {self.person_of(f) for f in a}
		self.assertEqual(len(moved), 1)
		self.assertNotIn(mixed, moved)
		self.assertEqual(faces.review_undo(self.user, status["run"])["restored"], 5)
		self.assertEqual({self.person_of(f) for f in a + c}, {mixed})
		self.assertFalse(frappe.db.exists("Lens Person", moved.pop()))  # the new person went with Undo

	ROW = "(" + ", ".join(["%s"] * 15) + ")"

	def bulk_faces(self, person: str, who: str, n: int, assets: list[str], source: str = "auto") -> list[str]:
		names, rows = [], []
		now = frappe.utils.now_datetime()
		for i in range(n):
			name = str(uuid.uuid4())
			names.append(name)
			rows.append(
				(name, now, now, self.user, assets[i % len(assets)], 0.1, 0.1, 0.2, 0.25, 0.95,
				 self.emb(who), faces.MODEL, source, uuid.uuid4().hex[:16], person)
			)  # fmt: skip
		for i in range(0, len(rows), 500):
			part = rows[i : i + 500]
			frappe.db.sql(
				f"""insert into `tabLens Face` (name, creation, modified, owner_user, asset, x1, y1, x2, y2, score,
				embedding, model, source, thumb, person) values {", ".join([self.ROW] * len(part))}""",
				[v for r in part for v in r],
			)
		return names

	def test_large_group_is_checked_in_the_background(self):
		"""6,000 faces in one person (three identities mixed by the former rule)."""
		big = str(uuid.uuid4())
		frappe.get_doc(
			{"doctype": "Lens Person", "name": big, "owner_user": self.user, "label": "Synthetic large"}
		).db_insert()
		assets = [self.photo() for _ in range(40)]
		a = self.bulk_faces(big, "A", 4000, assets)
		confirmed = self.bulk_faces(big, "A", 3, assets, source="user")
		c = self.bulk_faces(big, "C", 1497, assets)
		d = self.bulk_faces(big, "D", 500, assets)
		# The chosen picture is a C face: it stays with the person; a rejection stays recorded.
		frappe.db.set_value("Lens Person", big, {"cover_face": c[0], "cover_manual": c[0], "cover_locked": 1})
		faces._reject_pairs(self.user, [(a[0], str(uuid.uuid4()))])
		frappe.db.commit()

		started = faces.request_review(self.user, big)
		self.assertEqual((started["state"], started["total"]), ("queued", 6000))
		self.assertEqual(faces.request_review(self.user, big)["run"], started["run"])  # no second check
		frappe.db.commit()
		t0 = time.monotonic()
		faces.run_review(started["run"])
		seconds = time.monotonic() - t0
		status = faces.review_status(self.user, big)
		self.assertEqual(status["state"], "done", status)
		self.assertEqual(status["done"], status["total"])
		self.assertLess(seconds, 120)
		print(f"\n6,000-face check: {seconds:.1f} s, result {status['result']}")
		self.assertEqual({self.person_of(f) for f in a + confirmed}, {big})
		self.assertEqual(self.person_of(c[0]), big)  # the chosen picture never moves
		moved_c = {self.person_of(f) for f in c[1:]}
		moved_d = {self.person_of(f) for f in d}
		self.assertEqual(len(moved_c), 1)
		self.assertEqual(len(moved_d), 1)
		self.assertNotIn(big, moved_c | moved_d)
		self.assertEqual(
			frappe.db.get_value("Lens Person", big, ["label", "cover_manual"]), ("Synthetic large", c[0])
		)
		faces.ensure_rejections()
		self.assertTrue(frappe.db.sql(f"select 1 from `{faces.REJECTS}` where face = %s", a[0]))

		undo = faces.review_undo(self.user, status["run"])
		self.assertEqual(undo["restored"], len(c) - 1 + len(d))
		self.assertEqual({self.person_of(f) for f in a + c + d}, {big})

	def test_interrupted_check_resumes_and_a_failed_apply_changes_nothing(self):
		mixed = str(uuid.uuid4())
		frappe.get_doc({"doctype": "Lens Person", "name": mixed, "owner_user": self.user}).db_insert()
		assets = [self.photo() for _ in range(4)]
		a = self.bulk_faces(mixed, "A", 300, assets)
		c = self.bulk_faces(mixed, "C", 100, assets)
		frappe.db.commit()
		run = faces.request_review(self.user, mixed)["run"]
		frappe.db.commit()
		# A failure in the middle of the apply (after faces were updated): rolled back as a whole.
		real = frappe.db.sql

		def failing(query, *args, **kwargs):
			if str(query).lstrip().startswith(f"insert ignore into `{faces.REGROUP}`"):
				raise RuntimeError("simulated crash")
			return real(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", side_effect=failing):
			with self.assertRaises(RuntimeError):
				faces.run_review(run)
		self.assertEqual({self.person_of(f) for f in a + c}, {mixed})
		self.assertEqual(faces.review_status(self.user, mixed)["state"], "failed")
		self.assertFalse(
			frappe.db.sql(f"select 1 from `{faces.REGROUP}` where run = %s and kind = 'face'", run)
		)
		# A worker killed while computing: the cron finds the stale run and it completes.
		run = faces.request_review(self.user, mixed)["run"]
		frappe.db.sql(
			f"update `{faces.REVIEWS}` set state = 'computing', updated = now() - interval 1 hour where run = %s",
			run,
		)
		frappe.db.commit()
		with patch.object(faces, "_enqueue_review") as enqueue:
			faces.resume_reviews()
		enqueue.assert_called_with(run)
		faces.run_review(run)
		self.assertEqual(faces.review_status(self.user, mixed)["state"], "done")
		self.assertEqual(len({self.person_of(f) for f in c}), 1)
		self.assertNotIn(mixed, {self.person_of(f) for f in c})

	# --- pictures ---

	def test_covers_automatic_manual_trash_restore_and_reassignment(self):
		assets = [self.photo() for _ in range(5)]
		fs = [
			self.face(x, self.emb("A"), quality=q)
			for x, q in zip(assets, (0.2, 0.9, 0.4, 0.3, 0.5), strict=True)
		]
		self.recognize()
		pa = self.person_of(fs[0])
		cover = lambda: frappe.db.get_value("Lens Person", pa, ["cover_face", "cover_manual"])  # noqa: E731
		self.assertEqual(cover()[0], fs[1])  # automatic: the best-rated face
		faces.correct(self.user, pa, [assets[2]], "cover")
		self.assertEqual(cover(), (fs[2], fs[2]))
		lens.apply(self.user, [assets[2]], "trash")
		self.assertEqual(cover(), (fs[1], fs[2]))  # in the trash: automatic meanwhile, the choice is kept
		lens.apply(self.user, [assets[2]], "restore")
		self.assertEqual(cover(), (fs[2], fs[2]))  # restored: the user's choice is back
		faces.correct(self.user, pa, [assets[2]], "remove")
		self.assertEqual(cover(), (fs[1], None))  # no longer this person: back to automatic
		faces.correct(self.user, pa, [assets[4]], "cover")
		faces.update_person(self.user, pa, {"cover_auto": True})
		self.assertEqual(cover(), (fs[1], None))
		faces.correct(self.user, pa, [assets[3]], "cover")
		faces.forget_assets([assets[3]])  # deleted for good
		self.assertEqual(cover(), (fs[1], None))

	def test_quality_reports_rate_faces_and_choose_pictures(self):
		assets = [self.photo() for _ in range(4)]
		fs = [self.face(x, self.emb("A")) for x in assets]
		self.recognize()
		pa = self.person_of(fs[0])
		faces.quality_report({"asset": assets[3], "faces": [{"id": fs[3], "quality": 0.97}]})
		self.assertEqual(frappe.db.get_value("Lens Person", pa, "cover_face"), fs[3])
		faces.quality_report({"asset": assets[0], "faces": [{"id": fs[1], "quality": 1.0}]})  # wrong asset
		self.assertFalse(frappe.db.get_value("Lens Face", fs[1], "quality_at"))
