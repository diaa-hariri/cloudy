from unittest import mock

from frappe.tests import UnitTestCase
from rq.exceptions import InvalidJobOperation

from cloudy_core import jobs


class TestEnqueueOnce(UnitTestCase):
	def test_a_job_expiring_during_deduplication_is_queued_again(self):
		calls = []

		def enqueue(*args, **kwargs):
			calls.append(kwargs)
			if len(calls) == 1:
				raise InvalidJobOperation("Failed to retrieve status for job: cloudy-places")

		with mock.patch("frappe.enqueue", side_effect=enqueue):
			jobs.enqueue_once("cloudy_core.storage.places.assign_pending", "cloudy-places", queue="long")
		self.assertEqual(len(calls), 2)
		self.assertEqual(
			{(c["job_id"], c["deduplicate"], c["queue"]) for c in calls}, {("cloudy-places", True, "long")}
		)

	def test_a_lasting_failure_is_raised(self):
		with mock.patch("frappe.enqueue", side_effect=InvalidJobOperation("lasting")) as enqueue:
			with self.assertRaises(InvalidJobOperation):
				jobs.enqueue_once("m", "j")
		self.assertEqual(enqueue.call_count, 2)
