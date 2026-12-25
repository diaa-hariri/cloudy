"""Idempotent installation steps (run after install and after every migrate)."""

import frappe

from cloudy_core.apps import registry
from cloudy_core.identity.accounts import ROLE_ADMIN, ROLE_USER


def after_install():
	ensure_platform()


def after_migrate():
	from cloudy_core.storage import doctext

	ensure_platform()
	ensure_uuid_links()
	ensure_usage_index()
	doctext.ensure_table()
	from cloudy_core.docintel import service as scan_service

	scan_service.ensure_table()
	from cloudy_core import scanners

	scanners.ensure_tables()
	from cloudy_core import apps, collab, reminders, translation

	apps.ensure_table()
	collab.ensure_tables()
	reminders.ensure_table()
	translation.ensure_table()
	# Location search: prefix lookups by name, nearest place by latitude band.
	frappe.db.add_index("Cloudy Place", ["place_name"], index_name="cloudy_place_name")
	frappe.db.add_index("Cloudy Place", ["ascii_name"], index_name="cloudy_place_ascii")
	frappe.db.add_index("Cloudy Place", ["latitude", "longitude"], index_name="cloudy_place_position")
	frappe.db.add_index("Cloudy Place", ["population"], index_name="cloudy_place_population")
	if not frappe.db.sql("show index from `tabCloudy Place` where Key_name = 'cloudy_place_names'"):
		# Other names (Genf, Ginevra, جنيف…): word-prefix search without scanning the table.
		frappe.db.sql_ddl(
			"alter table `tabCloudy Place` add fulltext index `cloudy_place_names` (`alt_names`)"
		)
	# Background tasks are claimed by their state: an idle worker's poll then reads only the waiting rows
	# instead of sorting every processed item (120 ms per poll at 30,000 items without them).
	for task in ("motion", "tile", "meta", "playback"):
		frappe.db.add_index("Cloudy Media Item", [task, "priority"], index_name=f"cloudy_media_{task}")
	# Notification centre: a user's list by last update, unread count, coalescing by group.
	frappe.db.add_index("Cloudy Notification", ["user", "modified"], index_name="cloudy_notification_list")
	frappe.db.add_index("Cloudy Notification", ["user", "read_at"], index_name="cloudy_notification_unread")
	frappe.db.add_index("Cloudy Notification", ["user", "group_key"], index_name="cloudy_notification_group")


CLOUDY_APPS = ("cloudy_core", "cloudy_lens", "cloudy_drive")
UUID_RE = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"


def ensure_uuid_links() -> list[str]:
	"""Link columns to a UUID-named DocType must be `uuid`, like the names they point to: a join between a
	varchar link and a uuid name cannot use the index (the storage split became quadratic, D-166). Frappe
	picks the type when it creates the table, so a link to a DocType created later in the same installation
	stays varchar until that DocType's JSON changes. Converted here: values are checked first (empty
	strings become NULL); a column holding anything else is reported and left alone."""
	changed = []
	uuid_doctypes = set(frappe.get_all("DocType", filters={"autoname": "UUID"}, pluck="name"))
	modules = frappe.get_all("Module Def", filters={"app_name": ["in", CLOUDY_APPS]}, pluck="name")
	doctypes = frappe.get_all(
		"DocType", filters={"module": ["in", modules], "istable": ["in", [0, 1]]}, pluck="name"
	)
	for doctype in doctypes:
		meta = frappe.get_meta(doctype)
		if meta.issingle or meta.is_virtual:
			continue
		table = f"tab{doctype}"
		for df in meta.fields:
			if df.fieldtype != "Link" or df.options not in uuid_doctypes:
				continue
			if (frappe.db.get_column_type(doctype, df.fieldname) or "").lower() in ("uuid", ""):
				continue
			column = df.fieldname
			frappe.db.sql(f"update `{table}` set `{column}` = null where `{column}` = ''")
			bad = frappe.db.sql(
				f"select count(*) from `{table}` where `{column}` is not null and lower(`{column}`) not rlike %s",
				UUID_RE,
			)[0][0]
			if bad:
				print(f"cloudy: {table}.{column} holds {bad} values that are not UUIDs; left as it is")
				continue
			frappe.db.sql_ddl(f"alter table `{table}` modify column `{column}` uuid null default null")
			changed.append(f"{table}.{column}")
	if changed:
		print("cloudy: link columns now uuid:", ", ".join(changed))
	return changed


def ensure_usage_index() -> None:
	"""Storage split (usage_by_app): one covering index lookup per stored file, no row read (D-166).
	Raw DDL: `blob` is a reserved word that frappe.db.add_index does not quote."""
	if not frappe.db.sql("show index from `tabCloudy Object Ref` where Key_name = 'cloudy_ref_usage'"):
		frappe.db.sql_ddl(
			"alter table `tabCloudy Object Ref` add index `cloudy_ref_usage` (`blob`, `app`, `content_type`)"
		)


def ensure_platform():
	ensure_roles()
	ensure_settings()
	from cloudy_core.identity import oauth

	oauth.ensure_default_client()


def ensure_roles():
	"""Cloudy's roles never grant Desk access (users are Website Users)."""
	for role in [ROLE_USER, ROLE_ADMIN, *(app["role"] for app in registry())]:
		if frappe.db.exists("Role", role):
			if frappe.db.get_value("Role", role, "desk_access"):
				frappe.db.set_value("Role", role, "desk_access", 0)
			continue
		frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 0}).insert(
			ignore_permissions=True
		)


def ensure_settings():
	"""Persist defaults for settings that have no stored value, then apply them to Frappe.

	The stored rows are checked, not the loaded document: Frappe fills defaults in memory only
	while a single DocType has no rows at all, so a partially stored one would read as empty."""
	stored = frappe.db.get_singles_dict("Cloudy Settings", cast=False)
	doc = frappe.get_doc("Cloudy Settings")
	missing = False
	for df in doc.meta.fields:
		if df.default is not None and stored.get(df.fieldname) in (None, ""):
			# Not doc.get(): a missing Check or Int reads as 0 in memory, which would hide the default.
			doc.set(df.fieldname, df.default)
			missing = True
	if missing:
		frappe.flags.cloudy_installing = True
		try:
			doc.save(ignore_permissions=True)
		finally:
			frappe.flags.cloudy_installing = False
	else:
		sync_frappe_settings(doc)


def sync_frappe_settings(doc):
	"""Frappe enforces idle expiry and its own password policy (Desk); keep them in line with Cloudy."""
	frappe.db.set_single_value(
		"System Settings",
		{
			"session_expiry": f"{int(doc.session_idle_hours):02d}:00:00",
			"enable_password_policy": 1,
			"minimum_password_score": str(max(2, min(4, int(doc.min_password_score)))),
			"logout_on_password_reset": 1,
		},
	)


def configure_transfer(path: str) -> None:
	"""Store the ticket signing key and service secret (generated by `cloudy.sh setup`) in the
	site config. Called with `bench execute`; never logs the values."""
	import json

	from frappe.installer import update_site_config

	with open(path) as f:
		keys = json.load(f)
	for key in ("cloudy_transfer_signing_key", "cloudy_transfer_service_secret"):
		if frappe.conf.get(key) != keys[key]:
			update_site_config(key, keys[key])


def enroll_development_admin(path: str) -> None:
	"""Development only: enroll the Administrator in TOTP (administrators need 2FA) and keep the
	secret in the bench's private state directory for scripted sign-in. Idempotent."""
	import os

	import pyotp
	from frappe.twofactor import set_default
	from frappe.utils.password import encrypt

	from cloudy_core.identity import twofactor

	if frappe.conf.get("cloudy_environment") != "development":
		raise RuntimeError("development sites only")
	if twofactor.is_enabled("Administrator") and os.path.exists(path):
		return
	secret = pyotp.random_base32()
	fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
	with os.fdopen(fd, "w") as f:
		f.write(secret + "\n")
	set_default("Administrator_otpsecret", encrypt(secret))
	set_default("Administrator_otplogin", 1)
	twofactor._set_flag("Administrator", True)
	frappe.db.commit()
