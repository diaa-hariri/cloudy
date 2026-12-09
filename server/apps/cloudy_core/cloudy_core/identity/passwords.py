"""Password policy: minimum length, maximum length and zxcvbn strength (Frappe's estimator)."""

from __future__ import annotations

from frappe.utils.password_strength import test_password_strength

from cloudy_core.api.router import ApiError
from cloudy_core.settings import get_settings

MAX_LENGTH = 256


def check(password, user_inputs: tuple[str, ...] = ()) -> None:
	settings = get_settings()
	if not isinstance(password, str) or not password:
		raise ApiError(400, "weak_password", "Password is required")
	if len(password) > MAX_LENGTH:
		raise ApiError(400, "weak_password", f"Password must be at most {MAX_LENGTH} characters")
	if len(password) < settings.min_password_length:
		raise ApiError(
			400,
			"weak_password",
			f"Password must be at least {settings.min_password_length} characters",
			min_length=settings.min_password_length,
		)
	inputs = [part for value in user_inputs if value for part in _parts(value)]
	result = test_password_strength(password, inputs)
	if result.get("score", 0) < settings.min_password_score:
		feedback = result.get("feedback") or {}
		raise ApiError(
			400,
			"weak_password",
			"Password is too easy to guess",
			suggestions=[str(s) for s in feedback.get("suggestions") or []][:5],
		)


def _parts(value: str) -> list[str]:
	value = value.lower()
	return [value, *value.replace("@", " ").replace(".", " ").split()]
