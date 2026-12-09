"""Ed25519-signed tickets and download tokens, and verification of transfer-service requests.

Token format (shared with transfer/internal/tokens): "c1." + base64url(JSON) + "." +
base64url(Ed25519 signature over the first two parts). Core holds the private key (site config
`cloudy_transfer_signing_key`, base64 seed); the transfer service holds only the public key.
"""

import base64
import hashlib
import hmac
import json
import time

import frappe
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from cloudy_core.api.router import ApiError

SERVICE_HEADER = "X-Cloudy-Service"
SERVICE_CLOCK_SKEW = 60


def _b64(data: bytes) -> str:
	return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


_KEY: tuple[str, Ed25519PrivateKey] | None = None


def _key() -> Ed25519PrivateKey:
	"""The signing key, parsed once per process (half the cost of a signature otherwise) and again
	whenever the configured seed changes."""
	global _KEY
	seed = frappe.conf.get("cloudy_transfer_signing_key")
	if not seed:
		raise ApiError(503, "storage_unavailable", "Storage is not configured")
	if _KEY is None or _KEY[0] != seed:
		_KEY = (seed, Ed25519PrivateKey.from_private_bytes(base64.b64decode(seed)))
	return _KEY[1]


def sign(claims: dict) -> str:
	payload = "c1." + _b64(json.dumps(claims, separators=(",", ":")).encode())
	return payload + "." + _b64(_key().sign(payload.encode()))


def verify_service_request(request) -> None:
	"""HMAC over timestamp, route and body hash (transfer/internal/core.Sign)."""
	secret = frappe.conf.get("cloudy_transfer_service_secret")
	header = request.headers.get(SERVICE_HEADER, "") if request is not None else ""
	parts = header.split(":")
	if not secret or len(parts) != 3 or parts[0] != "v1" or not parts[1].isdigit():
		raise ApiError(401, "service_authentication_required", "Service authentication required")
	ts = int(parts[1])
	if abs(time.time() - ts) > SERVICE_CLOCK_SKEW:
		raise ApiError(401, "service_authentication_required", "Service authentication required")
	route = request.headers.get("X-Cloudy-Api-Route", "")
	body = request.get_data(cache=True) or b""
	message = f"{ts}\nPOST\n{route}\n{hashlib.sha256(body).hexdigest()}".encode()
	expected = hmac.new(base64.b64decode(secret), message, hashlib.sha256).hexdigest()
	if not hmac.compare_digest(expected, parts[2]):
		raise ApiError(401, "service_authentication_required", "Service authentication required")
