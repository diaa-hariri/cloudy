"""Release manifest: what exactly a Cloudy Server release contains and how it relates to its sources.

usage (release workflow): python3 -I deploy/release/manifest.py VERSION IMAGES_ENV DIST_DIR RUN_URL > manifest.json
"""
import hashlib
import json
import os
import subprocess
import sys

version, images_env, dist, run_url = sys.argv[1:5]
root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def sh(*cmd):
	return subprocess.run(cmd, check=True, capture_output=True, text=True, cwd=root).stdout.strip()


def sha256(path):
	h = hashlib.sha256()
	with open(path, "rb") as f:
		for chunk in iter(lambda: f.read(1 << 20), b""):
			h.update(chunk)
	return h.hexdigest()


images = {}
for line in open(images_env):
	if line.startswith("CLOUDY_IMAGE_"):
		key, ref = line.strip().split("=", 1)
		name, digest = ref.split("@")
		images[key.removeprefix("CLOUDY_IMAGE_").lower()] = {"reference": name, "digest": digest}
server_release = json.loads(sh("docker", "run", "--rm", "--entrypoint", "cat", f"cloudy-local/cloudy-server:{version}", "/home/frappe/cloudy/release.json"))
source = json.load(open(os.path.join(root, "deploy/release/source.json")))
pkg = f"cloudy-server-v{version}.tar.gz"
manifest = {
	"product": "Cloudy Server",
	"version": version,
	"maturity": "preview" if version.startswith("0.") or "-" in version else "stable",
	"licence": "AGPL-3.0-only",
	"public_source": {"repository": "https://github.com/diaa-hariri/cloudy", "tag": f"v{version}", "commit": sh("git", "rev-parse", "HEAD")},
	"origin": source,
	"platforms": ["linux/amd64"],
	"images": images,
	"package": {"file": pkg, "sha256": sha256(os.path.join(dist, pkg))},
	"components": {
		"frappe": {"version": server_release["frappe"], "commit": server_release["frappe_commit"]},
		"cloudy_apps": ["cloudy_core", "cloudy_lens", "cloudy_drive", "cloudy_basket", "cloudy_agenda", "cloudy_tempo", "cloudy_flow"],
			"translate": "llama.cpp and the translation worker for Flow, Basket, Agenda and Tempo (optional; the model is downloaded from its publisher)",
			"scanner": "OCRmyPDF Alpine base image (OCRmyPDF, Tesseract, Ghostscript, zxing-cpp), integrated network scanners, separator sheets and manual duplex",
		"mariadb": "11.8.9", "valkey": "9.1.4", "nginx": "1.30.8", "caddy": "2.11.9 (optional HTTPS)",
		"python_packages": f"python-packages-v{version}.txt",
	},
	"compatibility": {
		"api": "v1 (/api/cloudy/v1, discovery at /.well-known/cloudy)",
		"upgrade_from": open(os.path.join(root, "deploy/package/UPGRADE-FROM")).read().strip(),
		"downgrade": "not supported (database migrations are not reversible; restore a backup)",
		"mobile_apps": "the iPhone app targets API v1 and reads the server version and features from discovery",
	},
	"not_included": [
		"face recognition (not part of the package; InsightFace buffalo_l weights carry a non-commercial research licence)",
		"push notification keys (Apple APNs; an installation sets its own with ./cloudy apns set)",
		"smart-search and OCR model weights (downloaded from their publishers by ./cloudy ml enable, Apache-2.0)",
		"map tiles and place-name data (optional downloads)",
	],
	"verification": {"workflow_run": run_url, "scenario": "tests/release/install-scenario.sh"},
}
json.dump(manifest, sys.stdout, indent=2)
print()
