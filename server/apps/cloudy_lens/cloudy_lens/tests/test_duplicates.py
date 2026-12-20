"""Duplicate candidates of a library come from that library alone (D-146): another account holding many
copies of the same picture neither appears among them nor hides a library's own near duplicate."""

import json
import uuid

import frappe
import numpy as np
from frappe.tests import IntegrationTestCase

from cloudy_lens import clip, dupes


class TestDuplicateCandidates(IntegrationTestCase):
	def setUp(self):
		clip.ensure_table()
		self.rows: list[str] = []
		self.owner = f"dup-{uuid.uuid4().hex[:8]}@cloudy-test.example"
		self.crowd = f"dup-{uuid.uuid4().hex[:8]}@cloudy-test.example"

	def tearDown(self):
		frappe.db.sql(f"delete from `{clip.TABLE}` where asset in %s", (tuple(self.rows),))
		frappe.db.commit()

	def add(self, owner: str, vector) -> str:
		asset = str(uuid.uuid4())
		frappe.db.sql(
			f"""insert into `{clip.TABLE}` (asset, owner_user, model, embedding, created)
			values (%s, %s, 'test', vec_fromtext(%s), now(6))""",
			(asset, owner, json.dumps([float(x) for x in vector])),
		)
		self.rows.append(asset)
		return asset

	def test_other_libraries_do_not_hide_a_near_duplicate(self):
		rng = np.random.default_rng(7)
		photo = rng.normal(size=clip.DIM)
		photo /= np.linalg.norm(photo)
		edit = photo + rng.normal(0, 0.004, clip.DIM)  # an edited copy, cosine distance about 0.01
		edit /= np.linalg.norm(edit)
		mine = self.add(self.owner, photo)
		copy = self.add(self.owner, edit)
		for _ in range(
			dupes.NEIGHBOURS * 4 + 24
		):  # another account: more exact copies than the index answers
			self.add(self.crowd, photo)
		frappe.db.commit()

		found = {n.asset: n.distance for n in dupes._exact_neighbours(mine, self.owner, 0.1)}
		self.assertEqual(set(found), {copy})
		self.assertAlmostEqual(found[copy], 1 - float(photo @ edit), places=4)
		# The index path (libraries above EXACT_LIMIT) is filtered to the owner as well.
		indexed = {n.asset for n in dupes._indexed_neighbours(mine, self.owner, 0.1)}
		self.assertLessEqual(indexed, {copy})


class TestNameAndHashCandidates(IntegrationTestCase):
	"""A file name or perceptual hash only proposes a pair; the pictures decide (Phase C, 2026-12-12)."""

	def test_copy_names_share_a_key(self):
		key = dupes.stem_key
		self.assertEqual(key("IMG_1234.JPG"), "img_1234")
		for copy in ("img_1234 (1).jpg", "IMG_1234 copy.jpeg", "IMG_1234 - Copie 2.HEIC", "IMG_1234-1.jpg"):
			self.assertEqual(key(copy), "img_1234", copy)
		self.assertEqual(key("Café.png"), key("CAFÉ.PNG"), "Unicode forms and case")
		self.assertNotEqual(key("IMG_1234.jpg"), key("IMG_1235.jpg"))
		self.assertEqual(key("IMG-20240101.jpg"), "img-20240101", "a date is not a copy number")

	def test_a_same_name_copy_is_found_when_the_index_misses_it_and_a_name_alone_never_pairs(self):
		from unittest import mock

		from cloudy_core.tests.utils import make_user

		clip.ensure_table()
		dupes.ensure_table()
		user = make_user("dupnames")
		rng = np.random.default_rng(11)
		made = []

		def asset(filename, vector, signature):
			name = str(uuid.uuid4())
			frappe.get_doc(
				{
					"doctype": "Lens Asset",
					"name": name,
					"owner_user": user,
					"filename": filename,
					"kind": "image",
					"content_type": "image/jpeg",
					"width": 4000,
					"height": 3000,
					"sha256": uuid.uuid4().hex * 2,
					"taken_at": "2024-05-01 10:00:00",
					"taken_source": "upload",
					"media_state": "ready",
					"dup_state": "pending",
				}
			).db_insert()
			v = vector / np.linalg.norm(vector)
			frappe.db.sql(
				f"""insert into `{clip.TABLE}` (asset, owner_user, model, embedding, signature, created)
				values (%s, %s, 'test', vec_fromtext(%s), unhex(%s), now(6))""",
				(name, user, json.dumps([float(x) for x in v]), bytes(signature).hex()),
			)
			made.append(name)
			return name

		try:
			picture = rng.normal(size=clip.DIM)
			pixels = rng.integers(0, 256, 1024, dtype=np.uint8)
			original = asset("IMG_0001.JPG", picture, pixels)
			copy = asset("IMG_0001 (1).jpg", picture + rng.normal(0, 0.001, clip.DIM), pixels)
			other = asset(
				"IMG_0001 copy.jpg", rng.normal(size=clip.DIM), rng.integers(0, 256, 1024, dtype=np.uint8)
			)
			self.assertEqual(
				set(
					dupes.name_candidates(
						frappe._dict(name=original, filename="IMG_0001.JPG", kind="image"), user
					)
				),
				{copy, other},
			)
			for name, phash in (
				(original, "0f0f0f0f0f0f0f0f"),
				(copy, "0f0f0f0f0f0f0f0e"),
				(other, "f0f0f0f00f0f0f0f"),
			):
				frappe.db.set_value("Lens Asset", name, "phash", phash)
			self.assertEqual(
				dupes.phash_candidates(
					frappe._dict(name=original, phash="0f0f0f0f0f0f0f0f", kind="image"), user
				),
				[copy],
				"one bit apart is a candidate, 32 bits apart is not",
			)
			with (
				mock.patch.object(dupes, "_exact_neighbours", return_value=[]),
				mock.patch.object(dupes, "_indexed_neighbours", return_value=[]),
			):  # the vector index answers nothing: only the name proposes
				dupes.detect(user)
			pairs = {
				frozenset((x, y)): level
				for x, y, level in frappe.db.sql(
					f"select a, b, level from `{dupes.PAIRS}` where owner_user = %s", user
				)
			}
			self.assertEqual(pairs.get(frozenset((original, copy))), "identical")
			self.assertNotIn(frozenset((original, other)), pairs, "same name, another picture")
			self.assertNotIn(frozenset((copy, other)), pairs)
		finally:
			frappe.db.sql(f"delete from `{dupes.PAIRS}` where owner_user = %s", user)
			frappe.db.sql(f"delete from `{clip.TABLE}` where owner_user = %s", user)
			frappe.db.sql("delete from `tabLens Asset` where owner_user = %s", user)
			frappe.db.commit()
