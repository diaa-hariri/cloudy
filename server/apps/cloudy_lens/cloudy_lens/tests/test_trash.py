"""Emptying a large trash runs in the background (Production 2026-12-17): only what was in the trash when the
owner asked is deleted, in committed batches, and an interrupted request resumes where it stopped."""

import uuid
from unittest import mock

import frappe
from frappe.tests import IntegrationTestCase

from cloudy_lens import lens


class TestEmptyTrashInBackground(IntegrationTestCase):
	def setUp(self):
		from cloudy_core.tests.utils import make_user

		self.user = make_user("purge")
		self.made: list[str] = []

	def tearDown(self):
		if self.made:
			frappe.db.delete("Lens Asset", {"name": ("in", self.made)})
		frappe.db.sql(
			"delete from `tabDefaultValue` where parent = %s and defkey = %s", (lens.PURGE_PARENT, self.user)
		)
		frappe.db.commit()

	def asset(self, trashed: int, trashed_at: str | None = None) -> str:
		name = str(uuid.uuid4())
		frappe.get_doc(
			{
				"doctype": "Lens Asset",
				"name": name,
				"owner_user": self.user,
				"filename": "IMG.JPG",
				"kind": "image",
				"content_type": "image/jpeg",
				"sha256": uuid.uuid4().hex * 2,
				"taken_at": "2024-05-01 10:00:00",
				"taken_source": "upload",
				"media_state": "ready",
				"trashed": trashed,
				"trashed_at": trashed_at,
			}
		).db_insert()
		self.made.append(name)
		return name

	def test_only_the_requested_trash_goes_in_batches_and_an_interruption_resumes(self):
		calls = []

		def delete(user, ids, action):
			calls.append(len(ids))
			frappe.db.delete("Lens Asset", {"name": ("in", ids)})

		requested = [self.asset(1, "2026-01-01 10:00:00") for _ in range(lens.PURGE_BATCH * 2 + 3)]
		kept = self.asset(0)
		frappe.db.commit()
		status = lens.request_empty_trash(self.user)
		self.assertEqual((status["deleting"], status["remaining"]), (True, len(requested)))
		later = self.asset(1, "2999-01-01 00:00:00")  # trashed after the request: waits for the next one
		restored = requested.pop()
		frappe.db.set_value("Lens Asset", restored, {"trashed": 0, "trashed_at": None})
		frappe.db.commit()

		with (
			mock.patch.object(lens, "apply", side_effect=delete),
			mock.patch.object(lens, "PURGE_SECONDS", 0),
		):
			lens.purge_trash(self.user)  # interrupted after one batch (its time share is used up)
		self.assertEqual(calls, [lens.PURGE_BATCH])
		self.assertEqual(lens.trash_status(self.user)["remaining"], len(requested) - lens.PURGE_BATCH)

		with mock.patch.object(lens, "apply", side_effect=delete):
			lens.purge_trash(self.user)  # the scheduler's next run finishes it
		self.assertTrue(all(n <= lens.PURGE_BATCH for n in calls))
		left = set(frappe.get_all("Lens Asset", filters={"owner_user": self.user}, pluck="name"))
		self.assertEqual(left, {kept, later, restored})
		self.assertFalse(lens.trash_status(self.user)["deleting"])
