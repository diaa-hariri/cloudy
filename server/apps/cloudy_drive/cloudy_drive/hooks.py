app_name = "cloudy_drive"
app_title = "Cloudy Drive"
app_publisher = "Cloudy"
app_description = "Drive: file and folder management for Cloudy."
app_email = "dev@cloudy.invalid"
app_license = "Proprietary"

# Shared platform services (identity, storage, API router) live in Core. Lens and Drive never
# depend on each other; cross-app actions go through Core's interop contracts.
required_apps = ["cloudy_core"]

# API routes of this app (see cloudy_core/hooks.py).
cloudy_api_routes = ["cloudy_drive.api.ROUTES"]

# Administration home: what the app holds and how much was added recently.
cloudy_admin_summary = ["cloudy_drive.drive.admin_summary"]

# Launcher entry. The role grants access to Drive; Core creates it and manages who has it.
cloudy_apps = [
	{
		"id": "drive",
		"name": "Drive",
		"role": "Drive User",
		"path": "/drive",
		"order": 2,
		"default_enabled": True,  # on unless an administrator turns it off (D-189)
		# Optional contracts (discovery `capabilities.features`, as `drive.<name>`).
		"features": [
			"client_times_v1",
			"upload_source_v1",
			"upload_naming_v1",  # source.naming "off": a scan already named by Smart Scan is not renamed
			"sort_modified_v1",
			"scan_names_v1",
			"recipients_v1",
		],
	}
]

# Creates this app's access role as soon as the app is installed.
after_install = "cloudy_core.install.ensure_platform"

# Core storage hooks: a committed Drive upload becomes a file in its folder (same transaction), and
# files shared with someone can be downloaded by them (transfer re-checks every request).
cloudy_upload_committed = ["cloudy_drive.drive.on_upload_committed"]
cloudy_ref_readable = ["cloudy_drive.drive.ref_readable"]
cloudy_trashed_refs = ["cloudy_drive.drive.trashed_refs"]
cloudy_logical_usage = ["cloudy_drive.drive.logical_usage"]
# The text layer of a scanned PDF, read by the office worker: a name suggestion (D-174, D-182).
cloudy_doctext_ready = ["cloudy_drive.scannames.on_text"]
# Smart Scan (D-192): files read where they are, default folders, documents linked to Agenda and Tempo.
cloudy_scan_file = ["cloudy_drive.smartscan.scan_file"]
cloudy_scan_naming = ["cloudy_drive.scannames.scan_naming"]
cloudy_scan_folder = ["cloudy_drive.smartscan.scan_folder"]
cloudy_document_view = ["cloudy_drive.smartscan.document"]
# Integrated scanners file into a folder of an account's My Drive (D-178).
cloudy_scanner_upload = ["cloudy_drive.scanners.upload"]
cloudy_scanner_upload_result = ["cloudy_drive.scanners.upload_result"]

after_migrate = ["cloudy_drive.install.after_migrate"]

scheduler_events = {
	"daily": ["cloudy_drive.install.daily"],
}

cloudy_share_targets = {"drive_node": "cloudy_drive.links"}

# Account deletion: everything Drive holds for the account.
cloudy_account_purge = ["cloudy_drive.drive.purge_account"]
