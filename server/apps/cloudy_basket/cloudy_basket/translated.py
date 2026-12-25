"""What Core may translate in Basket (D-216): the names of lists, and the names and notes of items."""

from __future__ import annotations

import frappe
from cloudy_core import collab
from cloudy_core.translation import Source

from cloudy_basket import basket

_LISTS = f"""(select id from `{basket.LISTS}` where deleted = 0 and owner_user in %(users)s
	union select item from `{collab.SHARE}` where app = '{basket.APP}' and user in %(users)s)"""


def _renumber(list_id: str, item: str | None = None) -> None:
	"""Only the change numbers move: nobody edited the list."""
	rows = frappe.db.sql(
		f"select * from `{basket.LISTS}` where id = %s and deleted = 0 for update", list_id, as_dict=True
	)
	if not rows:
		return
	seq = collab.next_seq(basket.APP)
	frappe.db.sql(f"update `{basket.LISTS}` set seq = %s where id = %s", (seq, list_id))
	if item:
		frappe.db.sql(f"update `{basket.ITEMS}` set seq = %s where id = %s and deleted = 0", (seq, item))
	basket._announce(rows[0], seq)


def _item(item: str) -> None:
	for list_id in frappe.db.sql(f"select list from `{basket.ITEMS}` where id = %s", item, pluck=True):
		_renumber(list_id, item)


SOURCES = (
	Source(
		"basket",
		"list",
		basket.LISTS,
		{"name": "name"},
		f"s.id in {_LISTS}",
		_renumber,
		lambda item, user, need: basket.access(item, user, need),
		hints={"name": "shopping list name"},
	),
	Source(
		"basket",
		"item",
		basket.ITEMS,
		{"name": "name", "note": "note"},
		f"s.list in {_LISTS}",
		_item,
		lambda item, user, need: basket._item(item, user, need, for_update=False),
		writer="coalesce(s.updated_by, s.added_by)",
		hints={"name": "shopping item", "note": "shopping note"},
	),
)
