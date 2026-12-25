app_name = "cloudy_core"
app_title = "Cloudy Core"
app_publisher = "Cloudy"
app_description = (
	"Shared platform for Cloudy: identity, devices, storage, transfer control, API router, audit."
)
app_email = "dev@cloudy.invalid"
app_license = "Proprietary"

# Routes of the versioned API (/api/cloudy/v1/...). Each entry is the dotted path of an iterable of
# cloudy_core.api.router.Route. Lens and Drive register their own routes the same way.
cloudy_api_routes = [
	"cloudy_core.api.health.ROUTES",
	"cloudy_core.api.discovery.ROUTES",
	"cloudy_core.api.auth.ROUTES",
	"cloudy_core.api.account.ROUTES",
	"cloudy_core.api.admin.ROUTES",
	"cloudy_core.api.storage.ROUTES",
	"cloudy_core.api.media.ROUTES",
	"cloudy_core.api.operations.ROUTES",
	"cloudy_core.api.links.ROUTES",
	"cloudy_core.api.scanners.ROUTES",
	"cloudy_core.api.apps.ROUTES",
	"cloudy_core.api.oauth.ROUTES",
	"cloudy_core.api.notifications.ROUTES",
	"cloudy_core.api.scan.ROUTES",
	"cloudy_core.api.translation.ROUTES",
]

# Server-side boundary between Cloudy and generic Frappe (see cloudy_core.guard).
before_request = ["cloudy_core.guard.before_request"]
after_request = ["cloudy_core.guard.after_request"]
before_login = ["cloudy_core.guard.refuse_native_login"]
on_session_creation = ["cloudy_core.guard.on_session_creation"]

after_install = "cloudy_core.install.after_install"
after_migrate = ["cloudy_core.install.after_migrate"]

scheduler_events = {
	"hourly": ["cloudy_core.maintenance.purge_expired_links", "cloudy_core.account_deletion.purge_due"],
	"cron": {
		"*/5 * * * *": [
			"cloudy_core.storage.engine.expire_uploads",
			"cloudy_core.docintel.service.expire",
			# Texts not translated yet, a few at a time (D-216).
			"cloudy_core.translation.sweep",
		],
		# Agenda and Tempo reminders (D-190): due rows of apps that are on, deduplicated by key.
		"* * * * *": ["cloudy_core.reminders.run"],
	},
	"daily": [
		"cloudy_core.maintenance.purge_old_audit_events",
		"cloudy_core.notifications.purge",
		"cloudy_core.storage.places.assign_pending",
		"cloudy_core.identity.oauth.purge_expired",
		"cloudy_core.storage.engine.recount_all_usage",
		"cloudy_core.reminders.purge_old",
	],
}

# Account deletion: the shares an account received and its pending reminders (D-190).
cloudy_account_purge = [
	"cloudy_core.collab.purge_user",
	"cloudy_core.reminders.purge_user",
	"cloudy_core.docintel.service.purge_user",
]

# Smart Scan (D-192): files uploaded for an analysis, and the text layer of scanned PDFs.
cloudy_upload_committed = ["cloudy_core.docintel.service.on_upload_committed"]
cloudy_doctext_ready = ["cloudy_core.docintel.service.on_text"]
cloudy_docpages_ready = ["cloudy_core.docintel.service.on_pages"]

# Native apps: Cloudy OAuth access tokens (Authorization: Bearer cat_...), see identity/oauth.py.
auth_hooks = ["cloudy_core.identity.oauth.authenticate_request"]
