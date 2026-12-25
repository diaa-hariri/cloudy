"""What Core may translate in Tempo (D-216): the titles and notes of reminders."""

from __future__ import annotations

import frappe
from cloudy_core import collab
from cloudy_core.translation import Source

from cloudy_tempo import tempo


def _renumber(item: str) -> None:
	"""Only the change number moves: nobody edited the record."""
	rows = frappe.db.sql(
		f"select * from `{tempo.ITEMS}` where id = %s and deleted = 0 for update", item, as_dict=True
	)
	if rows:
		seq = collab.next_seq(tempo.APP)
		frappe.db.sql(f"update `{tempo.ITEMS}` set seq = %s where id = %s", (seq, item))
		tempo._announce({**rows[0], "seq": seq})


SOURCES = (
	Source(
		"tempo",
		"item",
		tempo.ITEMS,
		{"title": "title", "notes": "notes"},
		f"""s.owner_user in %(users)s or s.id in
			(select item from `{collab.SHARE}` where app = '{tempo.APP}' and user in %(users)s)""",
		_renumber,
		lambda item, user, need: tempo.access(item, user, need),
		writer="coalesce(s.updated_by, s.owner_user)",
		hints={"title": "payment or renewal reminder", "notes": "note"},
	),
)
