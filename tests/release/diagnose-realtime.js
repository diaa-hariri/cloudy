// CI diagnostic (run inside the realtime container on failure): replays the request Frappe's socket.io server
// makes to authenticate a socket, as Guest, with and without the shared secret. Prints statuses and the keys of
// the answers only, never the secret.
const B = "/home/frappe/frappe-bench/apps/frappe/";
const { get_conf, get_redis_subscriber } = require(B + "node_utils");
const conf = get_conf();
(async () => {
	console.log("webserver_host", conf.webserver_host, "webserver_port", conf.webserver_port, "redis_queue set", !!conf.redis_queue);
	const r = get_redis_subscriber("redis_queue");
	await r.connect();
	const secret = await r.get("socketio_auth_secret");
	console.log("secret present in redis_queue:", !!secret);
	const url = `${conf.webserver_host}:${conf.webserver_port}/api/method/frappe.realtime.get_user_info`;
	const sid = process.env.CLOUDY_DIAG_SID || "";
	for (const [withSecret, withSid] of [[false, false], [true, false], [true, true]]) {
		if (withSid && !sid) continue;
		const headers = { "X-Frappe-Site-Name": "cloudy.localhost" };
		if (withSecret && secret) headers["X-Frappe-Socket-Secret"] = secret;
		if (withSid) headers["Cookie"] = `sid=${sid}`;
		const res = await fetch(url, { headers });
		const text = await res.text();
		let shape;
		try { const j = JSON.parse(text); shape = JSON.stringify(Object.fromEntries(Object.entries(j).map(([k, v]) => [k, typeof v === "object" && v ? Object.keys(v) : typeof v]))); } catch { shape = text.slice(0, 200); }
		let detail = "";
		try { const j = JSON.parse(text); if (j.code || j.title || j.exc_type) detail = ` code=${j.code} title=${j.title} exc_type=${j.exc_type}`; } catch {}
		console.log(`secret=${withSecret} session=${withSid} status=${res.status} body=${shape}${detail}`);
	}
	process.exit(0);
})().catch((e) => { console.log("diagnostic error", e.message); process.exit(0); });
