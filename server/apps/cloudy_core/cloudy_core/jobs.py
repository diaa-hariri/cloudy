"""Background jobs queued once per name (one run at a time picks up everything pending)."""

from __future__ import annotations

import frappe
from rq.exceptions import InvalidJobOperation, NoSuchJobError


def enqueue_once(method: str, job_id: str, **kwargs) -> None:
	"""`frappe.enqueue` with deduplication, tolerating its race: it reads the previous job of that name and
	deletes it when finished, and RQ raises when that job expires in between (seen as a 500 on a worker's
	report, D-170). The second call finds no previous job; any other failure is raised."""
	for attempt in (1, 2):
		try:
			frappe.enqueue(method, job_id=job_id, deduplicate=True, **kwargs)
			return
		except InvalidJobOperation, NoSuchJobError:
			if attempt == 2:
				raise
