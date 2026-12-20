"""Library organisation (D-175 part 4): system albums for messaging and social apps, screenshots, screen
recordings, documents, memes, downloads, look-alikes and videos, kept current in the background.

Backend port of the classifier validated on Production in December 2026 (an external cron job), with the
device's evidence first (`Lens Asset.origin`: PhotoKit subtypes and app albums), then container marks of
videos (media contract 9), names, embedded tags, picture size, text read in the picture (OCR) and smart
search (SigLIP 2 zero-shot over a prompt bank). Everything runs locally.

Owner decisions win, exactly as before:
- items are only ADDED, through the album services; the one removal is an item the classifier added itself to
  a review album, once it is classified with confidence;
- a pair the classifier added and the owner removed is never added again (`cloudy_lens_organize_pair`);
- an album the owner deleted is never recreated; renamed albums are followed by id;
- the external tool's ledger is imported (`import_ledger`), so nothing the owner changed is redone.

Incremental: a fingerprint per item of everything the rules read; a run evaluates only items that are new or
whose fingerprint changed (metadata read, OCR finished, device evidence arrived). Off by default; the owner
turns it on in Lens settings."""

import json
import re
from collections import defaultdict

import frappe
from cloudy_core.api.router import ApiError
from cloudy_core.apps import when_enabled
from frappe.utils import cint, now_datetime

RULES = 1  # raise when a rule changes: every item is evaluated again
BATCH = 2000
RUN_BUDGET = 6000  # items evaluated per job; the next job continues
STATE = "cloudy_lens_organize"
ALBUMS = "cloudy_lens_organize_album"
PAIRS = "cloudy_lens_organize_pair"
SEEN = "cloudy_lens_organize_seen"

# key -> titles at creation (en, fr, ar); albums are followed by id afterwards, so renames stay.
TITLES = {
	"whatsapp": ("WhatsApp", "WhatsApp", "واتساب"),
	"instagram": ("Instagram", "Instagram", "إنستغرام"),
	"facebook": ("Facebook", "Facebook", "فيسبوك"),
	"snapchat": ("Snapchat", "Snapchat", "سناب شات"),
	"tiktok": ("TikTok", "TikTok", "تيك توك"),
	"telegram": ("Telegram", "Telegram", "تيليغرام"),
	"screenshot": ("Screenshots", "Captures d’écran", "لقطات الشاشة"),  # noqa: RUF001 (French typographic apostrophe)
	"screenrec": ("Screen Recordings", "Enregistrements d’écran", "تسجيلات الشاشة"),  # noqa: RUF001 (French typographic apostrophe)
	"documents": ("Documents", "Documents", "المستندات"),
	"memes": ("Memes", "Mèmes", "الميمز"),
	"greetings": ("Greetings & Forwards", "Vœux et transferts", "التهاني والرسائل المعاد توجيهها"),
	"downloads": ("Downloads", "Téléchargements", "التنزيلات"),
	"nocamera": ("Saved & Received Photos", "Photos enregistrées et reçues", "الصور المحفوظة والمستلمة"),
	"nocamera_v": (
		"Saved & Received Videos",
		"Vidéos enregistrées et reçues",
		"الفيديوهات المحفوظة والمستلمة",
	),
	"short": ("Very Short Videos", "Vidéos très courtes", "فيديوهات قصيرة جدًا"),
	"similar": ("Similar Photos", "Photos similaires", "صور متشابهة"),
	"duplicates": ("Duplicates", "Doublons", "النسخ المكررة"),
	"review": ("To Review", "À vérifier", "للمراجعة"),
	"v_instagram": ("Instagram Reels", "Reels Instagram", "ريلز إنستغرام"),
	"v_tiktok": ("TikTok Videos", "Vidéos TikTok", "فيديوهات تيك توك"),
	"v_facebook": ("Facebook Videos", "Vidéos Facebook", "فيديوهات فيسبوك"),
	"v_youtube": ("YouTube Videos", "Vidéos YouTube", "فيديوهات يوتيوب"),
	"v_snapchat": ("Snapchat Videos", "Vidéos Snapchat", "فيديوهات سناب شات"),
	"v_social": ("Social Media Videos", "Vidéos des réseaux sociaux", "فيديوهات التواصل الاجتماعي"),
	"v_downloaded": ("Downloaded Videos", "Vidéos téléchargées", "فيديوهات منزّلة"),
	"v_personal": ("Personal Videos", "Vidéos personnelles", "فيديوهات شخصية"),
	"v_review": ("Videos to Review", "Vidéos à vérifier", "فيديوهات للمراجعة"),
}
REVIEW = {"review", "v_review"}  # items the classifier is unsure of; taken out once settled
APPS = ("whatsapp", "facebook", "telegram", "snapchat", "instagram", "tiktok")
VIDEO_APPS = {
	"instagram": "v_instagram",
	"tiktok": "v_tiktok",
	"facebook": "v_facebook",
	"snapchat": "v_snapchat",
}
LEGACY_VIDEO = {"video/x-msvideo", "video/mpeg", "video/x-ms-wmv", "video/3gpp"}

# --- smart search prompt banks (SigLIP 2) ---------------------------------------------------------------------
BANK = {
	"documents": [
		"a scanned document",
		"a photo of a printed paper document",
		"a page of printed text",
		"an invoice or a bill",
		"a receipt",
		"an official form filled in",
		"an identity card",
		"a passport page",
		"a certificate or diploma",
		"handwritten notes on paper",
	],
	"memes": [
		"a meme",
		"an internet meme with a caption",
		"a funny picture with text on it",
		"a cartoon meme",
		"a reaction meme image",
	],
	"greetings": [
		"a greeting card image with decorative text",
		"a good morning image with flowers and text",
		"an Islamic greeting image with Arabic calligraphy",
		"a happy birthday greeting image",
		"a religious quote image",
	],
	"screenshot": [
		"a screenshot of a phone screen",
		"a screenshot of an app",
		"a screenshot of a chat conversation",
		"a screenshot of a website",
		"a screenshot of a social media post",
	],
	"other": [
		"a photo of people",
		"a selfie",
		"a group photo of friends",
		"a photo of a child",
		"a family gathering",
		"a wedding",
		"a landscape",
		"a city street",
		"a building",
		"a room interior",
		"a photo of food",
		"a photo of an animal",
		"a car",
		"a beach",
		"a sunset",
		"flowers in a garden",
		"a product photo",
		"a drawing or painting",
		"a poster or advertisement",
		"a video frame",
	],
}
VIDEO_BANK = {
	"social": [
		"a vertical social media video with text captions",
		"a TikTok video with a username watermark",
		"an Instagram reel",
		"a funny viral video clip",
		"a video with subtitles and emoji overlays",
		"a news clip from television",
		"a music video",
		"a cartoon or animation",
		"a video game recording",
	],
	"personal": [
		"a home video of a family",
		"a phone video of children playing",
		"a phone video of friends at a party",
		"a video recorded at a family gathering",
		"a phone video of a trip outdoors",
		"a phone video of a baby",
		"a selfie video",
		"a video of a city street recorded on a phone",
	],
}

# --- rules ----------------------------------------------------------------------------------------------------
SCREENS = {
	(1284, 2778), (1242, 2688), (1170, 2532), (1179, 2556), (1290, 2796), (1206, 2622), (1320, 2868),
	(1125, 2436), (828, 1792), (750, 1334), (1242, 2208), (640, 1136), (1080, 2340), (1080, 2400),
	(1080, 2220), (1440, 2960), (1440, 3040), (720, 1520), (1536, 2048), (1668, 2388), (1640, 2360),
	(2048, 2732), (1620, 2160), (1488, 2266), (1440, 900), (2880, 1800), (2560, 1600), (1280, 800),
}  # fmt: skip
PHONE_SCREENS = {
	(1284, 2778), (1242, 2688), (1170, 2532), (1179, 2556), (1290, 2796), (1125, 2436), (828, 1792), (750, 1334),
}  # fmt: skip
RX = {
	"whatsapp": re.compile(
		r"^(IMG|VID|AUD|PTT|STK|DOC)-\d{8}-WA\d+|^(PHOTO|VIDEO)-\d{4}-\d\d-\d\d-\d\d-\d\d-\d\d|whatsapp", re.I
	),
	"facebook": re.compile(r"^FB_(IMG|VID)_\d+|^received_\d{9,}|facebook|messenger", re.I),
	"telegram": re.compile(r"^(photo|video)_\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d|telegram", re.I),
	"snapchat": re.compile(r"^snapchat-\d+|snapchat", re.I),
	"instagram": re.compile(r"^\d+_\d+_\d+_[no]\.(jpe?g|mp4|webp)$|instagram|^insta", re.I),
	"tiktok": re.compile(r"tiktok|snaptik|ssstik|musicaldown", re.I),
	"youtube": re.compile(r"youtube|y2mate|savefrom", re.I),
	"screenshot": re.compile(
		r"screen ?shot|capture d.?[ée]cran|screen_?capture|^scr_|^screen-|لقطة شاشة", re.I
	),
	"screenrec": re.compile(r"screen ?record|rpreplay|enregistrement|تسجيل الشاشة", re.I),
	"documents": re.compile(r"مستند|camscanner|\bscan|^doc[-_ ]|document|adobe scan|genius scan", re.I),
	"downloads": re.compile(
		r"^(download|images?|unnamed|image\d*|telechargement|téléchargement)(\s*\(\d+\))?\.|^publer-"
		r"|^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.",
		re.I,
	),
}
RX_PERSONAL = re.compile(
	r"^(CIMG|MOV|MVI_|DSC|P\d{7}|VID_\d{8}|DJI_|PICT|IMG_\d{4}\.(MOV|MP4|m4v))|^\d{8}_\d{6}(_\d+)?\.(mp4|3gp)$"
	r"|^\d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d\.(mov|3gp|mp4)$|^VIDEO\d{4}\.3gp$|^فيديو",
	re.I,
)
RX_WA_VIDEO = re.compile(r"^VID-\d{8}-WA\d+|^VIDEO-\d{4}-\d\d-\d\d-\d\d-\d\d-\d\d", re.I)
OCR_APP = {
	"instagram": re.compile(r"\binstagram\b", re.I),
	"snapchat": re.compile(r"\bsnapchat\b", re.I),
	"tiktok": re.compile(r"\btik ?tok\b", re.I),
	"telegram": re.compile(r"\btelegram\b", re.I),
	"facebook": re.compile(r"\bfacebook\b|\bmessenger\b", re.I),
	"whatsapp": re.compile(r"\bwhats ?app\b", re.I),
	"youtube": re.compile(r"\byoutube\b", re.I),
}
OCR_USER = re.compile(r"(^|\s)@[a-z0-9._]{3,30}\b", re.I)  # a username shown on screen (watermarks)
STOCK = re.compile(r"\bvector\b|\bbackground\b|\billustration\b|\bstock\b|celebrates|waves to", re.I)
DECISIVE_MARKS = {"apple_cam", "android_cam", "gps", "dji", "tiktok_id", "youtube", "snap"}


def is_screen(w, h, sizes=SCREENS) -> bool:
	return (w, h) in sizes or (h, w) in sizes


class Decisions:
	"""Confident and uncertain matches per album key, with the reasons (kept for the comparison report)."""

	def __init__(self):
		self.sure = defaultdict(set)
		self.maybe = defaultdict(set)
		self.why = defaultdict(list)

	def put(self, cat: str, name: str, reason: str, confident: bool = True) -> None:
		(self.sure if confident else self.maybe)[cat].add(name)
		self.why[name].append(("+" if confident else "?") + cat + ":" + reason)

	def settle(self) -> None:
		"""Uncertain anywhere and confident nowhere for that key: to review (videos to their own album)."""
		for cat, items in self.maybe.items():
			target = "v_review" if cat.startswith("v_") else "review"
			self.sure[target] |= items - self.sure[cat]


def classify(r: dict, prob: dict, d: Decisions) -> None:
	"""All rules for one item. `r`: the item's facts (see _facts); `prob`: smart search probabilities."""
	t, origin = r["tags"], r["origin"]
	fn, folder = r["filename"] or "", r["folder"] or ""
	soft = str(t.get("software") or "") + " " + str(t.get("creator_tool") or "")
	desc = str(t.get("description") or "")
	cam = bool(r["camera_make"] or t.get("make"))
	w = r["width"] or t.get("video_width") or 0
	h = r["height"] or t.get("video_height") or 0
	ocr = r["ocr"] or ""
	photo, video = r["kind"] == "photo", r["kind"] == "video"
	smart = r["smart"]
	marks = set(filter(None, str(t.get("video_marks") or "").split(",")))
	subtypes = set(origin.get("subtypes") or ())
	app_albums = set(origin.get("app_albums") or ())
	name = r["name"]

	# Device evidence first: the phone's own subtype and app albums are the strongest signal.
	for app in APPS:
		if app in app_albums:
			d.put(app, name, "device-album")
		elif RX[app].search(fn):
			d.put(app, name, "name")
		elif RX[app].search(folder):
			d.put(app, name, "folder")
	if "messenger" in app_albums:
		d.put("facebook", name, "device-album")
	if "TEEditor" in soft or "bytedance" in marks:  # ByteDance editor tag: TikTok saves (also CapCut)
		d.put("tiktok", name, "bytedance-tag")
	elif soft.strip().startswith('{"transType"'):
		d.put("tiktok", name, "transtype-tag", confident=False)

	shot = False
	if "screenshot" in subtypes:
		d.put("screenshot", name, "device-subtype")
		shot = True
	elif desc == "Screenshot" or RX["screenshot"].search(fn):
		d.put("screenshot", name, "tag" if desc == "Screenshot" else "name")
		shot = True
	elif photo and r["content_type"] == "image/png" and not cam and is_screen(w, h):
		d.put("screenshot", name, "png-screen-size")
		shot = True
	elif photo and not cam and is_screen(w, h) and smart:
		if prob.get("screenshot", 0) >= 0.6:
			d.put("screenshot", name, "screen-size+smart")
			shot = True
		else:
			d.put("screenshot", name, "screen-size", confident=False)
	screenrec = False
	if "screen_recording" in subtypes:
		d.put("screenrec", name, "device-subtype")
		screenrec = True
	elif video and not cam and not (marks & {"apple_cam", "android_cam"}):
		if RX["screenrec"].search(fn) or is_screen(w, h):
			d.put("screenrec", name, "screen-size")
			screenrec = True
		elif (w, h) in {(886, 1920), (888, 1920), (1920, 886), (1920, 888)}:
			d.put("screenrec", name, "scaled-screen-size", confident=False)

	if shot and ocr:
		for app, rx in OCR_APP.items():
			if app == "youtube":
				continue
			n = len(rx.findall(ocr))
			if n:
				d.put(app, name, "screenshot-text", confident=n >= 2)

	# Documents: text confirms what the picture suggests.
	if RX["documents"].search(fn) or RX["documents"].search(folder):
		d.put("documents", name, "name")
	elif photo and not shot and smart and r["ocr_done"]:
		pd = prob.get("documents", 0)
		if (pd >= 0.85 and len(ocr) >= 40) or (pd >= 0.45 and len(ocr) >= 200):
			d.put("documents", name, "smart+text")
		elif pd >= 0.85 or (pd >= 0.4 and len(ocr) >= 80):
			d.put("documents", name, "smart-weak", confident=False)

	if photo and not cam and not shot and smart:
		for cat in ("memes", "greetings"):
			p = prob.get(cat, 0)
			if p >= 0.8:
				d.put(cat, name, "smart")
			elif p >= 0.45:
				d.put(cat, name, "smart-weak", confident=False)

	if photo and not cam:
		if RX["downloads"].search(fn):
			d.put("downloads", name, "name")
		elif r["content_type"] in ("image/webp", "image/avif", "image/gif"):
			d.put("downloads", name, "web-format")
		elif len(desc) > 25 and STOCK.search(desc):
			d.put("downloads", name, "stock-caption")

	camera_marks = bool(marks & {"apple_cam", "android_cam", "dji"})
	if not cam and not camera_marks and not shot and not screenrec and not t.get("date_original"):
		if r["content_type"] not in LEGACY_VIDEO and r["content_type"] != "image/bmp":
			d.put("nocamera" if photo else "nocamera_v", name, "no-camera-data")

	if video and r["duration"] and 0 < float(r["duration"]) < 3:
		d.put("short", name, "under-3s")

	if r["dup_group"] and r["dup_state"] == "open":
		d.put("similar" if r["dup_level"] == "similar" else "duplicates", name, r["dup_level"] or "group")

	if video and not screenrec:
		classify_video(r, prob, d, fn, t, marks, cam, app_albums, w, h)


def classify_video(r, prob, d, fn, t, marks, cam, app_albums, w, h) -> None:
	"""Platform, downloaded or personal: container marks, device evidence, names, frame text and smart search."""
	name, ocr = r["name"], r["ocr"] or ""
	dur = float(r["duration"] or 0)
	vertical = h > 0 and 1.6 <= h / max(w, 1) <= 2.2
	cam_tags = cam or bool(marks & {"apple_cam", "android_cam", "dji"})
	personal = cam_tags or "gps" in marks or r["content_type"] in LEGACY_VIDEO  # recorded by a camera
	camera_name = bool(RX_PERSONAL.search(fn))  # weak: iOS names every saved video IMG_1234
	screen = not cam_tags and is_screen(w, h, PHONE_SCREENS)
	sp = prob.get("social", 0.5)
	seen = {app: bool(rx.search(ocr)) for app, rx in OCR_APP.items()}
	found = {
		"tiktok": "tiktok_id" in marks or seen["tiktok"] or RX["tiktok"].search(fn) or "tiktok" in app_albums,
		"instagram": seen["instagram"] or RX["instagram"].search(fn) or "instagram" in app_albums,
		"facebook": seen["facebook"]
		or RX["facebook"].search(fn)
		or bool(app_albums & {"facebook", "messenger"}),
		"youtube": "youtube" in marks or seen["youtube"] or RX["youtube"].search(fn),
		"snapchat": "snap" in marks
		or seen["snapchat"]
		or RX["snapchat"].search(fn)
		or "snapchat" in app_albums,
	}
	platforms = [k for k, v in found.items() if v]
	strong = {
		"tiktok": "tiktok_id" in marks or seen["tiktok"] or "tiktok" in app_albums,
		"youtube": "youtube" in marks or seen["youtube"],
		"snapchat": "snap" in marks or seen["snapchat"] or "snapchat" in app_albums,
		"instagram": seen["instagram"] or "instagram" in app_albums,
		"facebook": seen["facebook"] or bool(app_albums & {"facebook", "messenger"}),
	}
	other_platform = bool(app_albums & {"threads", "x", "capcut"})
	bytedance = "bytedance" in marks or "TEEditor" in str(t.get("software") or "")
	user_mark = bool(OCR_USER.search(ocr))
	downloaded = "lavf" in marks or "streaming" in marks

	def put(cat, conf, why):
		d.put(cat, name, why, confident=conf != "low")

	if personal and not (platforms or other_platform or bytedance or user_mark):
		put("v_personal", "high", "camera-metadata" if cam_tags else "camera-file")
	elif personal:
		put("v_review", "low", "camera+platform-mark")
		d.maybe["v_personal"].add(name)
	elif screen:
		return  # screen recordings have their own album
	elif len(platforms) == 1:
		p = platforms[0]
		put(VIDEO_APPS.get(p, "v_" + p), "high" if strong[p] else "medium", "marks" if strong[p] else "name")
	elif len(platforms) > 1:
		put("v_social", "medium", "several-platform-marks")
	elif other_platform or bytedance:
		put("v_social", "medium", "other-platform" if other_platform else "bytedance-editor")
	elif user_mark and (vertical or sp >= 0.6):
		put("v_social", "medium", "username-on-screen")
	elif camera_name and not downloaded:
		put("v_personal", "medium", "camera-file-name")
	elif camera_name and not re.match(r"IMG_\d{4}\.", fn, re.I):
		d.put("v_personal", name, "camera-name-reencoded", confident=False)
	elif RX_WA_VIDEO.search(fn):
		d.put("v_personal", name, "whatsapp-no-marks", confident=False)  # family video or forward
	elif downloaded and vertical and sp >= 0.6 and 0 < dur <= 180:
		put("v_social", "medium", "streaming+vertical+smart")
	elif downloaded:
		put("v_downloaded", "high", "downloader-encoder")
	elif r["smart"] and sp <= 0.3:
		d.put("v_personal", name, "looks-personal-no-camera-data", confident=False)
	elif r["smart"] and sp >= 0.7:
		d.put("v_social", name, "looks-social", confident=False)


# --- tables ---------------------------------------------------------------------------------------------------


def ensure_tables() -> None:
	ascii_id = "character set ascii collate ascii_general_ci"
	frappe.db.sql(
		f"""create table if not exists `{STATE}` (
			user varchar(140) not null primary key,
			enabled tinyint not null default 0,
			rules int not null default 0,
			run_at datetime(6) null,
			stats text null
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	frappe.db.sql(
		f"""create table if not exists `{ALBUMS}` (
			user varchar(140) not null,
			cat varchar(32) {ascii_id} not null,
			album varchar(140) {ascii_id} not null,
			gone tinyint not null default 0,
			primary key (user, cat),
			key album (album)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)
	frappe.db.sql(
		f"""create table if not exists `{PAIRS}` (
			album varchar(140) {ascii_id} not null,
			asset varchar(140) {ascii_id} not null,
			primary key (album, asset),
			key asset (asset)
		) engine=InnoDB"""
	)
	frappe.db.sql(
		f"""create table if not exists `{SEEN}` (
			asset varchar(140) {ascii_id} not null primary key,
			user varchar(140) not null,
			fp char(40) {ascii_id} not null,
			key user (user)
		) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci"""
	)


# --- settings -------------------------------------------------------------------------------------------------


def status(user: str) -> dict:
	row = frappe.db.sql(f"select enabled, run_at, stats from `{STATE}` where user = %s", user, as_dict=True)
	row = row[0] if row else frappe._dict(enabled=0, run_at=None, stats=None)
	albums = frappe.db.sql(
		f"""select o.cat, o.album, a.title, (select count(*) from `tabLens Album Item` i where i.album = o.album) items
		from `{ALBUMS}` o join `tabLens Album` a on a.name = o.album
		where o.user = %s and o.gone = 0 order by a.title""",
		user,
		as_dict=True,
	)
	try:
		stats = json.loads(row.stats) if row.stats else {}
	except ValueError:
		stats = {}
	return {
		"enabled": bool(row.enabled),
		"last_run": row.run_at,
		"waiting": cint(stats.get("waiting")),
		"albums": [
			{"key": a.cat, "id": a.album, "title": a.title, "items": cint(a["items"])} for a in albums
		],
	}


def set_enabled(user: str, enabled: bool) -> dict:
	frappe.db.sql(
		f"insert into `{STATE}` (user, enabled) values (%s, %s) on duplicate key update enabled = values(enabled)",
		(user, 1 if enabled else 0),
	)
	if enabled:
		schedule(user)
	return status(user)


def schedule(user: str) -> None:
	from cloudy_core import jobs

	jobs.enqueue_once(
		"cloudy_lens.organize.run",
		job_id=f"cloudy-lens-organize::{user}",
		queue="long",
		enqueue_after_commit=True,
		user=user,
		timeout=1800,
	)


@when_enabled("lens")
def resume() -> None:
	"""Scheduler (every 15 minutes): a run for each account that turned organisation on."""
	from cloudy_core.storage import workers

	if workers.migrating():
		return
	for user in frappe.db.sql_list(f"select user from `{STATE}` where enabled = 1"):
		schedule(user)


def on_evidence_changed(user: str, assets: list[str]) -> None:
	"""Device evidence arrived for items already backed up: their fingerprints changed; run soon."""
	if frappe.db.sql(f"select 1 from `{STATE}` where user = %s and enabled = 1", user):
		schedule(user)


# --- facts ----------------------------------------------------------------------------------------------------

VISIBLE = "a.owner_user = %(user)s and a.trashed = 0 and a.hidden = 0 and a.locked = 0"


def _fingerprints(user: str) -> dict[str, str]:
	"""Items ready to evaluate (metadata read; videos with their container marks) -> fingerprint."""
	rows = frappe.db.sql(
		f"""select a.name, a.kind, m.meta, m.exif, sha1(concat_ws('|', %(rules)s, a.filename, a.width, a.height,
			a.duration, a.folder, m.meta, md5(coalesce(m.exif, '')), m.camera_make, a.clip_state, a.ocr_state,
			coalesce(a.dup_group, ''), coalesce(g.state, ''), coalesce(g.level, ''), coalesce(a.origin, ''))) fp
		from `tabLens Asset` a
		join `tabCloudy Media Item` m on m.name = a.`blob`
		left join `tabLens Duplicate Group` g on g.name = a.dup_group
		where {VISIBLE} and m.state = 'ready' and m.meta in ('ready', 'failed')""",
		{"user": user, "rules": RULES},
		as_dict=True,
	)
	return {
		r.name: r.fp
		for r in rows
		if r.kind != "video" or r.meta == "failed" or '"signals":' in (r.exif or "")
	}


def _facts(names: list[str]) -> list[dict]:
	rows = frappe.db.sql(
		"""select a.name, a.filename, a.content_type, a.kind, a.width, a.height, a.duration, a.folder, a.origin,
			a.clip_state, a.ocr_state, a.dup_group, g.level dup_level, g.state dup_state, m.exif, m.camera_make,
			left(o.norm, 20000) ocr
		from `tabLens Asset` a
		join `tabCloudy Media Item` m on m.name = a.`blob`
		left join `tabLens Duplicate Group` g on g.name = a.dup_group
		left join cloudy_lens_ocr o on o.asset = a.name
		where a.name in %s""",
		(tuple(names),),
		as_dict=True,
	)
	ocr_on, clip_on = _enabled("ocr"), _enabled("clip")
	out = []
	for r in rows:
		try:
			tags = json.loads(r.exif) if r.exif else {}
		except ValueError:
			tags = {}
		try:
			origin = json.loads(r.origin) if r.origin else {}
		except ValueError:
			origin = {}
		r.update(
			tags=tags,
			origin=origin,
			smart=r.clip_state == "done",
			ocr_done=r.ocr_state in ("done", "failed") or not ocr_on,
			clip_on=clip_on,
		)
		out.append(r)
	return out


def _enabled(module: str) -> bool:
	mod = frappe.get_attr(f"cloudy_lens.{module}.settings")
	s = mod()
	return bool(s.get("enabled")) and not s.get("paused")


def _ready(r: dict) -> bool:
	"""Videos whose case the container does not settle wait for their frame to be read."""
	if r["kind"] != "video" or r["ocr_done"]:
		return True
	marks = set(str(r["tags"].get("video_marks") or "").split(","))
	return bool(r["camera_make"] or marks & DECISIVE_MARKS or r["content_type"] in LEGACY_VIDEO)


def _probabilities(rows: list[dict]) -> dict[str, dict]:
	"""Zero-shot probabilities per prompt category, photos over BANK, videos over VIDEO_BANK."""
	import numpy as np

	from cloudy_lens import clip

	out = {}
	for kind, bank in (("photo", BANK), ("video", VIDEO_BANK)):
		names = [r["name"] for r in rows if r["smart"] and r["kind"] == kind]
		if not names:
			continue
		labels, vecs = [], []
		for cat, prompts in bank.items():
			for p in prompts:
				labels.append(cat)
				vecs.append(np.frombuffer(clip.text_embedding(p), dtype="<f4"))
		T = np.stack(vecs)
		cols = {c: [j for j, label in enumerate(labels) if label == c] for c in bank}
		for i in range(0, len(names), BATCH):
			got = frappe.db.sql(
				"select asset, embedding from cloudy_lens_clip where model = %s and asset in %s",
				(clip.MODEL, tuple(names[i : i + BATCH])),
			)
			if not got:
				continue
			S = (np.stack([np.frombuffer(bytes(raw), dtype="<f4") for _, raw in got]) @ T.T) * 100.0
			Z = np.exp(S - S.max(axis=1, keepdims=True))
			Z /= Z.sum(axis=1, keepdims=True)
			for k, (asset, _) in enumerate(got):
				out[asset] = {c: float(Z[k, cols[c]].sum()) for c in bank}
	return out


# --- runs -----------------------------------------------------------------------------------------------------


def evaluate(user: str, names: list[str]) -> tuple[Decisions, list[dict]]:
	"""The decisions for these items (no change made): used by runs, the comparison and tests."""
	rows = [r for r in _facts(names) if _ready(r)]
	need_smart = any(r["smart"] for r in rows)
	probs = _probabilities(rows) if need_smart else {}
	d = Decisions()
	for r in rows:
		classify(r, probs.get(r["name"], {}), d)
	d.settle()
	return d, rows


def run(user: str, apply: bool = True, budget: int = RUN_BUDGET) -> dict:
	"""One incremental pass for one account; continues in a new job while items remain."""
	from cloudy_lens.clip import Unavailable

	lock = f"cloudy-lens-organize:{user}"[:64]
	if not cint(frappe.db.sql("select get_lock(%s, 0)", lock)[0][0]):
		return {"busy": True}
	try:
		fps = _fingerprints(user)
		seen = dict(frappe.db.sql(f"select asset, fp from `{SEEN}` where user = %s", user))
		changed = sorted(n for n, fp in fps.items() if seen.get(n) != fp)
		todo = changed[:budget]
		try:
			d, rows = evaluate(user, todo) if todo else (Decisions(), [])
		except Unavailable:
			return {"waiting_for": "smart search"}  # never recorded as seen without smart search
		added = _apply(user, d, {r["name"] for r in rows}) if apply else {}
		if apply:
			_remember(user, {r["name"]: fps[r["name"]] for r in rows}, set(fps))
			stats = {"evaluated": len(rows), "waiting": len(changed) - len(rows), "added": added}
			frappe.db.sql(
				f"""insert into `{STATE}` (user, enabled, rules, run_at, stats) values (%s, 0, %s, %s, %s)
				on duplicate key update rules = values(rules), run_at = values(run_at), stats = values(stats)""",
				(user, RULES, now_datetime(), json.dumps(stats)),
			)
			frappe.db.commit()
			if len(changed) > budget:
				schedule(user)
		return {
			"evaluated": len(rows),
			"remaining": max(0, len(changed) - budget),
			"albums": {c: sorted(v) for c, v in d.sure.items() if v},
			"added": added,
			"reasons": d.why,
		}
	finally:
		frappe.db.sql("select release_lock(%s)", lock)


def _remember(user: str, done: dict[str, str], visible: set[str]) -> None:
	for i in range(0, len(done), 1000):
		chunk = list(done.items())[i : i + 1000]
		frappe.db.sql(
			f"insert into `{SEEN}` (asset, user, fp) values {', '.join(['(%s, %s, %s)'] * len(chunk))}"
			" on duplicate key update fp = values(fp)",
			[v for n, fp in chunk for v in (n, user, fp)],
		)
	# Trashed, hidden, deleted or waiting again: forgotten, evaluated again if it comes back.
	stale = [
		n for n in frappe.db.sql_list(f"select asset from `{SEEN}` where user = %s", user) if n not in visible
	]
	for i in range(0, len(stale), 1000):
		frappe.db.sql(f"delete from `{SEEN}` where asset in %s", (tuple(stale[i : i + 1000]),))


def _title(user: str, cat: str) -> str:
	lang = (frappe.db.get_value("User", user, "language") or "en")[:2]
	en, fr, ar = TITLES[cat]
	return {"fr": fr, "ar": ar}.get(lang, en)


def album_of(user: str, cat: str) -> str | None:
	"""The category's album when it exists and was not deleted (iPhone smart collections reuse it, D-196)."""
	return _album(user, cat, create=False)


def adopt_album(user: str, cat: str, album: str) -> None:
	"""An album made for the same meaning elsewhere becomes the category's album, unless the category already has
	one or its album was deleted (never recreated)."""
	frappe.db.sql(f"insert ignore into `{ALBUMS}` (user, cat, album) values (%s, %s, %s)", (user, cat, album))


def _album(user: str, cat: str, create: bool) -> str | None:
	"""The album of a key, followed by id; None when the owner deleted it (never recreated)."""
	from cloudy_lens import lens

	row = frappe.db.sql(f"select album, gone from `{ALBUMS}` where user = %s and cat = %s", (user, cat))
	if row:
		album, gone = row[0]
		if gone:
			return None
		if frappe.db.exists("Lens Album", {"name": album, "owner_user": user}):
			return album
		frappe.db.sql(f"update `{ALBUMS}` set gone = 1 where user = %s and cat = %s", (user, cat))
		return None
	if not create:
		return None
	album = lens.create_album(user, _title(user, cat), [])
	frappe.db.sql(f"insert into `{ALBUMS}` (user, cat, album) values (%s, %s, %s)", (user, cat, album))
	return album


def _apply(user: str, d: Decisions, evaluated: set[str]) -> dict:
	from cloudy_lens import lens

	added = {}
	for cat in TITLES:
		items = d.sure.get(cat, set())
		album = _album(user, cat, create=bool(items))
		if not album:
			continue
		done = set(frappe.db.sql_list(f"select asset from `{PAIRS}` where album = %s", album))
		present = set(frappe.get_all("Lens Album Item", filters={"album": album}, pluck="asset"))
		todo = sorted(items - present - done)  # never add back what the owner removed
		todo = todo[: max(0, lens.ALBUM_LIMIT - len(present))]
		count = 0
		for i in range(0, len(todo), 500):
			chunk = todo[i : i + 500]
			count += lens.add_to_album(album, user, chunk)
			frappe.db.sql(
				f"insert ignore into `{PAIRS}` (album, asset) values {', '.join(['(%s, %s)'] * len(chunk))}",
				[v for a in chunk for v in (album, a)],
			)
			frappe.db.commit()
		if count:
			added[cat] = count
		if cat in REVIEW:  # evaluated now, added by the classifier, no longer uncertain
			resolved = sorted((done & present & evaluated) - items)
			if resolved:
				lens.remove_from_album(album, user, resolved)
				frappe.db.commit()
	return added


# --- lifecycle hooks ------------------------------------------------------------------------------------------


def on_assets_purged(assets: list[str]) -> None:
	if assets:
		frappe.db.sql(f"delete from `{PAIRS}` where asset in %s", (tuple(assets),))
		frappe.db.sql(f"delete from `{SEEN}` where asset in %s", (tuple(assets),))


def forget_user(user: str) -> None:
	albums = frappe.db.sql_list(f"select album from `{ALBUMS}` where user = %s", user)
	if albums:
		frappe.db.sql(f"delete from `{PAIRS}` where album in %s", (tuple(albums),))
	for table in (ALBUMS, SEEN, STATE):
		frappe.db.sql(f"delete from `{table}` where user = %s", user)


# --- adoption of the external classifier ----------------------------------------------------------------------

# Titles the external classifier (December 2026) created, per key: its ledger is keyed by title.
LEGACY_TITLES = {
	"Captures d'écran": "screenshot",  # straight apostrophe, as the external classifier wrote it
	"Greetings & Forwards": "greetings",
	"Saved & Received Photos": "nocamera",
	"Saved & Received Videos": "nocamera_v",
	"Very Short Videos": "short",
	"Similar Photos": "similar",
	"To Review": "review",
	"Instagram Reels": "v_instagram",
	"TikTok Videos": "v_tiktok",
	"Facebook Videos": "v_facebook",
	"YouTube Videos": "v_youtube",
	"Snapchat Videos": "v_snapchat",
	"Social Media Videos": "v_social",
	"Downloaded Videos": "v_downloaded",
	"Personal Videos": "v_personal",
	"Videos to Review": "v_review",
	**{TITLES[k][0]: k for k in TITLES if k not in ("screenshot",)},
}


def import_ledger(user: str, paths: list[str], apply: bool = False) -> dict:
	"""Adopt the external classifier's ledgers (photo and video): its albums by id and every pair it added,
	so owner removals stay removed and deleted albums stay deleted. Dry run unless `apply`; idempotent.
	Reads the files on the server; nothing is copied elsewhere and no asset id is logged."""
	plan = {"albums": {}, "gone": [], "pairs": 0, "unknown_titles": [], "missing_assets": 0}
	albums: dict[str, str] = {}
	pairs: list[tuple[str, str]] = []
	for path in paths:
		with open(path) as f:
			ledger = json.load(f)
		for title, album in (ledger.get("_albums") or {}).items():
			cat = LEGACY_TITLES.get(title)
			if not cat:
				plan["unknown_titles"].append(title)
				continue
			albums[cat] = album
			for asset in ledger.get(title) or []:
				pairs.append((album, asset))
	owned = set(
		frappe.db.sql_list(
			"select name from `tabLens Album` where owner_user = %s and name in %s",
			(user, tuple(albums.values()) or ("",)),
		)
	)
	foreign = [a for a in albums.values() if a not in owned and frappe.db.exists("Lens Album", a)]
	if foreign:
		raise ApiError(409, "not_owner", "The ledger names albums of another account")
	known = set()
	assets = sorted({a for _, a in pairs})
	for i in range(0, len(assets), 2000):
		known |= set(
			frappe.db.sql_list(
				"select name from `tabLens Asset` where owner_user = %s and name in %s",
				(user, tuple(assets[i : i + 2000])),
			)
		)
	for cat, album in albums.items():
		if album in owned:
			plan["albums"][cat] = album
		else:
			plan["gone"].append(cat)  # deleted by the owner: recorded, never recreated
	kept = [(al, a) for al, a in pairs if a in known]
	plan["pairs"] = len(kept)
	plan["missing_assets"] = len({a for _, a in pairs} - known)
	if not apply:
		return plan
	ensure_tables()
	for cat, album in albums.items():
		frappe.db.sql(
			f"""insert into `{ALBUMS}` (user, cat, album, gone) values (%s, %s, %s, %s)
			on duplicate key update album = values(album), gone = values(gone)""",
			(user, cat, album, 0 if album in owned else 1),
		)
	for i in range(0, len(kept), 1000):
		chunk = kept[i : i + 1000]
		frappe.db.sql(
			f"insert ignore into `{PAIRS}` (album, asset) values {', '.join(['(%s, %s)'] * len(chunk))}",
			[v for p in chunk for v in p],
		)
	frappe.db.commit()
	return plan
