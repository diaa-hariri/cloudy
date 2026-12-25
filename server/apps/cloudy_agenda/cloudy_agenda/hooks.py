app_name = "cloudy_agenda"
app_title = "Cloudy Agenda"
app_publisher = "Cloudy"
app_description = "Agenda: appointments for the household in Cloudy."
app_email = "dev@cloudy.invalid"
app_license = "Proprietary"

required_apps = ["cloudy_core"]

cloudy_api_routes = ["cloudy_agenda.api.ROUTES"]

# Launcher entry (D-189): off until an administrator turns it on; the role grants access.
cloudy_apps = [
	{
		"id": "agenda",
		"name": "Agenda",
		"role": "Agenda User",
		"path": "/agenda",
		"order": 4,
		"default_enabled": False,
		# scan_v1: Smart Scan drafts, linked document (D-192); scan_review_v1: scan-appointments takes `reviewed`;
		# admin_view_v1: administrators may see every appointment read-only (`admin_view` on events, D-201)
		"features": ["events_v1", "scan_v1", "scan_review_v1", "admin_view_v1"],
	}
]

after_install = "cloudy_core.install.ensure_platform"
after_migrate = ["cloudy_agenda.install.after_migrate"]

scheduler_events = {"daily": ["cloudy_agenda.agenda.daily"]}

# Core reminders (cloudy_core/reminders.py): what an Agenda reminder says.
cloudy_reminder_due = ["agenda:cloudy_agenda.agenda.reminder_due"]
cloudy_app_footprint = ["cloudy_agenda.agenda.footprint"]
cloudy_account_purge = ["cloudy_agenda.agenda.purge_account"]

# Smart Scan (D-192): appointments already saved from the same document.
cloudy_scan_duplicates = ["cloudy_agenda.agenda.scan_duplicates"]

# Translated by Core, at the person's choice (D-216).
cloudy_translation_sources = ["cloudy_agenda.translated.SOURCES"]
