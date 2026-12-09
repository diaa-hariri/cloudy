"""Data that must survive container recreation, restarts, backup/restore and updates.

usage: CLOUDY_URL=... python3 -I persistence.py seed  ACCOUNTS_FILE STATE_FILE
       CLOUDY_URL=... python3 -I persistence.py check ACCOUNTS_FILE STATE_FILE

seed: the first user account uploads one photo to Lens (waits for its thumbnail) and one file to Drive, and
records their ids and SHA-256. check: both are still listed and download byte for byte, the thumbnail is served.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cloudy_client import Client, absolute, png, read_accounts, tus  # noqa: E402

failures = 0


def check(name, cond, detail=""):
	global failures
	print(("  ok    " if cond else "  FAIL  ") + name + ("" if cond else f"  — {str(detail)[:300]}"), flush=True)
	failures += 0 if cond else 1
	return cond


def wait_ready(c, aid, timeout=240):
	deadline, info = time.time() + timeout, {}
	while time.time() < deadline:
		_, info = c.api("GET", f"/lens/assets/{aid}")
		if info.get("processing") in ("ready", "failed"):
			break
		time.sleep(2)
	return info


def seed(c, state):
	photo = png(secrets.randbelow(200) + 7, 160, 120)
	st, t = c.api("POST", "/lens/uploads", {"filename": "persist.png", "size": len(photo), "content_type": "image/png", "sha256": hashlib.sha256(photo).hexdigest()})
	ok, _ = tus(c, t, photo) if st == 201 else (False, None)
	_, res = c.api("GET", f"/lens/uploads/{t.get('upload_id')}")
	asset = res.get("asset") or {}
	aid = asset.get("id") if isinstance(asset, dict) else asset
	check("Lens photo uploaded", ok and aid, res)
	info = wait_ready(c, aid)
	check("Lens photo processed (thumbnail ready)", info.get("processing") == "ready", info.get("processing"))
	_, root = c.api("GET", "/drive/root")
	st, fol = c.api("POST", "/drive/folders", {"parent_id": root.get("id"), "name": "persistence-check"})
	doc = b"Cloudy persistence check " + secrets.token_hex(16).encode() + b"\n"
	st, t = c.api("POST", "/drive/uploads", {"parent_id": fol.get("id"), "name": "keep.txt", "size": len(doc), "content_type": "text/plain"})
	ok, _ = tus(c, t, doc) if st == 201 else (False, None)
	_, res = c.api("GET", f"/drive/uploads/{t.get('upload_id')}")
	nid = (res.get("node") or {}).get("id")
	check("Drive file uploaded", ok and nid, res)
	state.update(asset=aid, asset_sha256=hashlib.sha256(photo).hexdigest(), node=nid, node_sha256=hashlib.sha256(doc).hexdigest(), folder=fol.get("id"))


def verify(c, state):
	st, info = c.api("GET", f"/lens/assets/{state['asset']}")
	check("Lens photo still listed", st == 200 and not info.get("trashed"), (st, info))
	st, link = c.api("POST", f"/lens/assets/{state['asset']}/download", {})
	st2, _, body = c.req("GET", absolute(link.get("url", ""))) if st == 200 else (st, None, b"")
	check("Lens original downloads byte for byte", st2 == 200 and hashlib.sha256(body).hexdigest() == state["asset_sha256"], (st, st2, len(body)))
	thumb = info.get("thumb") or (info.get("urls") or {}).get("thumb")
	st3, h, _ = c.req("GET", absolute(thumb)) if thumb else (0, {}, b"")
	check("Lens thumbnail served", st3 == 200 and (h.get("Content-Type") or "").startswith("image/"), st3)
	st, dl = c.api("POST", f"/drive/nodes/{state['node']}/download", {"attachment": True})
	st2, _, body = c.req("GET", absolute(dl.get("url", ""))) if st == 200 else (st, None, b"")
	check("Drive file downloads byte for byte", st2 == 200 and hashlib.sha256(body).hexdigest() == state["node_sha256"], (st, st2))


def main():
	mode, accounts, path = sys.argv[1:4]
	email, pw = read_accounts(accounts)[1][:2]
	c = Client()
	if not check("user signs in", c.login(email, pw) == 200):
		sys.exit(1)
	if mode == "seed":
		state = {}
		seed(c, state)
		json.dump(state, open(path, "w"))
	else:
		verify(c, json.load(open(path)))
	sys.exit(1 if failures else 0)


main()
