"""Retry the items that failed for reasons now fixed (2026-12-17): OCR on transient read errors of the USB disk
(workers now retry those), and duplicate detection killed by the short queue's time limit. Only items marked
failed are touched; finished analysis is kept."""

import frappe


def execute():
	from cloudy_lens import dupes, ocr

	retried = ocr.retry_failed()
	owners = frappe.db.sql_list("select distinct owner_user from `tabLens Asset` where dup_state = 'failed'")
	frappe.db.sql("update `tabLens Asset` set dup_state = 'pending' where dup_state = 'failed'")
	frappe.db.commit()
	for owner in owners:
		dupes.schedule(owner, detect=True)
	print(f"retried: ocr {retried}, duplicates {len(owners)} libraries")
