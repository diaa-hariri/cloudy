"""Access to Cloudy Settings with typed helpers."""

import frappe

REGISTRATION_POLICIES = ("invitation", "admin", "open")


def get_settings():
	return frappe.get_cached_doc("Cloudy Settings")


def public_view() -> dict:
	s = get_settings()
	return {"server_name": s.server_name, "registration_policy": s.registration_policy}


def admin_view() -> dict:
	from cloudy_core.storage import status as storage_status

	s = get_settings()
	return {
		"server_name": s.server_name,
		"registration_policy": s.registration_policy,
		"default_app_access": {"lens": bool(s.default_lens_access), "drive": bool(s.default_drive_access)},
		"invitation_ttl_hours": s.invitation_ttl_hours,
		"verification_ttl_hours": s.verification_ttl_hours,
		"recovery_ttl_minutes": s.recovery_ttl_minutes,
		"session_idle_hours": s.session_idle_hours,
		"session_max_age_days": s.session_max_age_days,
		"login_max_failures": s.login_max_failures,
		"login_lockout_minutes": s.login_lockout_minutes,
		"min_password_length": s.min_password_length,
		"min_password_score": s.min_password_score,
		"audit_retention_days": s.audit_retention_days,
		"admin_two_factor_required": bool(s.admin_two_factor_required),
		"share_links_enabled": bool(s.share_links_enabled),
		"share_link_max_days": s.share_link_max_days,
		"storage": {
			"root": s.storage_root,
			"default_quota_gb": s.storage_default_quota_gb,
			"max_upload_size_gb": s.max_upload_size_gb,
			"max_parallel_uploads": s.max_parallel_uploads,
			"upload_ticket_minutes": s.upload_ticket_minutes,
			"upload_idle_hours": s.upload_idle_hours,
			"download_ttl_minutes": s.download_ttl_minutes,
			"media_download_hours": s.media_download_hours,
			"gc_grace_hours": s.gc_grace_hours,
			"quarantine_retention_days": s.quarantine_retention_days,
			**storage_status(),
		},
	}


# API field -> DocType field for settings an administrator may change. The administrators' 2FA policy is not
# here: it has its own route with reauthentication (identity/admin_policy.py).
EDITABLE = {
	"server_name": "server_name",
	"registration_policy": "registration_policy",
	"invitation_ttl_hours": "invitation_ttl_hours",
	"verification_ttl_hours": "verification_ttl_hours",
	"recovery_ttl_minutes": "recovery_ttl_minutes",
	"session_idle_hours": "session_idle_hours",
	"session_max_age_days": "session_max_age_days",
	"login_max_failures": "login_max_failures",
	"login_lockout_minutes": "login_lockout_minutes",
	"min_password_length": "min_password_length",
	"min_password_score": "min_password_score",
	"audit_retention_days": "audit_retention_days",
	"share_links_enabled": "share_links_enabled",
	"share_link_max_days": "share_link_max_days",
}
STORAGE_EDITABLE = (
	"default_quota_gb",
	"max_upload_size_gb",
	"max_parallel_uploads",
	"upload_ticket_minutes",
	"upload_idle_hours",
	"download_ttl_minutes",
	"media_download_hours",
	"gc_grace_hours",
	"quarantine_retention_days",
)


def update(changes: dict) -> None:
	doc = frappe.get_doc("Cloudy Settings")
	for key, fieldname in EDITABLE.items():
		if key in changes:
			value = changes[key]
			doc.set(fieldname, int(value) if isinstance(value, bool) else value)
	if "default_app_access" in changes:
		access = changes["default_app_access"]
		if "lens" in access:
			doc.default_lens_access = int(access["lens"])
		if "drive" in access:
			doc.default_drive_access = int(access["drive"])
	if "storage" in changes:
		storage = changes["storage"]
		if "root" in storage:
			doc.storage_root = storage["root"]
		for key in STORAGE_EDITABLE:
			if key in storage:
				doc.set("storage_default_quota_gb" if key == "default_quota_gb" else key, storage[key])
	doc.save(ignore_permissions=True)
