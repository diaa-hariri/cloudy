app_name = "cloudy_tempo"
app_title = "Cloudy Tempo"
app_publisher = "Cloudy"
app_description = "Tempo: reminders, due dates and recurring payments to record in Cloudy."
app_email = "dev@cloudy.invalid"
app_license = "Proprietary"

required_apps = ["cloudy_core"]

cloudy_api_routes = ["cloudy_tempo.api.ROUTES"]

# Launcher entry (D-189): off until an administrator turns it on; the role grants access.
cloudy_apps = [
	{
		"id": "tempo",
		"name": "Tempo",
		"role": "Tempo User",
		"path": "/tempo",
		"order": 5,
		"default_enabled": False,
		"features": [
			"items_v1",
			"scan_v1",
		],  # scan_v1: Smart Scan drafts (tempo/items?drafts=1), linked document
	}
]

after_install = "cloudy_core.install.ensure_platform"
after_migrate = ["cloudy_tempo.install.after_migrate"]

scheduler_events = {"daily": ["cloudy_tempo.tempo.daily"]}

# Core reminders (cloudy_core/reminders.py): what a Tempo reminder says.
cloudy_reminder_due = ["tempo:cloudy_tempo.tempo.reminder_due"]
cloudy_app_footprint = ["cloudy_tempo.tempo.footprint"]
cloudy_account_purge = ["cloudy_tempo.tempo.purge_account"]

# Smart Scan (D-192): reminders already saved from the same document.
cloudy_scan_duplicates = ["cloudy_tempo.tempo.scan_duplicates"]

# Translated by Core, at the person's choice (D-216).
cloudy_translation_sources = ["cloudy_tempo.translated.SOURCES"]
