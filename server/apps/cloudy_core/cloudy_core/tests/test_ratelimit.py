import frappe
from frappe.tests import IntegrationTestCase

from cloudy_core import ratelimit


class TestRateLimit(IntegrationTestCase):
	def setUp(self):
		ratelimit.reset_all()

	def test_fixed_window(self):
		for expected in (1, 2, 3):
			self.assertEqual(ratelimit.hit("test", "Key", 3, 60), expected)
		with self.assertRaises(ratelimit.RateLimited) as ctx:
			ratelimit.hit("test", "key", 3, 60)  # case-insensitive identifier
		self.assertTrue(1 <= ctx.exception.retry_after <= 60)
		self.assertEqual(ratelimit.count("test", "KEY")[0], 4)
		ratelimit.reset("test", "key")
		self.assertEqual(ratelimit.count("test", "key"), (0, 0))

	def test_identifiers_are_hashed(self):
		ratelimit.hit("test", "person@example.com", 5, 60)
		keys = [k.decode() for k in frappe.cache.scan_iter(match=frappe.cache.make_key("cloudy:rl:*"))]
		self.assertTrue(keys)
		self.assertFalse(any("person@example.com" in k for k in keys))

	def test_missing_identifier_is_not_counted(self):
		self.assertEqual(ratelimit.hit("test", None, 1, 60), 0)
