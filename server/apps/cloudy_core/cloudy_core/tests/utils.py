"""Shared helpers for Cloudy Core service tests (synthetic data only)."""

import json
import uuid

import frappe

from cloudy_core.api.router import get_router

DOMAIN = "cloudy-test.example"
PASSWORD = "Quiet-Orchard-7341-Lantern"


def address(label: str = "user") -> str:
	return f"{label}-{uuid.uuid4().hex[:10]}@{DOMAIN}"


def make_user(label="user", apps=("lens", "drive"), admin=False, password=PASSWORD, two_factor=None) -> str:
	"""Synthetic account; administrators count as 2FA-enrolled unless two_factor=False."""
	from cloudy_core import audit
	from cloudy_core.identity import accounts

	email = address(label)
	accounts.provision(
		email,
		f"Test {label}",
		password=password,
		apps={a: a in apps for a in accounts.app_roles()},
		admin=admin,
		created_via="admin",
		email_verified=True,
	)
	if two_factor if two_factor is not None else admin:
		from cloudy_core.identity import twofactor

		twofactor._set_flag(email, True)
	audit.flush()
	return email


def call(method: str, path: str, body=None, query=None, as_user: str | None = None):
	"""Handle one API request in-process through the real router; returns (status, json)."""
	previous = frappe.session.user
	if as_user:
		frappe.set_user(as_user)
	try:
		response = get_router().handle(method, path, query or {}, body)
	finally:
		if as_user:
			frappe.set_user(previous)
	# Like Frappe after an HTTP request: successful unsafe requests are committed.
	if method != "GET" and response.status_code < 400:
		frappe.db.commit()
	text = response.get_data(as_text=True)
	return response.status_code, (json.loads(text) if text else None)


def cleanup():
	from cloudy_core.devguard import require_disposable

	require_disposable("delete synthetic test data")
	from cloudy_core import mail, ratelimit

	frappe.db.rollback()
	for user in frappe.get_all("User", filters={"name": ["like", f"%@{DOMAIN}"]}, pluck="name"):
		blobs = frappe.get_all("Cloudy Blob", filters={"user": user}, pluck="name")
		if blobs:
			frappe.db.delete("Cloudy Media Item", {"name": ["in", blobs]})
		for doctype in (
			"Cloudy Object Ref",
			"Cloudy Upload Session",
			"Cloudy Storage Reservation",
			"Cloudy Blob",
		):
			frappe.db.delete(doctype, {"user": user})
		frappe.db.delete("Cloudy Push Token", {"user": user})
		frappe.db.delete("Cloudy Device", {"user": user})
		frappe.db.delete("Cloudy Notification", {"user": user})
		frappe.db.delete("Cloudy Account", {"user": user})
		frappe.db.delete("Cloudy Token", {"user": user})
		frappe.delete_doc("User", user, ignore_permissions=True, force=True, delete_permanently=True)
	frappe.db.delete("Cloudy Token", {"email": ["like", f"%@{DOMAIN}"]})
	frappe.db.delete("Cloudy Invitation", {"email": ["like", f"%@{DOMAIN}"]})
	# Frappe creates a Contact per User; delete it with its child rows (and any orphans left behind).
	for contact in frappe.get_all(
		"Contact Email", filters={"email_id": ["like", f"%@{DOMAIN}"]}, pluck="parent"
	):
		if frappe.db.exists("Contact", contact):
			frappe.delete_doc(
				"Contact", contact, ignore_permissions=True, force=True, delete_permanently=True
			)
	frappe.db.delete("Contact Email", {"email_id": ["like", f"%@{DOMAIN}"]})
	frappe.db.commit()
	ratelimit.reset_all()
	mail.clear_captured()


def scheduled_jobs() -> list[str]:
	"""Every scheduled job (hourly, daily, cron...) of the installed Cloudy apps, by dotted path."""
	jobs = []
	for app in frappe.get_installed_apps():
		if not app.startswith("cloudy_"):
			continue
		for key, value in (frappe.get_hooks("scheduler_events", app_name=app) or {}).items():
			for methods in value.values() if key == "cron" else [value]:
				jobs += [m for m in methods if m not in jobs]
	return jobs


def run_scheduled_jobs() -> list[str]:
	"""Run every scheduled Cloudy job once, committing after each, as the scheduler would."""
	jobs = scheduled_jobs()
	for method in jobs:
		frappe.get_attr(method)()
		frappe.db.commit()
	return jobs


def purge_test_app_data() -> None:
	"""Remove what the apps keep for synthetic accounts (their own account-purge hooks)."""
	frappe.db.rollback()
	users = frappe.get_all("User", {"name": ["like", f"%@{DOMAIN}"]}, pluck="name")
	for path in frappe.get_hooks("cloudy_account_purge"):
		for user in users:
			frappe.get_attr(path)(user)
	frappe.db.commit()
