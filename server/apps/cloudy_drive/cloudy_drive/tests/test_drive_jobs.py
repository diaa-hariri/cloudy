"""Drive data around destructive jobs (incident of 2026-12-07, D-109): every scheduled job of the Cloudy
apps spares a healthy Drive, and the trash purge keeps items whose trash date is empty."""

import frappe
from cloudy_core.storage import engine
from cloudy_core.tests import test_storage
from cloudy_core.tests.utils import purge_test_app_data, run_scheduled_jobs

from cloudy_drive import drive, recovery


class TestDriveJobs(test_storage.StorageCase):
	def tearDown(self):
		purge_test_app_data()
		super().tearDown()

	def test_scheduled_jobs_spare_the_drive(self):
		root = drive.root_of(self.user).name
		kept = drive.create_folder(self.user, root, "Projects")
		undated = drive.create_folder(self.user, root, "Old")
		drive.trash(self.user, undated.name)
		frappe.db.set_value("Drive Node", undated.name, "trashed_at", None)
		frappe.db.commit()

		run_scheduled_jobs()
		drive.purge_expired_trash()

		for node in (kept, undated):
			self.assertTrue(frappe.db.exists("Drive Node", node.name), node.name)
		self.assertTrue(frappe.db.exists("Drive Node", root))

	def test_unreferenced_files_are_recovered_into_drive(self):
		import hashlib
		import uuid

		sha = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
		up = self.ticket(sha=sha, content_type="image/png")
		intent, done = self.finish(up["upload_id"], sha=sha)
		engine.delete_ref(self.user, done["ref_id"])
		frappe.db.commit()

		plan = recovery.adopt_unreferenced(self.user)  # dry run: nothing changes
		self.assertEqual([p["blob"] for p in plan], [intent["blob_id"]])
		self.assertEqual(frappe.db.get_value("Cloudy Blob", intent["blob_id"], "state"), "gc_candidate")

		done_plan = recovery.adopt_unreferenced(self.user, apply=True)
		node = frappe.db.get_value(
			"Drive Node", done_plan[0]["node"], ["title", "parent_node", "size"], as_dict=True
		)
		self.assertTrue(node.title.startswith("Recovered "))
		self.assertEqual(node.parent_node, drive.recovered_folder(self.user).name)
		self.assertEqual(frappe.db.get_value("Cloudy Blob", intent["blob_id"], "state"), "committed")
		self.assertEqual(recovery.adopt_unreferenced(self.user), [])


class TestDriveCounts(TestDriveJobs):
	def test_counts_follow_each_page(self):
		root = drive.root_of(self.user).name
		a = drive.create_folder(self.user, root, "A")
		drive.create_folder(self.user, a.name, "Inside")  # not at the top
		b = drive.create_folder(self.user, root, "B")
		old = drive.create_folder(self.user, root, "Old")
		drive.set_favorite(self.user, b.name, True)
		drive.trash(self.user, old.name)
		self.assertEqual(drive.counts(self.user), {"items": 2, "folders": 2, "favorites": 1, "trash": 1})

	def test_locations_name_the_folders_above_each_item(self):
		root = drive.root_of(self.user).name
		a = drive.create_folder(self.user, root, "Travel")
		b = drive.create_folder(self.user, a.name, "Lisbon")
		where = drive.locations([drive.node(b.name), drive.node(a.name)], self.user)
		self.assertEqual([x["name"] for x in where[b.name]], ["My Drive", "Travel"])
		self.assertTrue(where[a.name][0]["is_root"])
		self.assertEqual(drive.space_usage(self.user)["documents_bytes"], 0)

	def test_folder_colours_counts_and_content(self):
		from cloudy_core.api.router import ApiError

		root = drive.root_of(self.user).name
		a = drive.create_folder(self.user, root, "Bills", color="mem")
		drive.create_folder(self.user, a.name, "2026")
		view = drive.view(drive.node(a.name), self.user)
		self.assertEqual((view["color"], view["items"]), ("mem", 1))
		drive.update(self.user, a.name, None, None, None, color="ok", set_color=True)
		self.assertEqual(drive.view(drive.node(a.name), self.user)["color"], "ok")  # default, stored empty
		self.assertIsNone(frappe.db.get_value("Drive Node", a.name, "color"))
		with self.assertRaises(ApiError):
			drive.create_folder(self.user, root, "Odd", color="pink")
		self.assertEqual(drive.content_summary(drive.node(a.name)), {"files": 0, "bytes": 0})

	def test_admin_summary_counts_files_only(self):
		from frappe.utils import add_days, getdate

		start = add_days(getdate(), -13)
		before = drive.admin_summary(start)
		import hashlib
		import uuid

		drive.create_folder(self.user, drive.root_of(self.user).name, "Not a file")
		sha = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
		_, done = self.finish(self.ticket(sha=sha, content_type="text/plain")["upload_id"], sha=sha)
		root = drive.root_of(self.user).name
		drive.attach(
			self.user,
			self.user,
			root,
			None,
			"notes.txt",
			frappe.get_doc("Cloudy Object Ref", done["ref_id"]),
			"rename",
		)
		after = drive.admin_summary(start)
		self.assertEqual((after["total"] - before["total"], after["week"] - before["week"]), (1, 1))

	def test_activity_lists_what_happened_and_hides_sharing_from_viewers(self):
		from cloudy_core import audit
		from cloudy_core.tests.utils import make_user

		root = drive.root_of(self.user).name
		box = drive.create_folder(self.user, root, "Box")
		item = drive.create_folder(self.user, root, "Plans")
		drive.update(self.user, item.name, None, box.name, None)
		viewer = make_user("viewer")
		drive.share(self.user, item.name, viewer, "viewer")
		audit.flush()

		mine = [a["type"] for a in drive.activity(drive.require(item.name, self.user))]
		self.assertEqual(sorted(mine), ["created", "item_moved", "shared"])
		theirs = [a["type"] for a in drive.activity(drive.require(item.name, viewer))]
		self.assertEqual(sorted(theirs), ["created", "item_moved"])  # who it is shared with stays private


class TestDrivePermanentDeletion(TestDriveJobs):
	"""D-150: Drive's trash keeps and counts files; deleting forever (or the trash's expiry) frees the
	account's storage at once and hands the bytes to the collector without grace or quarantine."""

	def file(self, size=1000, title="a.bin"):
		import hashlib
		import uuid

		sha = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
		up = self.ticket(sha=sha, size=size)
		intent, done = self.finish(up["upload_id"], size=size, sha=sha)
		root = drive.root_of(self.user).name
		ref = frappe.get_doc("Cloudy Object Ref", done["ref_id"])
		node = drive.attach(self.user, self.user, root, None, title, ref, "rename")
		frappe.db.commit()
		return node, intent["blob_id"]

	def test_trash_counts_restores_and_deletes_forever(self):
		node, blob = self.file(size=2000)
		_, kept = self.file(size=500, title="b.bin")
		drive.trash(self.user, node)
		frappe.db.commit()
		u = engine.usage(self.user)
		self.assertEqual(
			(u["used_bytes"], u["by_app"]["drive"], u["by_app"]["trash"]["drive"]), (2500, 2500, 2000)
		)
		drive.restore(self.user, node)
		frappe.db.commit()
		self.assertEqual(engine.usage(self.user)["by_app"]["trash"]["drive"], 0)
		drive.trash(self.user, node)
		drive.delete_forever(self.user, node)
		frappe.db.commit()
		u = engine.usage(self.user)
		self.assertEqual((u["used_bytes"], u["by_app"]["trash"]["drive"]), (500, 0))
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "releasing")
		self.assertEqual(frappe.db.get_value("Cloudy Blob", kept, "state"), "committed")
		with self.assertRaises(Exception):  # a second request finds nothing to delete
			drive.delete_forever(self.user, node)
		frappe.db.rollback()
		self.assertEqual(engine.usage(self.user)["used_bytes"], 500)

	def test_expired_trash_is_released_without_another_delay(self):
		from frappe.utils import add_to_date, now_datetime

		node, blob = self.file(size=700)
		drive.trash(self.user, node)
		frappe.db.set_value("Drive Node", node, "trashed_at", add_to_date(now_datetime(), days=-31))
		frappe.db.commit()
		drive.purge_expired_trash()
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "releasing")
		self.assertEqual(engine.usage(self.user)["used_bytes"], 0)

	def test_a_file_also_in_lens_keeps_its_bytes(self):
		node, blob = self.file(size=900)
		ref = frappe.db.get_value("Drive Version", {"node": node}, "ref")
		engine.copy_ref(self.user, ref, "lens")
		drive.trash(self.user, node)
		drive.delete_forever(self.user, node)
		frappe.db.commit()
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "committed")
		self.assertEqual(engine.usage(self.user)["used_bytes"], 900)
