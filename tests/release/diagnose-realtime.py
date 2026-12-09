"""CI diagnostic on failure: signs in the first test user and runs diagnose-realtime.js inside the realtime
container with that session (passed through the environment, never printed)."""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cloudy_client import Client, read_accounts  # noqa: E402

accounts = read_accounts(sys.argv[1])
c = Client()
print("sign-in of the test user:", c.login(accounts[1][0], accounts[1][1]))
cookie = c.sid_cookie()
env = {**os.environ, "CLOUDY_DIAG_SID": cookie.value if cookie else ""}
script = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "diagnose-realtime.js"), "rb").read()
subprocess.run(["docker", "compose", "--project-directory", ".", "--env-file", "images.env", "--env-file", ".env",
	"exec", "-T", "-e", "CLOUDY_DIAG_SID", "realtime", "node", "-"], input=script, env=env, cwd=sys.argv[2], check=False)
