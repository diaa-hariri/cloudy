"""Is a generated translation believable? What fails stays hidden and the original is shown (D-216).

These are rules a correct translation always meets, whatever the engine: every number, link and address of the
original is still there, nothing was added in them, the text is written in the script of its language, and its length
is plausible. They do not judge style."""

from __future__ import annotations

import re
import unicodedata

_LINK = re.compile(r"(?:https?://|www\.)[^\s<>\"'،]+|[\w.+-]+@[\w-]+\.[\w.-]+", re.IGNORECASE)
_ARABIC = re.compile("[\u0620-\u064a\u066e-\u06d3]")
_LATIN = re.compile("[A-Za-z\u00c0-\u024f]")
_THINKING = re.compile(r"</?think>|<\|", re.IGNORECASE)


def _digits(text: str) -> str:
	"""Arabic-Indic digits read as the usual ones; look-alike characters unified."""
	return "".join(str(unicodedata.digit(c)) if c.isdecimal() else c for c in text)


def links(text: str) -> list[str]:
	return sorted(m.group().rstrip(".,;:!?)") for m in _LINK.finditer(text))


def _amounts(text: str) -> str:
	"""All digits of a text in one order, so separators do not count: 1'240.00 and 1,240.00 are the same."""
	return "".join(sorted(re.findall(r"\d", _digits(_LINK.sub(" ", text)))))


def believable(source: str, target: str, text: str | None) -> bool:
	if not isinstance(text, str) or not text.strip() or _THINKING.search(text):
		return False
	if links(source) != links(text):
		return False
	if not _same_numbers(source, text):
		return False
	plain, said = _LINK.sub(" ", source), _LINK.sub(" ", text)
	arabic, latin = len(_ARABIC.findall(said)), len(_LATIN.findall(said))
	if target == "ar" and not arabic and latin and not _names_only(plain):
		return False
	if target != "ar" and arabic > latin:
		return False
	return len(said.strip()) <= 4 * len(plain.strip()) + 40


def _names_only(text: str) -> bool:
	"""'Netflix', 'iPhone 17 Pro': names stay as they are in every language."""
	words = re.findall(r"[^\W\d_]+", text)
	return bool(words) and all(w != w.lower() for w in words)


def _same_numbers(source: str, text: str) -> bool:
	"""The digits of the original are all there. Separators may follow the language, and a time may gain ':00' or a
	12-hour form ("14:30" and "2:30 PM"), but no other digit may appear or go."""
	before, after = _amounts(source), _amounts(text)
	if before == after:
		return True
	return _amounts(_clock(source)) == _amounts(_clock(text))


_TIME = re.compile(
	r"\b(\d{1,2})\s*(?:(?::|h)\s*(\d{2})?|(?=\s*[ap]\.?m\b))\s*([ap])?\.?(?:m\b\.?)?", re.IGNORECASE
)


def _clock(text: str) -> str:
	"""Times in one form, so that 14:30, 14h30 and 2:30 PM compare equal."""

	def one(m: re.Match) -> str:
		hour, minutes, half = int(m.group(1)), m.group(2) or "00", (m.group(3) or "").lower()
		if half == "p" and hour < 12:
			hour += 12
		elif half == "a" and hour == 12:
			hour = 0
		return f" {hour:02d}{minutes} "

	return _TIME.sub(one, _digits(text))
