"""Where a video comes from (D-217): Instagram, WhatsApp, the camera, another application or a download.

Two questions are kept apart, because an Instagram video can arrive through WhatsApp:
- `origin`: the platform or camera the content comes from;
- `via`: the application or method through which this file arrived.

No single trait decides unless it proves something (a camera's own tags, a platform's id, the phone's own app album).
Every piece of evidence gives a probability; independent ones add up, contradictions lower the result, and what stays
under PROBABLE is said to be unknown. Being vertical, short or 720 pixels wide is never evidence of a platform.

Evidence, all local:
- the phone's app albums, file names, embedded tags and container marks (as before);
- how the file was written (`look`, media worker contract 14): applications write files in their own way even when they
  remove every tag. WhatsApp's two ways were measured on named WhatsApp files; others are learned (below);
- text on three frames, the last one just before the end, where applications add their logo and the author's name;
- the person's own answers: a video written like, showing the same account as, or copying one they identified.

A person's answer always wins and is never replaced. What is learned stays in the account it comes from: account names
seen on screen are kept only as salted digests, and the text itself is not kept."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections import Counter, defaultdict

import frappe
from frappe.utils import add_to_date, cint, flt, now_datetime

TABLE = "cloudy_lens_source"
RULES = 1  # recorded with each result; raising it never evaluates anything by itself
CONFIRMED, HIGH, PROBABLE = 0.965, 0.9, 0.65
LEVELS = ("confirmed", "high", "probable", "unknown")
ORIGINS = ("instagram", "tiktok", "facebook", "youtube", "snapchat", "social", "camera", "download")
VIAS = ("whatsapp", "instagram", "telegram", "tiktok", "facebook", "snapchat", "camera", "download")
CHOICES = ("instagram", "whatsapp", "tiktok", "facebook", "youtube", "snapchat", "social", "camera", "download", "unknown")  # fmt: skip
ALBUM_OF = {
	"instagram": "v_instagram",
	"tiktok": "v_tiktok",
	"facebook": "v_facebook",
	"youtube": "v_youtube",
	"snapchat": "v_snapchat",
	"social": "v_social",
	"camera": "v_personal",
	"download": "v_downloaded",
}
ORIGIN_OF = {v: k for k, v in ALBUM_OF.items()}
CATEGORIES = (*ORIGIN_OF, "whatsapp", "v_review")  # the albums this module decides about, for videos
PLATFORMS = ("instagram", "tiktok", "facebook", "youtube", "snapchat")
FRAMES = 3
LOOK_HOURS = 6  # a look that did not come back by then: judged without it
PICTURE_MINUTES = 50  # the worker removes the frames after an hour
MAX_TRIES = 3
LEARN_FROM = 3  # answers needed before a way of writing files says anything
LEARNED_MAX = (
	0.89  # and it never says more than "probable" by itself: other applications may write files the same way
)

# File names given by the application itself or by a download service.
NAMES = {
	"instagram": re.compile(
		r"instagram|^insta|snapinsta|saveinsta|sssinsta|igram|instasave|instadown|saveig|snapins|reelsav|fastdl",
		re.I,
	),
	"tiktok": re.compile(r"tiktok|snaptik|ssstik|musicaldown", re.I),
	"facebook": re.compile(r"^FB_VID_\d+|^received_\d{9,}|facebook|messenger|fdown", re.I),
	"youtube": re.compile(r"youtube|y2mate|savefrom|yt1s", re.I),
	"snapchat": re.compile(r"snapchat", re.I),
}
META_CDN = re.compile(
	r"^\d+_\d+_\d+_[no]\.mp4$|^AQ[A-Za-z0-9_-]{24,}\.mp4$"
)  # Instagram and Facebook share it
WHATSAPP_NAME = re.compile(r"^VID-\d{8}-WA\d+|^VIDEO-\d{4}-\d\d-\d\d-\d\d-\d\d-\d\d|whatsapp", re.I)
TELEGRAM_NAME = re.compile(r"^video_\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d|telegram", re.I)
# Names cameras give. iOS calls every video it saves IMG_1234, whatever its source: not in this list.
CAMERA_NAME = re.compile(
	r"^(CIMG|MOV|MVI_|DSC|P\d{7}|VID_\d{8}|DJI_|PICT)|^\d{8}_\d{6}(_\d+)?\.(mp4|3gp)$"
	r"|^\d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d\.(mov|3gp|mp4)$|^VIDEO\d{4}\.3gp$|^فيديو",
	re.I,
)
SERVICE_NAME = re.compile(
	r"snap(insta|tik|ins)|save(insta|ig|from)|sss(insta|tik)|igram|fastdl|y2mate|yt1s|fdown", re.I
)
# Names on screen. The text reader takes Instagram's written logo for "lnstagram" or "Jnstagram" at times.
WORDS = {
	"instagram": re.compile(r"(?<![a-z])[il1j|]?nst[ao]gr[ao][mn](?![a-z])", re.I),
	"tiktok": re.compile(r"\btik ?tok\b", re.I),
	"facebook": re.compile(r"\bfacebook\b", re.I),
	"youtube": re.compile(r"\byoutube\b", re.I),
	"snapchat": re.compile(r"\bsnapchat\b", re.I),
	"whatsapp": re.compile(r"\bwhats ?app\b", re.I),
}
ACCOUNT = re.compile(r"(?:^|\s)@([a-z0-9._]{3,30})\b", re.I)
LEGACY = {"video/x-msvideo", "video/mpeg", "video/x-ms-wmv", "video/3gpp"}

LOOK_TEXT = ("brands", "handler", "encoder", "video", "audio", "marks")
LOOK_NUMBERS = ("width", "height", "rate", "video_bit_rate", "audio_bit_rate")


# --- judgement (no database: tests and the comparison use it as it is) ---------------------------------------------


def clean_look(raw) -> dict | None:
	"""The worker's answer, bounded to known values."""
	if not isinstance(raw, dict):
		return None
	out = {k: re.sub(r"[^A-Za-z0-9 ._,-]", "", str(raw.get(k) or ""))[:60] for k in LOOK_TEXT}
	out.update({k: round(max(0.0, flt(raw.get(k))), 2) for k in LOOK_NUMBERS})
	out["dated"] = bool(raw.get("dated"))
	return out


def read_text(lines: list[str], salt: str) -> dict:
	"""What one frame's text says: platform names and accounts (digests). The text is not kept."""
	text = "\n".join(lines)
	return {
		"apps": sorted(app for app, rx in WORDS.items() if rx.search(text)),
		"accounts": sorted({_digest(a, salt) for a in ACCOUNT.findall(text)})[:6],
	}


def _digest(account: str, salt: str) -> str:
	return hmac.new(salt.encode(), account.lower().strip(".").encode(), hashlib.sha256).hexdigest()[:20]


def writing_keys(look: dict | None) -> list[str]:
	"""How the file was written, precise first (with the picture's short side), then without sizes."""
	if not look or not look.get("brands"):
		return []
	way = "|".join([*(str(look.get(k) or "") for k in ("brands", "handler", "encoder", "video", "audio")), "1" if look.get("dated") else "0"])  # fmt: skip
	side = int(min(look.get("width") or 0, look.get("height") or 0))
	return [f"{way}|{side}", way]


def whatsapp_writing(look: dict | None) -> float:
	"""Two ways of writing seen in files WhatsApp itself named, and in no camera file nor any with a platform's id
	(measured on 8,573 videos, LENS-VIDEO-SOURCES.md)."""
	if not look:
		return 0.0
	codec, long_side = look.get("video") or "", max(look.get("width") or 0, look.get("height") or 0)
	if look.get("brands") == "mp42.0.mp42isom" and not look.get("handler") and not look.get("dated"):
		return 0.93 if codec.startswith("h264") else 0.0
	if look.get("brands") == "mp42.1.isommp41mp42" and codec == "h264 Baseline" and long_side <= 864:
		return 0.9
	return 0.0


class Learned:
	"""What a person's answers say in one account. Files proven by a tag are left out on purpose: TikTok leaves its id in
	a file and Instagram does not, so counting them would call every other download of that kind TikTok."""

	def __init__(self):
		self.ways: dict[str, Counter] = defaultdict(Counter)
		self.ways_via: dict[str, Counter] = defaultdict(Counter)
		self.accounts: dict[str, Counter] = defaultdict(Counter)
		self.copies: dict[str, Counter] = defaultdict(Counter)

	def add(
		self, origin: str | None, via: str | None, look: dict | None, accounts=(), group: str | None = None
	) -> None:
		for key in writing_keys(look):
			self.ways[key][origin or "other"] += 1
			self.ways_via[key][via or "other"] += 1
		if origin:
			for a in accounts:
				self.accounts[a][origin] += 1
			if group:
				self.copies[group][origin] += 1

	@staticmethod
	def _share(counts: Counter) -> tuple[str | None, float]:
		total = sum(counts.values())
		if total < LEARN_FROM:
			return None, 0.0
		best, n = counts.most_common(1)[0]
		return (None, 0.0) if best == "other" else (best, min(LEARNED_MAX, (n + 0.5) / (total + 2)))

	def writing(self, look: dict | None, table: dict) -> tuple[str | None, float]:
		for key in writing_keys(look):
			if sum(table[key].values() if key in table else ()) >= LEARN_FROM:
				return self._share(table[key])  # the precise way when there are enough examples of it
		return None, 0.0


def judge(f: dict, learned: Learned | None = None) -> dict:
	"""One video. `f`: name, folder, content_type, marks, camera, app_albums, look, frames [{apps, accounts}] in order
	(the poster first), vertical, group, not_origins, label (a person's answer)."""
	learned = learned or Learned()
	look = f.get("look")
	name, folder = f.get("name") or "", f.get("folder") or ""
	marks = set(f.get("marks") or ()) | set(filter(None, str((look or {}).get("marks") or "").split(",")))
	albums = set(f.get("app_albums") or ())
	frames = f.get("frames") or []
	accounts = {a for fr in frames for a in fr["accounts"]}
	why: list[str] = []
	origin: dict[str, float] = defaultdict(float)
	via: dict[str, float] = defaultdict(float)

	def add(table, key, p, reason):
		table[key] = 1 - (1 - table[key]) * (1 - p)
		if reason not in why:
			why.append(reason)

	# Cameras.
	camera = bool(f.get("camera")) or bool(marks & {"apple_cam", "android_cam", "dji"})
	if camera:
		add(origin, "camera", 0.97, "camera_tags")
	elif "gps" in marks:
		add(origin, "camera", 0.9, "place")
	elif f.get("content_type") in LEGACY:
		add(origin, "camera", 0.9, "camera_format")
	# The platform's own marks, the phone's app albums, names.
	for mark, key in (
		("tiktok_id", "tiktok"),
		("youtube", "youtube"),
		("snap", "snapchat"),
		("instagram", "instagram"),
	):
		if mark in marks:
			add(origin, key, 0.97, "file_mark")
	if "whatsapp" in marks:
		add(via, "whatsapp", 0.97, "file_mark")
	if "bytedance" in marks:
		add(origin, "social", 0.8, "editor_mark")
	for app in PLATFORMS:
		if app in albums or (app == "facebook" and "messenger" in albums):
			add(origin, app, 0.97, "phone_album")
			add(via, app, 0.97, "phone_album")
		if NAMES[app].search(name) or NAMES[app].search(folder):
			add(origin, app, 0.92, "file_name")
	if META_CDN.search(name):
		add(origin, "instagram", 0.7, "network_name")
	if albums & {"threads", "x", "capcut", "pinterest"}:
		add(origin, "social", 0.8, "phone_album")
	for app, rx in (("whatsapp", WHATSAPP_NAME), ("telegram", TELEGRAM_NAME)):
		if app in albums:
			add(via, app, 0.97, "phone_album")
		if rx.search(name) or rx.search(folder):
			add(via, app, 0.97, "file_name")
	# How the file was written.
	if (p := whatsapp_writing(look)) and not camera:
		add(via, "whatsapp", p, "written_by_whatsapp")
	if SERVICE_NAME.search(name):
		add(via, "download", 0.95, "file_name")
	# Text on the frames. A name next to an account, or on the closing card, is the application's own signature; a name
	# alone can be somebody talking about it.
	last = len(frames) - 1
	for app in PLATFORMS:
		seen = [i for i, fr in enumerate(frames) if app in fr["apps"]]
		if not seen:
			continue
		signed = [i for i in seen if frames[i]["accounts"] or (i == last and last > 0)]
		add(origin, app, 0.93 if signed else 0.7, "logo_on_screen" if signed else "name_on_screen")
		if len(seen) > 1:
			add(origin, app, 0.5, "logo_on_screen" if signed else "name_on_screen")
		if (
			signed and app == "instagram" and "whatsapp" not in via
		):  # else it came through WhatsApp, with the card on it
			add(via, "instagram", 0.75, "logo_on_screen")
	if accounts and f.get("vertical") and not camera:
		add(origin, "social", 0.7, "account_on_screen")
	# What the person's answers say about files like this one.
	key, p = learned.writing(look, learned.ways)
	if key and not camera:
		add(origin, key, p, "written_like_yours")
	key, p = learned.writing(look, learned.ways_via)
	if key and not camera:
		add(via, key, p, "written_like_yours")
	same = Counter()
	for a in accounts:
		same.update(learned.accounts.get(a) or {})
	if same:
		best, n = same.most_common(1)[0]
		add(origin, best, 0.85 * n / sum(same.values()), "same_account")
	if f.get("group") and (copies := learned.copies.get(f["group"])):
		best, n = copies.most_common(1)[0]
		add(
			origin, best, 0.9 * n / sum(copies.values()), "copy_of_yours"
		)  # the same content, not the same arrival
	# Weak: only when nothing better is known.
	if not origin and CAMERA_NAME.search(name):
		add(origin, "camera", 0.7, "camera_name")
	if marks & {"lavf", "streaming"} and not camera:
		add(origin, "download", 0.8, "written_by_downloader")
		add(via, "download", 0.7, "written_by_downloader")
	elif via.get("download"):
		add(origin, "download", 0.8, "file_name")

	for no in f.get("not_origins") or ():  # taken out of that album by the person
		origin.pop(no, None)
		if no == "whatsapp":
			via.pop(no, None)
	out = {"by": "auto", "why": why, "look": bool(look)}
	out["origin"], out["score"] = _best(origin)
	out["via"], out["via_score"] = _best(via)
	out["level"] = _level(max(out["score"], out["via_score"] if out["via"] == "whatsapp" else 0))
	if label := f.get("label"):
		out.update(by="person", level="confirmed", score=1.0, why=["your_answer"])
		out["origin"] = label if label in ORIGINS else None
		if label == "whatsapp":
			out["via"], out["via_score"] = "whatsapp", 1.0
		elif label == "unknown":
			out["via"], out["via_score"], out["level"] = None, 0.0, "unknown"
	out["categories"] = categories(out)
	return out


# "Social media" and "a download" say less than a platform: they give way to one and never contradict it.
VAGUE = {"social", "download"}
RIVAL = 0.85  # what contradicts another strong sign


def _best(table: dict[str, float]) -> tuple[str | None, float]:
	exact = {k: v for k, v in table.items() if k not in VAGUE}
	pool = exact if exact and max(exact.values()) >= PROBABLE else table
	if not pool:
		return None, 0.0
	ranked = sorted(pool.items(), key=lambda kv: (-kv[1], kv[0] in VAGUE, kv[0]))
	best, p = ranked[0]
	if best == "download" and table.get("social", 0) >= PROBABLE:
		best, p = "social", table["social"]
	rival = max((v for k, v in exact.items() if k != best), default=0.0)
	if (
		rival >= RIVAL or p - rival < 0.15
	):  # a name merely mentioned on screen does not weaken a platform's own mark
		p *= 1 - 0.6 * rival
	p = round(p, 3)
	return (best, p) if p >= PROBABLE else (None, p)


def _level(p: float) -> str:
	return (
		"confirmed" if p >= CONFIRMED else "high" if p >= HIGH else "probable" if p >= PROBABLE else "unknown"
	)


def categories(v: dict) -> list[str]:
	"""The intelligent albums of a result: the content's origin, and WhatsApp when the file came through it."""
	if v["by"] == "person" and v["level"] == "unknown":
		return []
	out = []
	if v["origin"] and not (v["origin"] == "download" and v["via"] == "whatsapp"):
		out.append(ALBUM_OF[v["origin"]])
	if v["via"] == "whatsapp":
		out.append("whatsapp")
	return out or ["v_review"]


# --- tables --------------------------------------------------------------------------------------------------------


def ensure_tables() -> None:
	ascii_id = "character set ascii collate ascii_general_ci"
	frappe.db.sql_ddl(
		f"""create table if not exists `{TABLE}` (
			asset varchar(140) {ascii_id} not null primary key,
			user varchar(140) not null,
			label varchar(16) {ascii_id} null,
			labelled_at datetime(6) null,
			origin varchar(16) {ascii_id} null,
			via varchar(16) {ascii_id} null,
			level varchar(16) {ascii_id} null,
			score float not null default 0,
			why varchar(500) {ascii_id} null,
			rules int not null default 0,
			judged_at datetime(6) null,
			look text null,
			frames text {ascii_id} null,
			look_state varchar(16) {ascii_id} null,
			look_job char(36) {ascii_id} null,
			look_pages text {ascii_id} null,
			look_at datetime(6) null,
			leased_until datetime(6) null,
			key user (user, level),
			key state (look_state, look_at)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)


def forget_assets(assets: list[str]) -> None:
	if assets:
		from cloudy_core.storage import doctext

		for a in frappe.db.sql_list(
			f"select asset from `{TABLE}` where asset in %s and look_state = 'asked'", (tuple(assets),)
		):
			doctext.withdraw("lens", a)
		frappe.db.sql(f"delete from `{TABLE}` where asset in %s", (tuple(assets),))


def forget_user(user: str) -> None:
	frappe.db.sql(f"delete from `{TABLE}` where user = %s", user)


# --- looking at a file ---------------------------------------------------------------------------------------------


def ask(user: str, assets: list[str]) -> int:
	"""Have the worker look at these videos (each once: the answer is kept). Returns how many were asked."""
	from cloudy_core.storage import doctext

	if not assets:
		return 0
	rows = frappe.db.sql(
		f"""select a.name, m.object_key from `tabLens Asset` a join `tabCloudy Media Item` m on m.name = a.`blob`
		left join `{TABLE}` s on s.asset = a.name
		where a.name in %s and a.owner_user = %s and a.kind = 'video' and m.state = 'ready' and s.look_state is null""",
		(tuple(assets), user),
		as_dict=True,
	)
	for r in rows:
		frappe.db.sql(
			f"""insert into `{TABLE}` (asset, user, look_state, look_at) values (%s, %s, 'asked', %s)
			on duplicate key update look_state = 'asked', look_at = values(look_at)""",
			(r.name, user, now_datetime()),
		)
		doctext.request("lens", r.name, user, r.object_key, "looks")
	return len(rows)


def on_looks(app: str, subject: str, owner: str, result: dict | None) -> None:
	"""Core hook: the worker looked at a video."""
	if app != "lens":
		return
	from cloudy_lens import ocr

	look = clean_look((result or {}).get("look"))
	pages = cint((result or {}).get("rendered"))
	reading = ocr.settings()
	if look and pages and reading["enabled"]:
		frappe.db.sql(
			f"""update `{TABLE}` set look = %s, look_state = 'reading', look_job = %s, look_pages = %s, look_at = %s,
			leased_until = null where asset = %s and look_state = 'asked'""",
			(json.dumps(look), result["job"], json.dumps({str(i + 1): 0 for i in range(min(pages, FRAMES))}), now_datetime(), subject),
		)  # fmt: skip
		return
	frappe.db.sql(
		f"update `{TABLE}` set look = %s, look_state = %s where asset = %s and look_state = 'asked'",
		(json.dumps(look) if look else None, "ready" if look else "failed", subject),
	)
	_looked(owner)


def ocr_claim(limit: int = FRAMES) -> list[dict]:
	"""The frames of one video for the text reader, behind all its other work."""
	now = now_datetime()
	expire(now)
	row = frappe.db.sql(
		f"""select s.asset, s.look_job, s.look_pages, m.object_key from `{TABLE}` s
		join `tabLens Asset` a on a.name = s.asset join `tabCloudy Media Item` m on m.name = a.`blob`
		where s.look_state = 'reading' and (s.leased_until is null or s.leased_until < %s)
		order by s.look_at limit 1 for update skip locked""",
		now,
		as_dict=True,
	)
	if not row:
		return []
	r, jobs = row[0], []
	pages = json.loads(r.look_pages)
	for page, tries in pages.items():
		if isinstance(tries, int) and len(jobs) < limit:
			pages[page] = tries + 1
			jobs.append(
				{
					"asset": f"look:{r.asset}:{page}",
					"key": r.object_key,
					"task": "ocr",
					"contract": 3,
					"image": f".scanpages/{r.look_job}/page-{page}.png",
				}
			)
	frappe.db.sql(
		f"update `{TABLE}` set look_pages = %s, leased_until = %s where asset = %s",
		(json.dumps(pages), add_to_date(now, minutes=5), r.asset),
	)
	return jobs


def ocr_report(item: dict) -> bool:
	_, asset, page = str(item["asset"]).split(":")
	row = frappe.db.sql(
		f"select user, look_pages from `{TABLE}` where asset = %s and look_state = 'reading' for update",
		asset,
		as_dict=True,
	)
	if not row:
		return False
	pages = json.loads(row[0].look_pages)
	if not isinstance(pages.get(page), int):
		return False
	if isinstance(item.get("lines"), list) and not item.get("error"):
		pages[page] = read_text([str(x.get("text") or "")[:500] for x in item["lines"][:200] if isinstance(x, dict)], _salt(row[0].user))  # fmt: skip
	elif item.get("permanent") or pages[page] >= MAX_TRIES:
		pages[page] = {"apps": [], "accounts": []}
	done = not any(isinstance(v, int) for v in pages.values())
	if done:
		frappe.db.sql(
			f"""update `{TABLE}` set look_state = 'ready', frames = %s, look_pages = null, look_job = null,
			leased_until = null where asset = %s""",
			(json.dumps([pages[k] for k in sorted(pages)]), asset),
		)
		_looked(row[0].user)
	else:
		waiting = (
			"leased_until" if any(isinstance(v, int) and k != page for k, v in pages.items()) else "null"
		)
		frappe.db.sql(
			f"update `{TABLE}` set look_pages = %s, leased_until = {waiting} where asset = %s",
			(json.dumps(pages), asset),
		)
	return True


def _salt(user: str) -> str:
	from frappe.utils.password import get_encryption_key

	return f"{get_encryption_key()}:lens-sources:{user}"


def expire(now=None) -> int:
	"""Looks that never came back, and frames the worker has removed meanwhile: judged with what there is."""
	now = now or now_datetime()
	gone = frappe.db.sql(
		f"""select asset, user, look from `{TABLE}` where (look_state = 'reading' and look_at < %s)
		or (look_state = 'asked' and look_at < %s) limit 200""",
		(add_to_date(now, minutes=-PICTURE_MINUTES), add_to_date(now, hours=-LOOK_HOURS)),
		as_dict=True,
	)
	for r in gone:
		frappe.db.sql(
			f"""update `{TABLE}` set look_state = %s, look_pages = null, look_job = null, leased_until = null
			where asset = %s""",
			("ready" if r.look else "failed", r.asset),
		)
	for user in {r.user for r in gone}:
		_looked(user)
	return len(gone)


def _looked(user: str) -> None:
	from cloudy_lens import organize, recheck

	organize.on_evidence_changed(user, [])
	recheck.kick(user)


# --- facts and results ---------------------------------------------------------------------------------------------


def stored(assets: list[str]) -> dict[str, dict]:
	if not assets:
		return {}
	rows = frappe.db.sql(f"select * from `{TABLE}` where asset in %s", (tuple(assets),), as_dict=True)
	return {r.asset: r for r in rows}


def looked(row) -> bool:
	return bool(row) and row.look_state in ("ready", "failed")


def album_answers(user: str, assets: list[str] | None = None) -> tuple[dict[str, str], dict[str, set[str]]]:
	"""Answers given in the albums themselves: a video the person put into an intelligent source album is one of that
	source; one they took out of it is not. (`organize` keeps a list of what it added itself.)"""
	from cloudy_lens import organize

	albums = dict(
		frappe.db.sql(
			f"select album, cat from `{organize.ALBUMS}` where user = %s and gone = 0 and cat in %s",
			(user, (*ORIGIN_OF, "whatsapp")),
		)
	)
	if not albums:
		return {}, {}
	only = "and x.asset in %(assets)s" if assets else ""
	params = {"albums": tuple(albums), "assets": tuple(assets or ("",))}
	put = frappe.db.sql(
		f"""select x.asset, x.album from `tabLens Album Item` x join `tabLens Asset` a on a.name = x.asset
		left join `{organize.PAIRS}` p on p.album = x.album and p.asset = x.asset
		where x.album in %(albums)s and p.asset is null and a.kind = 'video' {only}""",
		params,
	)
	out = frappe.db.sql(
		f"""select x.asset, x.album from `{organize.PAIRS}` x
		left join `tabLens Album Item` i on i.album = x.album and i.asset = x.asset
		where x.album in %(albums)s and i.name is null {only}""",
		params,
	)
	yes: dict[str, set] = defaultdict(set)
	for asset, album in put:
		yes[asset].add(ORIGIN_OF.get(albums[album], albums[album]))
	no: dict[str, set] = defaultdict(set)
	for asset, album in out:
		no[asset].add(ORIGIN_OF.get(albums[album], albums[album]))
	answers = {}
	for asset, found in yes.items():
		exact = (
			found - {"whatsapp"} or found
		)  # in WhatsApp and Instagram: Instagram, which came through WhatsApp
		if len(exact) == 1:
			answers[asset] = next(iter(exact))
	return answers, no


def learn(user: str) -> Learned:
	"""The account's answers, given in the details of a video or in the albums."""
	out = Learned()
	answers, _ = album_answers(user)
	rows = frappe.db.sql(
		f"""select s.asset, s.label, s.origin, s.via, s.level, s.look, s.frames, a.dup_group from `{TABLE}` s
		join `tabLens Asset` a on a.name = s.asset
		where s.user = %s and s.look is not null and (s.label is not null or s.asset in %s)
		order by coalesce(s.labelled_at, s.judged_at) desc limit 5000""",
		(user, tuple(answers) or ("",)),
		as_dict=True,
	)
	for r in rows:
		label = r.label or answers.get(r.asset)
		if not label or label == "unknown":
			continue
		origin, via = (None, "whatsapp") if label == "whatsapp" else (label, r.via)
		accounts = {a for fr in json.loads(r.frames or "[]") for a in fr["accounts"]}
		out.add(origin, via, json.loads(r.look), accounts, r.dup_group)
	return out


def frames_of(poster_text: str, row, salt: str) -> list[dict]:
	"""The poster's text (read for search anyway), then the frames in order."""
	first = [read_text([poster_text], salt)] if poster_text else []
	return first + (json.loads(row.frames) if row and row.frames else [])


def facts(r: dict, row, answers: dict, removed: dict, salt: str) -> dict:
	"""judge()'s input from an item of organize._facts and its stored look."""
	w, h = (
		cint(r["width"]) or cint(r["tags"].get("video_width")),
		cint(r["height"]) or cint(r["tags"].get("video_height")),
	)
	soft = f"{r['tags'].get('software') or ''} {r['tags'].get('creator_tool') or ''}"
	marks = set(filter(None, str(r["tags"].get("video_marks") or "").split(",")))
	if "TEEditor" in soft:
		marks.add("bytedance")
	return {
		"name": r["filename"],
		"folder": r["folder"],
		"content_type": r["content_type"],
		"camera": bool(r["camera_make"] or r["tags"].get("make")),
		"marks": marks,
		"app_albums": r["origin"].get("app_albums") or (),
		"look": json.loads(row.look) if row and row.look else None,
		"frames": frames_of(r["ocr"] or "", row, salt),
		"vertical": h > 0 and 1.2 <= h / max(w, 1) <= 2.4,
		"group": r["dup_group"],
		"label": (row.label if row else None) or answers.get(r["name"]),
		"not_origins": removed.get(r["name"]) or (),
	}


def judge_all(user: str, rows: list[dict]) -> dict[str, dict]:
	"""Results of these videos (items of organize._facts); nothing is written."""
	if not rows:
		return {}
	names = [r["name"] for r in rows]
	have, learned, salt = stored(names), learn(user), _salt(user)
	answers, removed = album_answers(user, names)
	return {r["name"]: judge(facts(r, have.get(r["name"]), answers, removed, salt), learned) for r in rows}


def save(user: str, results: dict[str, dict]) -> None:
	now = now_datetime()
	for asset, v in results.items():
		frappe.db.sql(
			f"""insert into `{TABLE}` (asset, user, origin, via, level, score, why, rules, judged_at)
			values (%s, %s, %s, %s, %s, %s, %s, %s, %s) on duplicate key update origin = values(origin),
				via = values(via), level = values(level), score = values(score), why = values(why),
				rules = values(rules), judged_at = values(judged_at)""",
			(
				asset,
				user,
				v["origin"],
				v["via"],
				v["level"],
				v["score"],
				",".join(v["why"])[:500],
				RULES,
				now,
			),
		)


# --- a person's answer ---------------------------------------------------------------------------------------------


def answer(user: str, assets: list[str], choice: str | None) -> dict:
	"""The person says where these videos come from (None: automatic again). Albums follow at once; the files, manual
	albums and everything else stay as they are."""
	from cloudy_core.api.router import ApiError

	from cloudy_lens import organize

	ids = list(dict.fromkeys(assets))
	mine = frappe.db.sql_list(
		"""select name from `tabLens Asset` where name in %s and owner_user = %s and kind = 'video' and trashed = 0
		and hidden = 0 and locked = 0""",
		(tuple(ids) or ("",), user),
	)
	if len(mine) != len(ids):
		raise ApiError(404, "not_found", "Not found")
	now = now_datetime()
	for a in ids:
		frappe.db.sql(
			f"""insert into `{TABLE}` (asset, user, label, labelled_at) values (%s, %s, %s, %s)
			on duplicate key update label = values(label), labelled_at = values(labelled_at)""",
			(a, user, choice, now if choice else None),
		)
	ask(user, ids)  # how these files are written is what later ones are compared with
	results = judge_all(user, organize._facts(ids))
	save(user, results)
	organize.place_videos(user, results, answered=bool(choice))
	return {"changed": len(ids), "sources": {a: view(v) for a, v in results.items()}}


def view(v: dict) -> dict:
	return {"origin": v["origin"], "via": v["via"], "level": v["level"], "by": v["by"], "why": v["why"]}


def view_of(asset: str) -> dict | None:
	"""For the details of the owner's own video; None when it was never judged."""
	row = frappe.db.sql(
		f"select label, origin, via, level, why from `{TABLE}` where asset = %s and level is not null",
		asset,
		as_dict=True,
	)
	if not row:
		return None
	r = row[0]
	return {
		"origin": r.origin,
		"via": r.via,
		"level": r.level,
		"by": "person" if r.label or r.why == "your_answer" else "auto",
		"why": [x for x in (r.why or "").split(",") if x],
	}
