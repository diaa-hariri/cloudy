app_name = "cloudy_basket"
app_title = "Cloudy Basket"
app_publisher = "Cloudy"
app_description = "Basket: shared shopping lists for Cloudy."
app_email = "dev@cloudy.invalid"
app_license = "Proprietary"

# Shared platform services (identity, sharing between accounts, notifications, API router) live in Core.
required_apps = ["cloudy_core"]

cloudy_api_routes = ["cloudy_basket.api.ROUTES"]

# Launcher entry (D-189): off until an administrator turns it on; the role grants access.
cloudy_apps = [
	{
		"id": "basket",
		"name": "Basket",
		"role": "Basket User",
		"path": "/basket",
		"order": 3,
		"default_enabled": False,
		"features": ["lists_v1"],
	}
]

after_install = "cloudy_core.install.ensure_platform"
after_migrate = ["cloudy_basket.install.after_migrate"]

scheduler_events = {
	"cron": {"* * * * *": ["cloudy_basket.basket.flush_notices"]},
	"daily": ["cloudy_basket.basket.daily"],
}

# Settings > Applications: what Basket keeps ("12 items stay on your server").
cloudy_app_footprint = ["cloudy_basket.basket.footprint"]
# Account deletion: the person's lists and items.
cloudy_account_purge = ["cloudy_basket.basket.purge_account"]

# Translated by Core, at the person's choice (D-216).
cloudy_translation_sources = ["cloudy_basket.translated.SOURCES"]
