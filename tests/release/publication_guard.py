"""Publication guard: refuses a public tree that contains credentials, private infrastructure references,
personal or unfinished material. Run before every push (and in CI); it never relies on .gitignore.

usage: python3 -I tests/release/publication_guard.py REPOSITORY_DIR
Exit status 1 with one line per finding (values are never printed, only file, line and rule).
"""
import hashlib
import os
import re
import sys

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
SELF = os.path.relpath(os.path.abspath(__file__), ROOT)

FORBIDDEN_PATHS = [
	r"^ios/", r"^android/", r"^docs/(native|study|revision-1|review|implementation)/", r"^exports/", r"^site/",
	r"^deploy/dev/", r"^deploy/proposals/", r"^tools/import/", r"^tests/(native|perf|https|browser|site)/",
	r"(^|/)CLAUDE\.md$", r"(^|/)AGENTS\.md$", r"(^|/)\.claude/", r"(^|/)\.env$", r"(^|/)secrets/", r"(^|/)state/",
	r"\.(pem|key|p8|p12|pfx|mobileprovision|cer|crt|jks|keystore|sql|sql\.gz|dump|sqlite3?|db)$", r"(^|/)AuthKey_[^/]*$",
	r"(^|/)id_(rsa|ed25519|ecdsa)", r"accounts\.txt$", r"(^|/)node_modules/", r"(^|/)__pycache__/",
	r"(^|/)\.DS_Store$", r"\.(log|bak|orig|swp)$",
]
SECRET_PATTERNS = {
	"private key block": r"-----BEGIN (RSA |EC |DSA |OPENSSH |ENCRYPTED |PGP )?PRIVATE KEY",
	"AWS access key": r"\b(AKIA|ASIA)[0-9A-Z]{16}\b",
	"AWS secret assignment": r"(?i)aws_?secret_?access_?key\s*[:=]\s*\S{20,}",
	"GitHub token": r"\bgh[pousr]_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{50,}",
	"Slack token": r"\bxox[abprs]-[A-Za-z0-9-]{10,}",
	"Google API key": r"\bAIza[0-9A-Za-z_-]{35}\b",
	"Stripe live key": r"\b[sr]k_live_[0-9A-Za-z]{20,}",
	"JWT": r"\beyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{10,}",
	"password assignment": r"(?i)\b(password|passwd|secret|api_?key|token)\b[\"']?\s*[:=]\s*[\"'][^\"'\s$<{]{12,}[\"']",
}
PRIVATE_PATTERNS = {
	"home network": r"\.home\.arpa\b|\b192\.168\.\d+\.\d+\b|\btail[0-9a-f]{6}\.ts\.net\b",
	"private host name": r"(?i)\b(homeserver|adminserver|elitebook)\b",
	"AWS instance address": r"\b34\.224\.123\.180\b|\bcloudy-aws\b",
	"local path": r"/Users/[A-Za-z]|/home/(?!frappe\b)[a-z]+/|\bdiaaalhariri\b",
	"other organisation": r"(?i)agencevautier|\bvautier\b|lemanix|cornet",
	"hosting credentials": r"(?i)hostinger",
	"demo credentials": r"(?i)appreview@|integration2?@demo|accounts\.txt",
}
# The only personal references that may appear: the public website, demo address, official contact, repository,
# and the iPhone app's public bundle identifier (the default push notification topic).
ALLOWED_HARIRI = re.compile(r"(demo\.)?cloudy\.hariri\.ch|diaa@hariri\.ch|github\.com/diaa-hariri|ghcr\.io/diaa-hariri|diaa-hariri/cloudy|ch\.hariri\.cloudy|\bhariri\.ch\.cloudy\b")
MAX_BYTES = 5 * 1024 * 1024
# Reviewed exceptions (synthetic test values): "path<TAB>rule<TAB>sha256 of the stripped line". A changed line
# no longer matches its entry and is reported again.
ALLOW = set()
_allow_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guard-allowlist.txt")
if os.path.exists(_allow_file):
	for entry in open(_allow_file):
		if entry.strip() and not entry.startswith("#"):
			ALLOW.add(tuple(entry.rstrip("\n").split("\t")))

findings = []
for dirpath, dirnames, filenames in os.walk(ROOT):
	dirnames[:] = [d for d in dirnames if d != ".git"]
	for fn in filenames:
		path = os.path.join(dirpath, fn)
		rel = os.path.relpath(path, ROOT)
		for pat in FORBIDDEN_PATHS:
			if re.search(pat, rel) and not rel.endswith(".env.example"):
				findings.append(f"{rel}: forbidden path ({pat})")
		size = os.path.getsize(path)
		if size > MAX_BYTES:
			findings.append(f"{rel}: {size} bytes (large files need an explicit review)")
		if rel == SELF:
			continue
		try:
			text = open(path, encoding="utf-8").read()
		except (UnicodeDecodeError, OSError):
			continue
		for n, line in enumerate(text.splitlines(), 1):
			for rule, pat in {**SECRET_PATTERNS, **PRIVATE_PATTERNS}.items():
				if re.search(pat, line) and (rel, rule, hashlib.sha256(line.strip().encode()).hexdigest()) not in ALLOW:
					findings.append(f"{rel}:{n}: {rule}")
			if "hariri" in line.lower() and "hariri" in ALLOWED_HARIRI.sub("", line).lower() and "Diaa Al Hariri" not in line:
				findings.append(f"{rel}:{n}: personal name or domain outside the allowed public references")

if findings:
	print("\n".join(sorted(set(findings))))
	print(f"publication guard: {len(set(findings))} finding(s)", file=sys.stderr)
	sys.exit(1)
print("publication guard: clean")
