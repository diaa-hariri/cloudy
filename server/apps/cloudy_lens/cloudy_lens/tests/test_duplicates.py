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
