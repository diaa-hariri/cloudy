import frappe
from cloudy_core.apps import when_enabled


def after_migrate():
	# Names are unique per folder among items not in the trash (live_key is null in the trash).
	frappe.db.add_unique("Drive Node", ["parent_node", "live_key"], constraint_name="drive_node_live_name")
	frappe.db.add_index("Drive Change", ["space_user", "name"], index_name="drive_change_space_seq")
	# One My Drive root per account (D-176); postponed while duplicates exist (roots.repair).
	from cloudy_drive import roots, scannames

	scannames.ensure_tables()
	if not roots.ensure_index():
		frappe.log_error(
			title="Drive: duplicate My Drive roots",
			message="Run cloudy_drive.roots.repair() (plan) and, once reviewed, repair(apply=True).",
		)


@when_enabled("drive")
def daily():
	from cloudy_drive import api, drive

	drive.purge_expired_trash()
	api.purge_journal()
	from cloudy_drive import scannames

	scannames.cleanup()
