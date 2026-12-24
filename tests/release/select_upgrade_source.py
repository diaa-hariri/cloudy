"""Chooses the published release that the upgrade test starts from.

usage: select_upgrade_source.py VERSION < releases.json     (GitHub API: /repos/OWNER/REPO/releases)

Prints the newest published version older than VERSION that has an installation package: both
cloudy-server-vX.Y.Z.tar.gz and its .sha256, completely uploaded. A release without a package (source only) is
passed over with a message. Exit status 1 with an explanation if there is none: the upgrade test is never skipped
silently. The test itself then verifies the checksum and the version inside the package.
"""
import json
import re
import sys


def number(version):
	return tuple(int(x) for x in version.split("-")[0].split("."))


def select(releases, version):
	older, passed_over = [], []
	for r in releases:
		m = re.fullmatch(r"v(\d+\.\d+\.\d+)", r.get("tag_name") or "")
		if not m or r.get("draft") or number(m[1]) >= number(version):
			continue
		package = f"cloudy-server-v{m[1]}.tar.gz"
		ready = {a["name"] for a in r.get("assets", []) if a.get("state") == "uploaded" and a.get("size", 0) > 0}
		(older if {package, package + ".sha256"} <= ready else passed_over).append(m[1])
	return max(older, key=number, default=None), sorted(passed_over, key=number)


def self_test():
	def release(v, *names, draft=False, state="uploaded", size=1):
		return {"tag_name": "v" + v, "draft": draft, "assets": [{"name": n, "state": state, "size": size} for n in names]}

	def full(v, **kw):
		return release(v, f"cloudy-server-v{v}.tar.gz", f"cloudy-server-v{v}.tar.gz.sha256", **kw)

	assert select([release("1.3.1"), full("1.3.0"), full("1.2.0")], "1.3.2") == ("1.3.0", ["1.3.1"])
	assert select([full("1.9.0"), full("1.10.0")], "1.11.0")[0] == "1.10.0"
	assert select([full("1.3.2"), full("1.4.0"), full("1.3.0")], "1.3.2-ci")[0] == "1.3.0"
	assert select([full("1.3.1", draft=True), full("1.3.0")], "1.3.2")[0] == "1.3.0"
	assert select([release("1.3.1", "cloudy-server-v1.3.1.tar.gz"), full("1.3.0")], "1.3.2")[0] == "1.3.0"
	assert select([full("1.3.1", state="starter"), full("1.3.0", size=0)], "1.3.2")[0] is None
	assert select([], "1.3.2")[0] is None


if __name__ == "__main__":
	if sys.argv[1:] == ["--self-test"]:
		self_test()
		print("upgrade source selection: self-test passed")
		sys.exit(0)
	chosen, skipped = select(json.load(sys.stdin), sys.argv[1])
	if skipped:
		print("no installation package, passed over: " + ", ".join(skipped), file=sys.stderr)
	if not chosen:
		sys.exit(f"no published release older than {sys.argv[1]} has an installation package: the upgrade cannot be tested")
	print(chosen)
