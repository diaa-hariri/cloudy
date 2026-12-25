app_name = "cloudy_flow"
app_title = "Cloudy Flow"
app_publisher = "Cloudy"
app_description = "Flow: personal tasks, projects and sprints for Cloudy."
app_email = "dev@cloudy.invalid"
app_license = "Proprietary"

# Shared platform services (identity, API router, change numbers) live in Core.
required_apps = ["cloudy_core"]

cloudy_api_routes = ["cloudy_flow.api.ROUTES"]

# Launcher entry (D-189, D-206): off until an administrator turns it on; the role grants access. Not "Flow User":
# Frappe has a role of that name, which opens its AI agents.
cloudy_apps = [
	{
		"id": "flow",
		"name": "Flow",
		"role": "Cloudy Flow User",
		"path": "/flow",
		"order": 6,
		"default_enabled": False,
		"features": ["tasks_v1", "task_status_v1", "task_activity_v1"],
	}
]

after_install = "cloudy_core.install.ensure_platform"
after_migrate = ["cloudy_flow.install.after_migrate"]

# Reads and writes close an overdue sprint themselves: this only tells the open apps, and nobody waits for it.
scheduler_events = {
	"cron": {"*/15 * * * *": ["cloudy_flow.flow.close_overdue", "cloudy_flow.activity.release"]},
	"daily": ["cloudy_flow.flow.daily"],
}

# Settings > Applications: what Flow keeps ("12 items stay on your server").
cloudy_app_footprint = ["cloudy_flow.flow.footprint"]
# Account deletion: the person's tasks, projects and sprints.
cloudy_account_purge = ["cloudy_flow.flow.purge_account"]

# Files of a task's conversation (D-208): stored by Core, opened only through their task.
cloudy_upload_committed = ["cloudy_flow.activity.on_upload_committed"]
cloudy_ref_readable = ["cloudy_flow.activity.ref_readable"]
cloudy_media_ready = ["cloudy_flow.activity.on_media_ready"]
cloudy_logical_usage = ["cloudy_flow.activity.logical_usage"]

# Translated by Core, at the person's choice (D-216).
cloudy_translation_sources = ["cloudy_flow.translated.SOURCES"]
