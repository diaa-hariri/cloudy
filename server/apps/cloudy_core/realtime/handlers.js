// Loaded by Frappe's socket server for every connection of a site with Cloudy Core.
//
// socket.io 4.8 removes a site's channel when its last connected socket leaves (cleanupEmptyChildNamespaces, which
// Frappe turns on). It overlooks sockets still signing in, and removes the channel by name: a tab that closes while
// another opens could leave open pages connected to a channel nothing is sent to any more. Here a channel goes only
// when nobody is in it or on the way, and only itself.

const DONE = Symbol("cloudy channel clean-up");

function correct(channel, parent, server) {
	if (channel[DONE] || !channel._preConnectSockets) return;
	channel[DONE] = true;
	const remove = Object.getPrototypeOf(channel)._remove;
	channel._remove = (socket) => {
		remove.call(channel, socket);
		if (channel.sockets.size || channel._preConnectSockets.size) return;
		channel.adapter.close();
		if (server._nsps.get(channel.name) === channel) server._nsps.delete(channel.name);
		parent.children.delete(channel);
	};
}

let ready = false;
function prepare(server) {
	ready = true;
	if (!server._opts.cleanupEmptyChildNamespaces) return;
	for (const parent of new Set(server.parentNsps.values())) {
		const create = parent.createChild;
		parent.createChild = function (name) {
			const channel = create.call(this, name);
			correct(channel, parent, server);
			return channel;
		};
		for (const channel of parent.children) correct(channel, parent, server);
	}
}

module.exports = (socket) => {
	const channel = socket.nsp;
	const server = channel.server;
	try {
		if (!ready) prepare(server);
		// The very first connections, made before this file was loaded.
		if (!server._nsps.has(channel.name)) server._nsps.set(channel.name, channel);
	} catch (err) {
		console.warn("cloudy: channel clean-up left as it is", err.message);
	}
};
