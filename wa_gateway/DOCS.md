# WhatsApp MCP gateway

The only part that goes behind the Cloudflare tunnel. Listens on port 8099 inside Home Assistant
(no port on your home network).

## Options

- `waha_url`: the WAHA app's internal address, e.g. `https://abcd1234-waha:3000`
  (the hostname is on the WAHA app's page; use `http://` if you turned HTTPS off in WAHA).
- `waha_verify_tls`: off by default, because WAHA's own certificate is self-signed.
  The link between the two apps stays on Home Assistant's internal network.
- `accounts`: one entry per WhatsApp account.
  - `name`: lowercase, used in sensor names (`sensor.whatsapp_<name>_session`).
  - `session`: the WAHA session name.
  - `key`: the key of that session's MCP app in WAHA. Give it only the scopes you want
    (read-only: `read` on, everything else off).
  - `tool_allowlist`: optional extra lock. If not empty, only these MCP tools can be called.
- `allowed_cidrs`: caller addresses allowed (from Cloudflare's `CF-Connecting-IP`).
  Default is Anthropic's published range `160.79.104.0/21`. Empty list allows all.
- `requests_per_minute`: per caller address.

## Secret paths

On first start each account gets a random path. They're written to
`/addon_configs/<hash>_wa_gateway/connector_urls.txt`, not to the log.
To rotate one, delete that account's entry in `secrets.json` in the same folder and restart,
then update the connector URL in Claude.

## Cloudflare

Public hostname on the existing tunnel (e.g. `wa.example.com`) → `http://<hash>-wa-gateway:8099`.
WAF rule: block unless the source is `160.79.104.0/21`, plus a rate limit.
Nothing else on this hostname answers: every other path gets 404.

## Claude

Customize > Connectors > Add custom connector: `https://wa.example.com/<secret>/mcp`, no sign-in.
You can also block single tools there.
