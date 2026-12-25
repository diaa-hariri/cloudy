import frappe
from cloudy_core.apps import when_enabled


def after_migrate():
	# Device libraries and album synchronization (D-175).
	from cloudy_lens import devicesync, organize

	devicesync.ensure_tables()
	organize.ensure_tables()  # library organisation (D-175 part 4)
	from cloudy_lens import recheck, sources

	sources.ensure_tables()  # where videos come from (D-217); nothing already in a library is evaluated here
	recheck.ensure_tables()
	from cloudy_lens import pins

	pins.ensure_tables()  # pinned albums (D-196)
	# One asset per stored content in a library, and an asset at most once per album.
	# (`blob` is a reserved word, which frappe.db.add_unique does not quote.)
	if not frappe.db.sql("show index from `tabLens Asset` where Key_name = 'lens_asset_owner_blob'"):
		frappe.db.sql_ddl(
			"alter table `tabLens Asset` add unique index `lens_asset_owner_blob` (`owner_user`, `blob`)"
		)
	frappe.db.add_unique("Lens Album Item", ["album", "asset"], constraint_name="lens_album_item_unique")
	frappe.db.add_unique("Lens Album Share", ["album", "user"], constraint_name="lens_album_share_unique")
	frappe.db.add_index("Lens Album Share", ["user"], index_name="lens_album_share_user")
	# Partner sharing: one row per library and partner, found from either side.
	frappe.db.add_unique("Lens Partner", ["owner_user", "partner"], constraint_name="lens_partner_unique")
	frappe.db.add_index("Lens Partner", ["partner"], index_name="lens_partner_partner")
	# Imports are resumable: one asset or album per source item in a library.
	frappe.db.add_unique("Lens Asset", ["owner_user", "source"], constraint_name="lens_asset_source")
	frappe.db.add_unique("Lens Album", ["owner_user", "source"], constraint_name="lens_album_source")
	# Timeline months, the trash, and similar-photo windows (a date range per owner).
	# The timeline and archive leave out stacked items other than the cover: the flag is part of the index,
	# so months and their counts are read from the index alone. Locked-folder items are left out the same way.
	frappe.db.add_index(
		"Lens Asset",
		["owner_user", "hidden", "locked", "trashed", "archived", "stack_hidden", "taken_at"],
		index_name="lens_asset_timeline4",
	)
	for old in ("lens_asset_timeline", "lens_asset_timeline2", "lens_asset_timeline3"):  # superseded
		if frappe.db.sql(f"show index from `tabLens Asset` where Key_name = '{old}'"):
			frappe.db.sql_ddl(f"alter table `tabLens Asset` drop index `{old}`")
	frappe.db.add_index("Lens Asset", ["owner_user", "taken_at"], index_name="lens_asset_taken")
	# Duplicate review: copies found by their file name (a candidate only; dupes.name_candidates).
	frappe.db.add_index("Lens Asset", ["owner_user", "filename(64)"], index_name="lens_asset_filename")
	frappe.db.add_index("Lens Asset", ["owner_user", "trashed", "trashed_at"], index_name="lens_asset_trash")
	# Activity indicator: photos of a user still being prepared.
	frappe.db.add_index("Lens Asset", ["owner_user", "media_state"], index_name="lens_asset_media_state")
	# People: faces by library and person, by asset; the face worker's queue.
	frappe.db.add_index("Lens Face", ["owner_user", "person"], index_name="lens_face_owner_person")
	frappe.db.add_index("Lens Face", ["person"], index_name="lens_face_person")
	frappe.db.add_index("Lens Face", ["asset"], index_name="lens_face_asset")
	_index("Lens Face", ["owner_user", "person", "asset"], index_name="lens_face_counts")
	frappe.db.add_index("Lens Person", ["owner_user", "hidden"], index_name="lens_person_owner")
	frappe.db.add_index("Lens Asset", ["faces_state", "taken_at"], index_name="lens_asset_faces")
	# Smart search: the worker's queue, and the embeddings table with its vector index.
	frappe.db.add_index("Lens Asset", ["clip_state", "taken_at"], index_name="lens_asset_clip")
	# Duplicate review: groups per member, detection queue, stacks; groups by library and state.
	frappe.db.add_index("Lens Asset", ["dup_group"], index_name="lens_asset_dup_group")
	frappe.db.add_index("Lens Asset", ["owner_user", "dup_state"], index_name="lens_asset_dup_state")
	frappe.db.add_index("Lens Asset", ["stack"], index_name="lens_asset_stack")
	frappe.db.add_index(
		"Lens Duplicate Group",
		["owner_user", "level", "state", "taken_at"],
		index_name="lens_dup_group_owner",
	)
	frappe.db.add_index("Lens Stack", ["owner_user"], index_name="lens_stack_owner")
	frappe.db.add_index("Lens Asset", ["owner_user", "size"], index_name="lens_asset_size")
	# Explore: recently added (the date an item was added to Cloudy, not taken); the OCR worker's queue.
	frappe.db.add_index(
		"Lens Asset",
		["owner_user", "hidden", "locked", "trashed", "creation"],
		index_name="lens_asset_added2",
	)
	if frappe.db.sql("show index from `tabLens Asset` where Key_name = 'lens_asset_added'"):  # superseded
		frappe.db.sql_ddl("alter table `tabLens Asset` drop index `lens_asset_added`")
	frappe.db.add_index("Lens Asset", ["ocr_state", "creation"], index_name="lens_asset_ocr")
	# Effective place and camera (D-098): place counts, covers and the camera list are read from these
	# indexes alone; place and camera filters use them too.
	_index(
		"Lens Asset",
		["owner_user", "hidden", "trashed", "loc_known", "loc_country", "loc_region", "loc_name", "archived"],
		index_name="lens_asset_facts",
	)
	_index(
		"Lens Asset",
		["owner_user", "loc_name", "loc_country", "loc_region", "taken_at"],
		index_name="lens_asset_place",
	)
	_index(
		"Lens Asset",
		["owner_user", "hidden", "trashed", "cam_make", "cam_model", "cam_lens"],
		index_name="lens_asset_gear",
	)
	frappe.db.add_index("Lens Asset", ["owner_user", "cam_model"], index_name="lens_asset_camera")
	from cloudy_lens import clip, dupes, faces, ocr

	faces.ensure_rejections()
	faces.ensure_regroup()
	faces.ensure_reviews()
	faces.ensure_undos()
	clip.ensure_table()
	dupes.ensure_table()
	ocr.ensure_table()


@when_enabled("lens")
def daily():
	from cloudy_lens import dupes, faces, lens

	lens.purge_expired_trash()
	faces.expire_undos()
	# Safety net for duplicate detection runs that were lost (a restart while queued).
	for (user,) in frappe.db.sql(
		"select distinct owner_user from `tabLens Asset` where dup_state = 'pending'"
	):
		dupes.schedule(user, detect=True)


def _index(doctype: str, columns: list[str], index_name: str) -> None:
	"""Like frappe.db.add_index, but an index of that name with other columns is made again."""
	table = f"tab{doctype}"
	have = [r[4] for r in frappe.db.sql(f"show index from `{table}` where Key_name = %s", index_name)]
	if have == columns:
		return
	if have:
		frappe.db.sql_ddl(f"alter table `{table}` drop index `{index_name}`")
	frappe.db.add_index(doctype, columns, index_name=index_name)
