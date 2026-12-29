# WhatsApp for Claude, on Home Assistant

Two Home Assistant apps that let Claude read WhatsApp through a protected path.

| App | What it does | Reachable from |
|---|---|---|
| `waha` | WAHA (WhatsApp HTTP API), GOWS engine, pinned to 2026.11.1. Holds the WhatsApp session(s) and WAHA's built-in MCP server. | Home network only (port 3000, for the dashboard) |
| `wa_gateway` | Small gateway: one secret path per WhatsApp account, adds that account's scoped WAHA key, forwards only `/mcp`. | Cloudflare tunnel only |

```
Claude ──HTTPS──▶ Cloudflare (WAF: Anthropic IPs only, rate limit)
                 ──tunnel──▶ wa_gateway:8099  /<secret>/mcp
                              ──▶ waha:3000/mcp  (X-Api-Key = read-only key for that account)
```

WAHA's master key never leaves Home Assistant. Each account has its own key and its own
secret path, so one person's connector can't read another person's chats.

## Setup order

1. Add this repository in Home Assistant: **Settings > Apps > Install app > ⋮ > Repositories > Add**.
   Not the Marketplace: it only installs integrations, cards and themes, and refuses repositories that hold apps.
2. Install **WAHA**, set a long random `api_key` and `dashboard_password`, start it.
3. Open `http://<home-assistant-ip>:3000/dashboard`, connect with the API key, create session
   `default`, start it, scan the QR code with WhatsApp. If it shows `PASSKEY_REQUIRED`, approve it
   with the WAHA browser extension (see waha/DOCS.md).
4. In the dashboard, session > **Apps** > new **MCP** app with only **read** turned on. Copy its key.
5. Install **WhatsApp MCP gateway**, set `waha_url` to the WAHA app's hostname
   (shown on the WAHA app page, e.g. `https://abcd1234-waha:3000`), put the key in `accounts[0].key`, start it.
6. Read the secret path from `/addon_configs/<hash>_wa_gateway/connector_urls.txt` (File editor or Studio Code Server).
7. Cloudflare: new public hostname on the existing tunnel → `http://<hash>-wa-gateway:8099`, plus a WAF rule.
8. Claude: Customize > Connectors > Add custom connector → `https://<hostname>/<secret>/mcp`, no sign-in.

## Adding another WhatsApp account later

WAHA keeps several sessions in one server. For a new person:
create a session (e.g. `second`) in the dashboard and link their phone, create an MCP app for that
session with the scopes they choose, then add an entry under `accounts` in the gateway
(`name: second`, `session: second`, `key: …`). The gateway makes a new secret path for it.
That person adds their own connector in their own Claude account.

## Monitoring (for the daily security check)

Everything below is read-only for a check that has the Home Assistant connector.

- **Sensor `sensor.whatsapp_gateway`**: state `ok` or `waha_unreachable`. Attributes (reset at midnight):
  `accepted_today`, `accepted_by_account`, `rejected_today`, `rejected_by_reason`,
  `tools_called_today` (`account:tool`), `last_rejected_at`, `last_rejected_reason`, `started_at`.
  - `rejected_by_reason.valid_path_from_blocked_ip` > 0 means a secret path is being used from an
    address outside the allow-list: the path has leaked; rotate it.
  - `tools_called_today` with a send/delete tool means a key has more scopes than intended.
- **Sensor `sensor.whatsapp_<account>_session`**: WAHA session status (`WORKING`, `SCAN_QR_CODE`,
  `PASSKEY_REQUIRED`, `FAILED`, `STOPPED`…). Anything but `WORKING` needs a look.
- **App logs** (`app:<hash>_wa_gateway`): lines start with `GATEWAY ACCEPT`, `GATEWAY REJECT`,
  `GATEWAY BLOCKED_TOOL`, `GATEWAY SESSION`, `GATEWAY UPSTREAM_ERROR`, and one `GATEWAY DAILY`
  summary at midnight. No message content, keys or secret paths are logged.
- **Versions** for vulnerability matching: the WAHA app version is `<waha version>-<build>`
  (e.g. `2026.11.1-1`); watch github.com/devlikeapro/waha releases and advisories.
  The gateway uses Python 3.13 and aiohttp 3.14.5.
- **Cloudflare**: firewall events for the gateway hostname (blocked/challenged requests).
