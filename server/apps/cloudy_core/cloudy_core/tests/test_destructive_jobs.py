"""Destructive background jobs keep what they must keep (incident of 2026-12-07, D-109).

Three layers:
1. Static guard: Frappe's get_all/get_list compile `<`/`<=` to IFNULL(field, '0001-01-01') < value, so an
   empty date matches. Every such filter in the Cloudy apps must also require the field to be set.
2. Per job: rows whose date is empty survive (account purge, GC claim and purge, missing-object scrub,
   upload expiry).
3. Bystander: every scheduled job of every Cloudy app runs; a healthy account loses nothing. Lens and
   Drive check their own data the same way (cloudy_lens/tests/test_lens_jobs.py,
   cloudy_drive/tests/test_drive_jobs.py).
"""

from __future__ import annotations

import ast
import hashlib
import pathlib
import uuid

import frappe
from frappe.utils import add_to_date, now_datetime

from cloudy_core import account_deletion, notifications
from cloudy_core.storage import engine
from cloudy_core.tests import test_storage
from cloudy_core.tests.utils import make_user, purge_test_app_data, run_scheduled_jobs

APPS = ("cloudy_core", "cloudy_lens", "cloudy_drive")
# get_all-style calls whose dict/list filters go through Frappe's db_query (IFNULL on comparisons).
QUERY_CALLS = {"get_all", "get_list", "get_value", "get_values", "count", "exists"}
LESS = ("<", "<=")
# Fields Frappe always fills on insert: an empty value is impossible.
ALWAYS_SET = {"name", "creation", "modified"}


def _filters(call: ast.Call):
	for kw in call.keywords:
		if kw.arg == "filters":
			return kw.value
	return call.args[1] if len(call.args) >= 2 else None


def _cond(node) -> tuple | None:
	if isinstance(node, ast.List | ast.Tuple) and len(node.elts) >= 3:
		field, op = node.elts[0], node.elts[1]
		if isinstance(field, ast.Constant) and isinstance(op, ast.Constant):
			value = node.elts[2].value if isinstance(node.elts[2], ast.Constant) else None
			return field.value, op.value, value
	return None


def _less_pair(node) -> bool:
	return (
		isinstance(node, ast.List | ast.Tuple)
		and bool(node.elts)
		and isinstance(node.elts[0], ast.Constant)
		and node.elts[0].value in LESS
	)


def unsafe_filters(source: str) -> list[tuple[int, str]]:
	"""(line, field) of every `<`/`<=` filter that would match an empty value."""
	tree = ast.parse(source)
	found = []
	# frappe.db.delete builds its query without IFNULL (checked below): its dict filters are safe.
	deletes = set()
	for node in ast.walk(tree):
		if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "delete":
			deletes.update(id(a) for a in [*node.args, *(k.value for k in node.keywords)])
	for node in ast.walk(tree):
		# Any dict with a `<` condition can become filters, even when built before the call.
		if isinstance(node, ast.Dict) and id(node) not in deletes:
			for key, value in zip(node.keys, node.values, strict=False):
				if isinstance(key, ast.Constant) and _less_pair(value) and key.value not in ALWAYS_SET:
					found.append((node.lineno, key.value))
		if isinstance(node, ast.Call):
			name = getattr(node.func, "attr", getattr(node.func, "id", ""))
			flt = _filters(node) if name in QUERY_CALLS else None
			if isinstance(flt, ast.List | ast.Tuple):
				conds = [c for c in map(_cond, flt.elts) if c]
				is_set = {f for f, op, v in conds if op == "is" and v == "set"}
				for f, op, _ in conds:
					if op in LESS and f not in is_set and f not in ALWAYS_SET:
						found.append((node.lineno, f))
		# filters["field"] = ["<", value], built up before the call.
		if isinstance(node, ast.Assign) and _less_pair(node.value):
			for target in node.targets:
				if isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant):
					if target.slice.value not in ALWAYS_SET:
						found.append((node.lineno, target.slice.value))
	return sorted(found)


class TestNoNullMatchingFilters(test_storage.StorageCase):
	def test_guard_detects_the_incident_pattern(self):
		bad = 'frappe.get_all("Cloudy Account", filters={"deletion_due_at": ["<=", now]}, pluck="user")'
		self.assertEqual(unsafe_filters(bad), [(1, "deletion_due_at")])
		bad_list = 'frappe.get_all("X", filters=[["state", "=", "a"], ["at", "<", now]])'
		self.assertEqual(unsafe_filters(bad_list), [(1, "at")])
		prebuilt = 'filters = {"status": "pending", "expires_at": ["<=", now]}'
		self.assertEqual(unsafe_filters(prebuilt), [(1, "expires_at")])
		good = 'frappe.get_all("X", filters=[["at", "is", "set"], ["at", "<", now]])'
		self.assertEqual(unsafe_filters(good), [])
		deleted = 'frappe.db.delete("Cloudy Token", {"expires_at": ["<", cutoff]})'
		self.assertEqual(unsafe_filters(deleted), [])

	def test_no_cloudy_query_matches_empty_dates(self):
		problems = []
		for app in APPS:
			for path in pathlib.Path(frappe.get_app_path(app)).rglob("*.py"):
				if "tests" in path.parts or "patches" in path.parts:
					continue
				for line, field in unsafe_filters(path.read_text(encoding="utf-8")):
					problems.append(f"{path.name}:{line} {field}")
		self.assertEqual(problems, [], "add [field, 'is', 'set'] next to these comparisons (D-109)")

	def test_db_delete_compiles_comparisons_without_ifnull(self):
		# Core's retention jobs rely on this (frappe.db.delete with dict filters).
		sql = frappe.qb.get_query(
			"Cloudy Token", filters={"expires_at": ["<", now_datetime()]}, delete=True
		).get_sql()
		self.assertNotIn("IFNULL", sql.upper())


class TestJobsKeepRowsWithoutDates(test_storage.StorageCase):
	def committed(self, app="drive", content_type=None):
		sha = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
		up = self.ticket(sha=sha, app=app, content_type=content_type)
		intent, done = self.finish(up["upload_id"], sha=sha)
		return intent["blob_id"], done["ref_id"]

	def tearDown(self):
		purge_test_app_data()
		super().tearDown()

	def test_gc_never_claims_or_purges_blobs_without_dates(self):
		blob, ref = self.committed()
		engine.delete_ref(self.user, ref)
		frappe.db.set_value("Cloudy Blob", blob, "gc_marked_at", None)
		self.assertNotIn(blob, [c["blob_id"] for c in engine.gc_claim(50)["quarantine"]])
		frappe.db.set_value("Cloudy Blob", blob, {"state": "quarantined", "quarantined_at": None})
		self.assertNotIn(blob, [c["blob_id"] for c in engine.gc_claim(50)["purge"]])

	def test_scrub_never_marks_blobs_without_commit_date_missing(self):
		blob, _ = self.committed()
		frappe.db.set_value("Cloudy Blob", blob, "committed_at", None)
		engine.reconcile_objects([], add_to_date(now_datetime(), seconds=5))
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "committed")

	def test_upload_expiry_keeps_sessions_without_dates(self):
		up = self.ticket(sha=hashlib.sha256(b"keep").hexdigest())
		frappe.db.set_value("Cloudy Upload Session", up["upload_id"], "ticket_expires_at", None)
		engine.expire_uploads()
		self.assertEqual(frappe.db.get_value("Cloudy Upload Session", up["upload_id"], "state"), "ticketed")


class TestScheduledJobsSpareHealthyAccounts(test_storage.StorageCase):
	"""Runs every scheduled job of the Cloudy apps against healthy accounts (Core's records)."""

	def tearDown(self):
		purge_test_app_data()
		super().tearDown()

	def test_every_scheduled_job_spares_a_healthy_account(self):
		sha = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
		up = self.ticket(sha=sha)
		intent, done = self.finish(up["upload_id"], sha=sha)
		blob = intent["blob_id"]
		note = notifications.notify(self.user, "security.password.changed")
		admin = make_user("keeper-admin", admin=True)
		frappe.db.commit()

		jobs = run_scheduled_jobs()

		self.assertIn("cloudy_core.account_deletion.purge_due", jobs)
		for user in (self.user, admin):
			self.assertTrue(frappe.db.get_value("User", user, "enabled"), user)
			self.assertTrue(frappe.db.exists("Cloudy Account", {"user": user}), user)
			self.assertIsNone(account_deletion.status(user))
		self.assertTrue(frappe.db.exists("Cloudy Object Ref", done["ref_id"]))
		self.assertEqual(frappe.db.get_value("Cloudy Blob", blob, "state"), "committed")
		self.assertTrue(note)
		self.assertTrue(frappe.db.exists("Cloudy Notification", note))
