app_name = "cloudy_lens"
app_title = "Cloudy Lens"
app_publisher = "Cloudy"
app_description = "Lens: photo and video management for Cloudy."
app_email = "dev@cloudy.invalid"
app_license = "Proprietary"

# Shared platform services (identity, storage, API router) live in Core. Lens and Drive never
# depend on each other; cross-app actions go through Core's interop contracts.
required_apps = ["cloudy_core"]

# API routes of this app (see cloudy_core/hooks.py).
cloudy_api_routes = ["cloudy_lens.api.ROUTES"]

# Shell sync indicator: imports running and photos whose previews are being prepared.
cloudy_activity = ["cloudy_lens.activity.for_user"]
# Account deletion: everything Lens holds for the account.
cloudy_account_purge = ["cloudy_lens.lens.purge_account"]

# Administration home: what the app holds and how much was added recently.
cloudy_admin_summary = ["cloudy_lens.lens.admin_summary"]

# Launcher entry. The role grants access to Lens; Core creates it and manages who has it.
cloudy_apps = [
	{
		"id": "lens",
		"name": "Lens",
		"role": "Lens User",
		"path": "/lens",
		"order": 1,
		"default_enabled": True,  # on unless an administrator turns it off (D-189)
		# Clients check these before sending the matching fields (strict schemas, D-175).
		"features": [
			"origin_v1",
			"evidence_v1",
			"device_libraries_v1",
			"album_sync_v1",
			"smart_albums_v1",
			"album_pins_v1",
			"organize_v1",
			"video_sources_v1",
			"alternates_v1",
			"match_v1",
			"recipients_v1",
		],
	}
]

# Creates this app's access role as soon as the app is installed.
after_install = "cloudy_core.install.ensure_platform"
after_migrate = ["cloudy_lens.install.after_migrate"]

# Core storage events: finished uploads become assets; media processing results update them.
cloudy_upload_committed = ["cloudy_lens.lens.on_upload_committed"]
cloudy_ref_readable = ["cloudy_lens.lens.ref_readable"]
cloudy_trashed_refs = ["cloudy_lens.lens.trashed_refs"]
cloudy_logical_usage = ["cloudy_lens.lens.logical_usage"]
cloudy_blob_merged = ["cloudy_lens.lens.on_blob_merged"]
cloudy_media_ready = ["cloudy_lens.lens.on_media_ready"]
cloudy_storage_date = ["cloudy_lens.placement.storage_date"]
cloudy_blob_busy = ["cloudy_lens.placement.blob_busy"]
cloudy_media_places = ["cloudy_lens.lens.on_media_places"]

scheduler_events = {
	"daily": ["cloudy_lens.install.daily"],
	"cron": {
		"*/10 * * * *": [
			"cloudy_lens.dupes.resume",
			"cloudy_lens.lens.resume_purges",
			"cloudy_lens.faces.resume_regroups",
			"cloudy_lens.faces.resume_reviews",
		],
		"*/15 * * * *": ["cloudy_lens.organize.resume", "cloudy_lens.devicesync.resume"],
		"*/3 * * * *": ["cloudy_lens.recheck.resume"],
	},
}

cloudy_share_targets = {"lens_asset": "cloudy_lens.links", "lens_album": "cloudy_lens.links"}

# Device evidence changed for items already backed up (devicesync.update_evidence): organisation runs soon.
cloudy_lens_evidence_changed = ["cloudy_lens.organize.on_evidence_changed"]

# The media worker looked at how a video was written (D-217).
cloudy_looks_ready = ["cloudy_lens.sources.on_looks"]
