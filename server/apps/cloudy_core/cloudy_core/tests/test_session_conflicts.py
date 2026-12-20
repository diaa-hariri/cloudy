"""Sign-in when another request of the same account changed the user row first (MariaDB snapshot isolation)."""

from unittest import TestCase
from unittest.mock import patch

import frappe
import MySQLdb

from cloudy_core.identity import sessions


def _savepoint_failure() -> Exception:
	"""The chain Frappe raises: error 1020 wrapped as QueryDeadlockError, then its savepoint rollback fails."""
	driver = MySQLdb.OperationalError(1020, "Record has changed since last read in table 'tabUser'")
	try:
		try:
			raise frappe.QueryDeadlockError(driver) from driver
		except frappe.QueryDeadlockError:
			raise MySQLdb.OperationalError(1305, "SAVEPOINT abc does not exist")  # noqa: B904 (as Frappe does)
	except MySQLdb.OperationalError as e:
		return e


class TestSessionStartConflicts(TestCase):
	def test_conflicts_are_recognised_through_the_chain(self):
		self.assertTrue(sessions.is_conflict(_savepoint_failure()))
		self.assertTrue(sessions.is_conflict(MySQLdb.OperationalError(1213, "Deadlock found")))
		self.assertFalse(sessions.is_conflict(MySQLdb.OperationalError(1305, "SAVEPOINT abc does not exist")))
		self.assertFalse(sessions.is_conflict(ValueError("not a database error")))

	def test_a_conflict_is_retried_in_a_fresh_transaction(self):
		calls = []

		def start(user, device_info):
			calls.append(user)
			if len(calls) == 1:
				raise _savepoint_failure()
			return "device"

		with (
			patch.object(sessions, "start", side_effect=start),
			patch.object(frappe.db, "rollback") as rollback,
			patch("time.sleep"),
		):
			self.assertEqual(sessions.start_retrying("someone@cloudy-test.example", None), "device")
		self.assertEqual(len(calls), 2)
		rollback.assert_called_once()

	def test_other_errors_and_repeated_conflicts_are_raised(self):
		with (
			patch.object(sessions, "start", side_effect=ValueError("boom")),
			patch.object(frappe.db, "rollback") as rollback,
		):
			with self.assertRaises(ValueError):
				sessions.start_retrying("someone@cloudy-test.example", None)
		rollback.assert_not_called()
		with (
			patch.object(
				sessions, "start", side_effect=lambda *a: (_ for _ in ()).throw(_savepoint_failure())
			),
			patch.object(frappe.db, "rollback"),
			patch("time.sleep"),
		):
			with self.assertRaises(MySQLdb.OperationalError):
				sessions.start_retrying("someone@cloudy-test.example", None)
