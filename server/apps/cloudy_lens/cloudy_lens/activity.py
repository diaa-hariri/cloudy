"""Lens counters for the shell's sync indicator (cloudy_core.activity, hook `cloudy_activity`)."""

from __future__ import annotations

import frappe


def for_user(user: str) -> dict:
	# Work in progress (preparing, imports) and items the server could not prepare (failed): a failure is
	# reported, never counted as work, so no indicator stays busy because of it.
	counts = dict(
		frappe.db.sql(
			"""select media_state, count(*) from `tabLens Asset`
			where owner_user = %s and media_state in ('pending', 'failed') and trashed = 0 group by media_state""",
			(user,),
		)
	)
	imports = frappe.db.count("Lens Import", {"target_user": user, "state": ("in", ("queued", "running"))})
	return {
		"lens_preparing": counts.get("pending", 0),
		"lens_imports": imports,
		**_background(user),
		"lens_deleting": _deleting(user),
		"lens_failed": counts.get("failed", 0),
	}


def _deleting(user: str) -> int:
	from cloudy_lens import lens

	status = lens.trash_status(user)
	return status["remaining"] if status["deleting"] else 0


def _background(user: str) -> dict:
	"""Work that follows the thumbnails: video conversions (playback copies, hover previews) and, for the AI
	services that are on, faces, smart search and text recognition. Counted once a minute per user."""
	key = f"cloudy_lens:activity:{user}"
	cached = frappe.cache.get_value(key)
	if cached is not None:
		return cached
	busy = "('pending', 'processing')"
	videos = frappe.db.sql(
		f"""select count(*) from `tabLens Asset` a join `tabCloudy Media Item` m on m.name = a.`blob`
		where a.owner_user = %s and a.trashed = 0 and a.kind = 'video'
		and (m.playback in {busy} or m.motion in {busy})""",
		(user,),
	)[0][0]
	from cloudy_lens import clip, faces, ocr

	states = [
		f"a.{column} in {busy}"
		for column, service in (("faces_state", faces), ("clip_state", clip), ("ocr_state", ocr))
		if service.settings().get("enabled")
	]
	analysing = 0
	if states:
		analysing = frappe.db.sql(
			f"""select count(*) from `tabLens Asset` a where a.owner_user = %s and a.trashed = 0
			and ({" or ".join(states)})""",
			(user,),
		)[0][0]
	result = {"lens_videos": int(videos), "lens_analysing": int(analysing)}
	frappe.cache.set_value(key, result, expires_in_sec=60)
	return result
