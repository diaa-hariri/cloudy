import datetime as dt
import uuid

import frappe
from cloudy_core import apps
from cloudy_core.collab import utcnow
from cloudy_core.identity import accounts
from cloudy_core.tests.utils import call, cleanup, make_user, purge_test_app_data
from frappe.tests import IntegrationTestCase

from cloudy_basket import basket


def uid() -> str:
	return str(uuid.uuid4())


def account_id(user: str) -> str:
	return accounts.get_account(user).name


class TestBasket(IntegrationTestCase):
	def setUp(self):
		self.was_on = apps.enabled("basket")
		apps.set_enabled("Administrator", "basket", True)
		self.owner = make_user("bowner", apps=("basket",))
		self.editor = make_user("beditor", apps=("basket",))
		self.viewer = make_user("bviewer", apps=("basket",))
		self.outsider = make_user("bout", apps=("lens",))
		frappe.db.commit()

	def tearDown(self):
		frappe.db.rollback()
		apps.set_enabled("Administrator", "basket", self.was_on)
		purge_test_app_data()
		cleanup()

	def new_list(self, name="Weekly"):
		status, body = call("POST", "basket/lists", {"id": uid(), "name": name}, as_user=self.owner)
		self.assertEqual(status, 201, body)
		return body

	def add(self, list_id, names, user=None, **extra):
		items = [{"id": uid(), "name": n} for n in names]
		return call(
			"POST", f"basket/lists/{list_id}/items", {"items": items, **extra}, as_user=user or self.owner
		)

	def test_off_by_default_and_role_needed(self):
		apps.set_enabled("Administrator", "basket", False)
		frappe.db.commit()
		status, body = call("GET", "basket/lists", as_user=self.owner)
		self.assertEqual((status, body["code"]), (403, "app_disabled"))
		apps.set_enabled("Administrator", "basket", True)
		frappe.db.commit()
		status, body = call("GET", "basket/lists", as_user=self.outsider)
		self.assertEqual(status, 403)
		self.assertNotEqual(body["code"], "app_disabled")
		self.assertFalse(accounts.access(make_user("plain"))["apps"]["basket"], "no automatic grant")

	def test_items_retries_duplicates_undo_and_sync(self):
		lst = self.new_list()
		# The same creation twice (a retry) makes one list.
		status, again = call("POST", "basket/lists", {"id": lst["id"], "name": "Weekly"}, as_user=self.owner)
		self.assertEqual((status, again["id"]), (201, lst["id"]))
		items = [
			{"id": uid(), "name": "Café"},
			{"id": uid(), "name": "Yaourts", "quantity": 6},
			{"id": uid(), "name": "Lait d'avoine", "quantity": 2, "unit": "l"},
		]
		status, body = call("POST", f"basket/lists/{lst['id']}/items", {"items": items}, as_user=self.owner)
		self.assertEqual(status, 200, body)
		self.assertEqual([i["name"] for i in body["items"]], ["Café", "Yaourts", "Lait d'avoine"])
		self.assertEqual(body["items"][1]["quantity"], 6)
		self.assertEqual(body["items"][2]["unit"], "l")
		cursor = body["seq"]
		# Retried batch: nothing new.
		status, body = call("POST", f"basket/lists/{lst['id']}/items", {"items": items}, as_user=self.owner)
		self.assertEqual(body["list"]["remaining"], 3)
		# Same name, other id: reported, not added.
		status, body = self.add(lst["id"], ["  cafe "])
		self.assertEqual(len(body["duplicates"]), 1)
		self.assertEqual(body["list"]["remaining"], 3)
		# Purchased is a value: twice is the same.
		for _ in range(2):
			status, item = call(
				"PATCH", f"basket/items/{items[0]['id']}", {"purchased": True}, as_user=self.owner
			)
			self.assertTrue(item["purchased"])
		# Delete, then Undo by adding the same id again.
		self.assertEqual(call("DELETE", f"basket/items/{items[1]['id']}", as_user=self.owner)[0], 204)
		self.assertEqual(call("DELETE", f"basket/items/{items[1]['id']}", as_user=self.owner)[0], 204)
		status, changes = call(
			"GET", f"basket/lists/{lst['id']}", query={"since": str(cursor)}, as_user=self.owner
		)
		self.assertFalse(changes["full"])
		by_id = {i["id"]: i for i in changes["items"]}
		self.assertTrue(by_id[items[1]["id"]]["deleted"], "tombstone for the deleted item")
		self.assertTrue(by_id[items[0]["id"]]["purchased"])
		self.assertNotIn(items[2]["id"], by_id, "unchanged items are not sent again")
		status, body = call(
			"POST", f"basket/lists/{lst['id']}/items", {"items": [items[1]]}, as_user=self.owner
		)
		self.assertEqual(body["items"][0]["name"], "Yaourts")
		self.assertEqual(body["list"]["remaining"], 2)
		self.assertEqual(
			call("POST", f"basket/lists/{lst['id']}/clear-purchased", {}, as_user=self.owner)[1],
			{"removed": 1},
		)

	def test_sharing_roles_and_revocation(self):
		lst = self.new_list()
		status, body = call(
			"PUT",
			f"basket/lists/{lst['id']}/members/{account_id(self.outsider)}",
			{"role": "editor"},
			as_user=self.owner,
		)
		self.assertEqual((status, body["code"]), (409, "not_eligible"))
		for user, role in ((self.editor, "editor"), (self.viewer, "viewer")):
			status, body = call(
				"PUT",
				f"basket/lists/{lst['id']}/members/{account_id(user)}",
				{"role": role},
				as_user=self.owner,
			)
			self.assertEqual(status, 200, body)
		self.assertEqual(len(body["members"]), 2)
		self.assertTrue(
			frappe.db.exists("Cloudy Notification", {"user": self.viewer, "kind": "basket.list.shared"})
		)
		# Only the owner shares.
		status, body = call(
			"PUT",
			f"basket/lists/{lst['id']}/members/{account_id(self.viewer)}",
			{"role": "editor"},
			as_user=self.editor,
		)
		self.assertEqual((status, body["code"]), (403, "owner_only"))
		self.assertEqual(self.add(lst["id"], ["Pain"], user=self.editor)[0], 200)
		status, body = self.add(lst["id"], ["Beurre"], user=self.viewer)
		self.assertEqual((status, body["code"]), (403, "read_only"))
		status, seen = call("GET", "basket/lists", as_user=self.viewer)
		self.assertEqual([(x["id"], x["role"]) for x in seen["lists"]], [(lst["id"], "viewer")])
		# Revoked: the list is gone for them at once; a member can also leave.
		self.assertEqual(
			call("DELETE", f"basket/lists/{lst['id']}/members/{account_id(self.viewer)}", as_user=self.owner)[
				0
			],
			204,
		)
		self.assertEqual(call("GET", f"basket/lists/{lst['id']}", as_user=self.viewer)[0], 404)
		self.assertEqual(
			call(
				"DELETE", f"basket/lists/{lst['id']}/members/{account_id(self.editor)}", as_user=self.editor
			)[0],
			204,
		)
		self.assertEqual(call("GET", "basket/lists", as_user=self.editor)[1]["lists"], [])

	def test_concurrent_edits_keep_both_fields(self):
		lst = self.new_list()
		item_id = self.add(lst["id"], ["Pommes"])[1]["items"][0]["id"]
		call(
			"PUT",
			f"basket/lists/{lst['id']}/members/{account_id(self.editor)}",
			{"role": "editor"},
			as_user=self.owner,
		)
		call("PATCH", f"basket/items/{item_id}", {"quantity": 3, "unit": "kg"}, as_user=self.owner)
		_status, item = call("PATCH", f"basket/items/{item_id}", {"note": "bio"}, as_user=self.editor)
		self.assertEqual((item["quantity"], item["unit"], item["note"]), (3, "kg", "bio"))

	def test_one_notification_per_burst_and_shopping(self):
		lst = self.new_list("Market")
		call(
			"PUT",
			f"basket/lists/{lst['id']}/members/{account_id(self.editor)}",
			{"role": "editor"},
			as_user=self.owner,
		)
		for name in ("Pain", "Œufs", "Tomates"):
			self.add(lst["id"], [name], user=self.editor)
		self.assertEqual(basket.flush_notices(utcnow()), 0, "still adding: nothing yet")
		basket.flush_notices(utcnow() + dt.timedelta(minutes=2))
		frappe.db.commit()
		rows = frappe.get_all(
			"Cloudy Notification", {"user": self.owner, "kind": "basket.items.added"}, ["count"]
		)
		self.assertEqual([r.count for r in rows], [3])
		self.assertFalse(
			frappe.db.exists("Cloudy Notification", {"user": self.editor, "kind": "basket.items.added"})
		)
		_status, body = call(
			"PUT", f"basket/lists/{lst['id']}/shopping", {"active": True}, as_user=self.editor
		)
		self.assertEqual(body["shopping"]["person"]["id"], account_id(self.editor))
		call("PUT", f"basket/lists/{lst['id']}/shopping", {"active": True}, as_user=self.editor)
		self.assertEqual(
			frappe.db.count("Cloudy Notification", {"user": self.owner, "kind": "basket.shopping.started"}), 1
		)

	def test_account_deletion_and_footprint(self):
		lst = self.new_list()
		call(
			"PUT",
			f"basket/lists/{lst['id']}/members/{account_id(self.editor)}",
			{"role": "editor"},
			as_user=self.owner,
		)
		other = call("POST", "basket/lists", {"id": uid(), "name": "Editor's"}, as_user=self.editor)[1]
		call(
			"PUT",
			f"basket/lists/{other['id']}/members/{account_id(self.owner)}",
			{"role": "editor"},
			as_user=self.editor,
		)
		self.add(lst["id"], ["Sel"])
		self.add(other["id"], ["Poivre"], user=self.owner)
		self.assertGreaterEqual(basket.footprint()["basket"], 2)
		basket.purge_account(self.owner)
		frappe.db.commit()
		self.assertFalse(frappe.db.sql("select 1 from basket_list where owner_user = %s", self.owner))
		self.assertFalse(frappe.db.sql("select 1 from basket_item where list = %s", lst["id"]))
		row = frappe.db.sql("select added_by from basket_item where list = %s", other["id"], as_dict=True)
		self.assertEqual(row[0]["added_by"], None, "their name leaves other people's lists")


class TestBasketQueuedReplay(TestBasket):
	"""Changes a client queued offline are sent later, possibly again (retries): once the app is off, the share
	revoked or the account no longer allowed, each is refused and changes nothing, including a replay of a
	request the server already applied."""

	def queue(self, lst, item_id):
		return [
			("POST", f"basket/lists/{lst}/items", {"items": [{"id": uid(), "name": "Sel"}]}),
			(
				"POST",
				f"basket/lists/{lst}/items",
				{"items": [{"id": item_id, "name": "Pain"}]},
			),  # applied before
			("PATCH", f"basket/items/{item_id}", {"purchased": True}),
			("PATCH", f"basket/items/{item_id}", {"name": "Brioche"}),
			("DELETE", f"basket/items/{item_id}", None),
			("PATCH", f"basket/lists/{lst}", {"name": "Renamed"}),
			("PUT", f"basket/lists/{lst}/shopping", {"active": True}),
			("POST", f"basket/lists/{lst}/clear-purchased", None),
		]

	def state(self, lst):
		items = frappe.db.sql(
			f"select id, name, purchased, deleted from `{basket.ITEMS}` where list = %s order by id", lst
		)
		return items, frappe.db.sql(f"select name, shopping_user from `{basket.LISTS}` where id = %s", lst)

	def shared_list_with_item(self):
		lst = self.new_list()["id"]
		call(
			"PUT",
			f"basket/lists/{lst}/members/{account_id(self.editor)}",
			{"role": "editor"},
			as_user=self.owner,
		)
		item_id = uid()
		status, body = call(
			"POST",
			f"basket/lists/{lst}/items",
			{"items": [{"id": item_id, "name": "Pain"}]},
			as_user=self.editor,
		)
		self.assertEqual(status, 200, body)
		frappe.db.commit()
		return lst, item_id

	def replay_refused(self, lst, item_id, codes, presence=False):
		before = self.state(lst)
		for method, path, body in self.queue(lst, item_id):
			if presence and path.endswith("/shopping"):
				continue  # "doing the shopping" is presence, allowed to viewers (set_shopping)
			status, answer = call(method, path, body, as_user=self.editor)
			self.assertIn(status, (403, 404), f"{method} {path} accepted: {answer}")
			if codes:
				self.assertIn(answer.get("code"), codes, f"{method} {path}")
		self.assertEqual(self.state(lst), before, "a refused replay changed data")

	def test_replay_after_the_app_is_turned_off(self):
		lst, item_id = self.shared_list_with_item()
		apps.set_enabled("Administrator", "basket", False)
		frappe.db.commit()
		self.replay_refused(lst, item_id, {"app_disabled"})

	def test_replay_after_the_share_is_revoked(self):
		lst, item_id = self.shared_list_with_item()
		self.assertEqual(
			call("DELETE", f"basket/lists/{lst}/members/{account_id(self.editor)}", as_user=self.owner)[0],
			204,
		)
		frappe.db.commit()
		self.replay_refused(lst, item_id, None)

	def test_replay_after_the_account_loses_the_app(self):
		lst, item_id = self.shared_list_with_item()
		accounts.set_access(self.editor, apps={"basket": False})
		frappe.db.commit()
		self.replay_refused(lst, item_id, None)

	def test_replay_after_being_lowered_to_viewer(self):
		lst, item_id = self.shared_list_with_item()
		call(
			"PUT",
			f"basket/lists/{lst}/members/{account_id(self.editor)}",
			{"role": "viewer"},
			as_user=self.owner,
		)
		frappe.db.commit()
		self.replay_refused(lst, item_id, {"read_only", "owner_only"}, presence=True)
