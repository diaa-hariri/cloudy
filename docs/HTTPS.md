# HTTPS

Cloudy's edge speaks plain HTTP on `CLOUDY_HTTP_BIND` (default `127.0.0.1:8080`); TLS is terminated in front of
it. Choose one mode with `CLOUDY_HTTPS` in `.env`, then `sudo ./cloudy install`.

## `caddy`: automatic certificates (default)

The bundled Caddy obtains and renews a Let's Encrypt certificate for the host name of `CLOUDY_PUBLIC_URL`,
redirects HTTP to HTTPS and sends HSTS. Requirements: the DNS name points to this server and ports 80 and 443
are reachable from the internet (forward them on your router if the server is at home). Set `CLOUDY_ACME_EMAIL`
to receive expiry warnings. Certificates are kept in `$CLOUDY_DATA_DIR/caddy/data`.

## `proxy`: your own reverse proxy

Use this when the server already runs nginx, Caddy, Traefik or a similar proxy. Forward the whole site to
`http://127.0.0.1:8080` (or the address in `CLOUDY_HTTP_BIND`) and:

- pass the client address in `X-Forwarded-For` and the scheme in `X-Forwarded-Proto: https`;
- do not buffer request bodies, and allow large uploads (no size limit; Cloudy enforces its own);
- forward WebSocket upgrades for `/socket.io`;
- keep timeouts of at least 300 seconds for `/transfer/`.

In this mode Cloudy believes `X-Forwarded-*` only from `CLOUDY_TRUSTED_PROXIES` in `.env`, which defaults to
the gateway of Cloudy's network (`<CLOUDY_SUBNET>.1`): the address a proxy on the same host appears with when it
connects to the published port. If your proxy runs elsewhere, set its address there and keep
`CLOUDY_HTTP_BIND` reachable only from it. In `caddy` and `none` modes only the bundled Caddy is believed, so
nobody, including local users of the published port, can forge a client address or scheme. Example (Caddy):

```
cloud.example.org {
	reverse_proxy 127.0.0.1:8080 {
		flush_interval -1
	}
}
```

Example (nginx, inside your `server { listen 443 ssl; ... }` block):

```nginx
client_max_body_size 0;
proxy_request_buffering off;
proxy_buffering off;
proxy_read_timeout 300s;
proxy_send_timeout 300s;
location / {
	proxy_pass http://127.0.0.1:8080;
	proxy_http_version 1.1;
	proxy_set_header Host $host;
	proxy_set_header X-Forwarded-For $remote_addr;
	proxy_set_header X-Forwarded-Proto https;
	proxy_set_header Upgrade $http_upgrade;
	proxy_set_header Connection $http_connection;
}
```

## Home network only

Without a public domain you can still use HTTPS: a VPN such as Tailscale or WireGuard with its own certificates,
or a local certificate authority and `proxy` mode. `none` (plain HTTP) is meant for a short local test only:
browsers and the mobile apps expect HTTPS for sign-in.
