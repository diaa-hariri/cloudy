from frappe.tests import IntegrationTestCase

from cloudy_core.api.schema import EMAIL_FIELD, TOKEN_FIELD, SchemaError, coerce_query, obj, string, validate


class TestSchema(IntegrationTestCase):
	SCHEMA = obj(
		{
			"email": EMAIL_FIELD,
			"name": string(1, 5),
			"kind": {"type": "string", "enum": ["a", "b"]},
			"count": {"type": "integer", "minimum": 1, "maximum": 3},
			"flag": {"type": "boolean"},
			"nested": obj({"x": {"type": "boolean"}}, ("x",)),
			"token": TOKEN_FIELD,
		},
		("email",),
	)

	def errors(self, value):
		with self.assertRaises(SchemaError) as ctx:
			validate(self.SCHEMA, value)
		return {e["field"]: e["message"] for e in ctx.exception.errors}

	def test_valid_document(self):
		validate(
			self.SCHEMA,
			{
				"email": "a@b.example",
				"name": "x",
				"kind": "a",
				"count": 2,
				"flag": True,
				"nested": {"x": False},
				"token": "A" * 43,
			},
		)

	def test_each_rule(self):
		self.assertIn("email", self.errors({}))
		self.assertIn("email", self.errors({"email": "not-an-address"}))
		self.assertIn("name", self.errors({"email": "a@b.example", "name": "toolong"}))
		self.assertIn("kind", self.errors({"email": "a@b.example", "kind": "c"}))
		self.assertIn("count", self.errors({"email": "a@b.example", "count": 4}))
		self.assertIn("count", self.errors({"email": "a@b.example", "count": True}))
		self.assertIn("flag", self.errors({"email": "a@b.example", "flag": "yes"}))
		self.assertIn("nested.x", self.errors({"email": "a@b.example", "nested": {}}))
		self.assertIn("token", self.errors({"email": "a@b.example", "token": "../../x"}))
		self.assertIn("unexpected", self.errors({"email": "a@b.example", "unexpected": 1}))
		self.assertIn("(body)", self.errors(["not", "an", "object"]))

	def test_query_coercion(self):
		schema = obj(
			{"limit": {"type": "integer", "minimum": 1}, "on": {"type": "boolean"}, "q": string(1, 10)}
		)
		self.assertEqual(
			coerce_query(schema, {"limit": "5", "on": "true", "q": "x"}), {"limit": 5, "on": True, "q": "x"}
		)
		for bad in ({"limit": "x"}, {"on": "maybe"}, {"other": "1"}, {"limit": "0"}):
			with self.subTest(bad=bad), self.assertRaises(SchemaError):
				coerce_query(schema, bad)
