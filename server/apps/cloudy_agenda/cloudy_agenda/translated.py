"""What Core may translate in Agenda (D-216): the titles and notes of appointments. A place stays as written: it is an address."""

from __future__ import annotations

import frappe
from cloudy_core import collab
from cloudy_core.translation import Source

from cloudy_agenda import agenda


def _renumber(item: str) -> None:
	"""Only the change number moves: nobody edited the record."""
	rows = frappe.db.sql(
		f"select * from `{agenda.EVENTS}` where id = %s and deleted = 0 for update", item, as_dict=True
	)
	if rows:
		seq = collab.next_seq(agenda.APP)
		frappe.db.sql(f"update `{agenda.EVENTS}` set seq = %s where id = %s", (seq, item))
		agenda._announce({**rows[0], "seq": seq})


SOURCES = (
	Source(
		"agenda",
		"event",
		agenda.EVENTS,
		{"title": "title", "notes": "notes"},
		f"""s.owner_user in %(users)s or s.id in
			(select item from `{collab.SHARE}` where app = '{agenda.APP}' and user in %(users)s)""",
		_renumber,
		lambda item, user, need: agenda.access(item, user, need),
		writer="coalesce(s.updated_by, s.owner_user)",
		hints={"title": "appointment", "notes": "note"},
	),
)
