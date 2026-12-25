// Open pages keep receiving live changes while other tabs open and close (cloudy_core/realtime/handlers.js).
// Runs in the bench with Frappe's own socket.io: node realtime_channels.js [--without]
const http = require("node:http");
const { createRequire } = require("node:module");
const need = createRequire("/home/frappe/cloudy/frappe-bench/apps/frappe/package.json");
const { Server } = need("socket.io");
const { io: connect } = need("socket.io-client");
const handler = process.argv.includes("--without") ? () => {} : require("../../server/apps/cloudy_core/realtime/handlers.js");

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
	const web = http.createServer();
	const io = new Server(web, { cleanupEmptyChildNamespaces: true });
	const site = io.of(/^\/.*$/);
	site.use((s, next) => setTimeout(() => next(s.handshake.auth.bad ? new Error("refused") : undefined), s.handshake.auth.slow || 5));
	site.on("connection", (s) => { handler(s); s.join("room"); });
	await new Promise((r) => web.listen(0, "127.0.0.1", r));
	const open = (auth = {}) => connect(`http://127.0.0.1:${web.address().port}/site`, { transports: ["websocket"], forceNew: true, reconnection: false, auth });
	const on = (s) => new Promise((r) => s.once("connect", r));
	let failed = 0;
	const check = (ok, what) => { failed += !ok; console.log(`${ok ? "ok  " : "FAIL"}  ${what}`); };
	const heard = async (s) => { let n = 0; s.on("x", () => n++); io.of("/site").to("room").emit("x", 1); await wait(60); s.off("x"); return n; };

	const first = open(); await on(first);
	const second = open({ slow: 120 }); await wait(40); first.close(); await on(second); // opens while the last one leaves
	check((await heard(second)) === 1, "a page that opened while the last tab closed hears changes");
	const third = open(); await on(third); second.close(); await wait(60); // the older channel empties
	check((await heard(third)) === 1, "an open page still hears changes after another tab closed");
	const bad = open({ bad: true }); await new Promise((r) => bad.once("connect_error", r)); await wait(30);
	check((await heard(third)) === 1, "a refused connection silences nobody");
	third.close(); await wait(60);
	check(!io._nsps.has("/site") && [...io.parentNsps.values()][0].children.size === 0, "an empty channel is still removed");
	const refused = open({ bad: true }); await new Promise((r) => refused.once("connect_error", r)); await wait(30);
	check(!io._nsps.has("/site"), "a refused connection leaves no channel behind");
	io.close();
	console.log(failed ? `${failed} failed` : "realtime channels: passed");
	process.exit(failed ? 1 : 0);
})();
