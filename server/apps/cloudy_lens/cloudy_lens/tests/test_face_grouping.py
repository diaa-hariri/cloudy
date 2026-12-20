"""Recognition rule boundaries (face_grouping, D-172): synthetic unit embeddings only."""

import unittest

import numpy as np

from cloudy_lens import face_grouping as fg


def faces(rng, centre, n, noise=0.01):
	v = centre + rng.normal(size=(n, len(centre))) * noise
	return v / np.linalg.norm(v, axis=1, keepdims=True)


class TestCoreFaces(unittest.TestCase):
	def setUp(self):
		self.rng = np.random.default_rng(3)
		self.a, self.b = (c / np.linalg.norm(c) for c in self.rng.normal(size=(2, 128)))

	def place(self, emb):
		person = np.full(len(emb), -1)
		fg.place(
			emb,
			person,
			list(range(len(emb))),
			fg.Rules(max_distance=0.5, min_faces=3, support=2, margin=0.03),
		)
		return person

	def test_three_faces_start_a_person_two_wait(self):
		person = self.place(np.vstack([faces(self.rng, self.a, 3), faces(self.rng, self.b, 2)]))
		self.assertTrue((person[:3] >= 0).all() and len(set(person[:3])) == 1, person)
		self.assertTrue((person[3:] < 0).all(), "two faces never start a person")

	def test_people_stay_apart(self):
		person = self.place(np.vstack([faces(self.rng, self.a, 4), faces(self.rng, self.b, 3)]))
		self.assertEqual(len(set(person[:4])), 1)
		self.assertEqual(len(set(person[4:])), 1)
		self.assertNotEqual(person[0], person[4])
