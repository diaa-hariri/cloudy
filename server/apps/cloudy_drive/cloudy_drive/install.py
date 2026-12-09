import frappe


def after_migrate():
	# Names are unique per folder among items not in the trash (live_key is null in the trash).
	frappe.db.add_unique("Drive Node", ["parent_node", "live_key"], constraint_name="drive_node_live_name")
	frappe.db.add_index("Drive Change", ["space_user", "name"], index_name="drive_change_space_seq")


def daily():
	from cloudy_drive import api, drive

	drive.purge_expired_trash()
	api.purge_journal()
