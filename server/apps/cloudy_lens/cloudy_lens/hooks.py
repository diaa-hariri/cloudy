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
cloudy_apps = [{"id": "lens", "name": "Lens", "role": "Lens User", "path": "/lens", "order": 1}]

# Creates this app's access role as soon as the app is installed.
after_install = "cloudy_core.install.ensure_platform"
after_migrate = ["cloudy_lens.install.after_migrate"]

# Core storage events: finished uploads become assets; media processing results update them.
cloudy_upload_committed = ["cloudy_lens.lens.on_upload_committed"]
cloudy_ref_readable = ["cloudy_lens.lens.ref_readable"]
cloudy_trashed_refs = ["cloudy_lens.lens.trashed_refs"]
cloudy_media_ready = ["cloudy_lens.lens.on_media_ready"]
cloudy_media_places = ["cloudy_lens.lens.on_media_places"]

scheduler_events = {"daily": ["cloudy_lens.install.daily"]}

cloudy_share_targets = {"lens_asset": "cloudy_lens.links", "lens_album": "cloudy_lens.links"}
