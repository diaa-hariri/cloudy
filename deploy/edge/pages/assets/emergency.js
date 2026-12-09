// Emergency administration sign-in: uses the Cloudy sign-in API, then opens Desk for System Managers.
"use strict";
(function () {
	const api = "/api/cloudy/v1";
	const $ = (id) => document.getElementById(id);
	let challenge = null;

	function target() {
		const next = new URLSearchParams(location.search).get("next") || "/desk";
		// Only Desk paths on this origin.
		return /^\/(desk|app)(\/[A-Za-z0-9._~\/-]*)?$/.test(next) ? next : "/desk";
	}

	async function call(path, body) {
		const response = await fetch(api + path, {
			method: "POST",
			credentials: "same-origin",
			headers: { "Content-Type": "application/json", Accept: "application/json" },
			body: JSON.stringify(body),
		});
		const data = response.status === 204 ? {} : await response.json().catch(() => ({}));
		return { status: response.status, data };
	}

	function fail(message) {
		$("error").textContent = message;
	}

	async function finish() {
		const response = await fetch(api + "/session", { credentials: "same-origin" });
		const session = await response.json();
		if (session.authenticated && session.admin) {
			location.assign(target());
		} else {
			fail("Signed in, but this account is not an administrator.");
			location.assign("/");
		}
	}

	function busy(form, on) {
		form.querySelector("button").disabled = on;
	}

	$("password-step").addEventListener("submit", async (event) => {
		event.preventDefault();
		const form = event.currentTarget;
		busy(form, true);
		fail("");
		try {
			const { status, data } = await call("/auth/login", {
				email: $("email").value,
				password: $("password").value,
				device: { name: "Emergency administration", kind: "browser" },
			});
			$("password").value = "";
			if (status === 202 && data.status === "two_factor_required") {
				challenge = data.challenge;
				form.hidden = true;
				$("code-step").hidden = false;
				$("code").focus();
			} else if (status === 200) {
				await finish();
			} else {
				fail(data.title || "Sign-in failed.");
			}
		} finally {
			busy(form, false);
		}
	});

	$("code-step").addEventListener("submit", async (event) => {
		event.preventDefault();
		const form = event.currentTarget;
		busy(form, true);
		fail("");
		try {
			const { status, data } = await call("/auth/login/two-factor", { challenge, code: $("code").value });
			if (status === 200) {
				await finish();
			} else if (data.code === "challenge_expired") {
				location.reload();
			} else {
				fail(data.title || "Verification failed.");
			}
		} finally {
			busy(form, false);
		}
	});
})();
