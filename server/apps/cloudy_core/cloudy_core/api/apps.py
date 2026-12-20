"""Settings > Applications (D-189): which apps are on for this installation, and who can use them.

Everyone signed in reads it through `GET apps` (the launcher: `on` per app and `admins`, members see the
page read-only with who to ask); only administrators (with
two-factor, as every admin route) turn apps on or off and give people access. Each app may declare a
`cloudy_app_footprint` hook returning how many items it keeps, shown when an app is turned off ("9 reminders
stay on your server").
"""

from __future__ import annotations

import frappe

from cloudy_core import apps
from cloudy_core.api.router import ApiError, ApiRequest, Route
from cloudy_core.api.schema import obj

ID = {"type": "string", "pattern": "^[a-z]{2,16}$"}


def _footprints() -> dict[str, int]:
	out: dict[str, int] = {}
	for path in frappe.get_hooks("cloudy_app_footprint"):
		try:
			out.update(frappe.get_attr(path)() or {})
		except Exception:
			frappe.log_error(title=f"Cloudy app footprint {path} failed")
	return out


def _admins() -> list[str]:
	"""First names of the administrators, so members know who to ask."""
	from cloudy_core.identity.accounts import ROLE_ADMIN

	rows = frappe.db.sql(
		"""select distinct u.first_name from `tabUser` u join `tabHas Role` r on r.parent = u.name
		where r.role = %s and u.enabled = 1 and u.name not in ('Administrator', 'Guest')
		order by u.creation limit 3""",
		ROLE_ADMIN,
	)
	return [r[0] for r in rows if r[0]]


def _members(role: str) -> int:
	return frappe.db.sql(
		"""select count(distinct u.name) from `tabUser` u join `tabHas Role` r on r.parent = u.name
		where r.role = %s and u.enabled = 1 and u.name not in ('Administrator', 'Guest')""",
		role,
	)[0][0]


def admin_list(r: ApiRequest):
	counts = _footprints()
	roles = {a["id"]: a["role"] for a in apps.registry()}
	return {
		"apps": [
			{**d, "members": _members(roles[d["id"]]), "items": counts.get(d["id"])} for d in apps.details()
		]
	}


def admin_set(r: ApiRequest):
	return apps.set_enabled(r.user, r.params["id"], bool(r.body["enabled"]))


def admin_members(r: ApiRequest):
	"""Active accounts and whether each holds the app's role (whatever the app's state); `id` is the account
	to change with PATCH admin/users/{id}."""
	role = apps.app_role(r.params["id"])
	if not role:
		raise ApiError(404, "not_found", "No such app")
	rows = frappe.db.sql(
		"""select a.name as id, u.name as email, u.full_name as name,
			exists(select 1 from `tabHas Role` r where r.parent = u.name and r.role = %s) as has_access
		from `tabUser` u join `tabCloudy Account` a on a.user = u.name
		where u.enabled = 1 and u.name not in ('Administrator', 'Guest')
		order by u.full_name limit 500""",
		role,
		as_dict=True,
	)
	return {"members": [{**m, "has_access": bool(m["has_access"])} for m in rows]}


ROUTES = (
	Route(
		"GET",
		"admin/apps",
		admin_list,
		access="admin",
		summary="Apps of this server with their state, members and what they keep",
	),
	Route(
		"PUT",
		"admin/apps/{id}",
		admin_set,
		access="admin",
		summary="Turn an app on or off for everyone (nothing is deleted; off: its API refuses requests)",
		body=obj({"enabled": {"type": "boolean"}}, ("enabled",)),
		errors=("not_found",),
	),
	Route(
		"GET",
		"admin/apps/{id}/members",
		admin_members,
		access="admin",
		summary="Accounts and whether each can use the app (change it with PATCH admin/users/{id})",
		errors=("not_found",),
	),
)
