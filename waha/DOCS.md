# WAHA (WhatsApp HTTP API)

Runs WAHA with the GOWS engine (no browser, low memory). Session data is kept in the app's
`/data`, so it survives restarts and updates and is included in Home Assistant backups.

## Options

- `api_key` (required, 32+ characters): the master key. Only its SHA-512 hash is passed to WAHA.
  You type it into the dashboard to connect. Never give it to Claude.
  WAHA gets its hash for checking callers, plus the plain key, which it needs for Apps (MCP).
- `dashboard_username`, `dashboard_password` (16+ characters).
- `engine`: keep `GOWS`. It's the engine with passkey pairing.
- `swagger_enabled`: off by default.
- `https` (on by default): serves the dashboard and API over HTTPS on port 3000.
  With `certfile` and `keyfile` empty, the app makes a self-signed certificate once
  (kept in `/data/tls`, valid 10 years). Your browser warns about it the first time;
  compare the fingerprint the app prints in its log, then accept it.
  To use your own certificate instead, put the file names from Home Assistant's
  `/ssl` folder in `certfile` and `keyfile` (e.g. `fullchain.pem`, `privkey.pem`).

## Linking WhatsApp

1. Press **Open Web UI** on this app's page, or open `https://<home-assistant-ip>:3000/dashboard` from a computer at home.
2. Connect to the server with your `api_key`, create session `default`, start it.
3. Scan the QR code: WhatsApp > Settings > Linked devices > Link a device.
4. If the status becomes `PASSKEY_REQUIRED`, install WAHA's browser extension in the same
   browser, open the session and approve with your passkey (phone, Touch ID or security key).
   WAHA's guide: https://waha.devlike.pro/blog/waha-passkey/
5. The status should become `WORKING`.

## Secrets on the settings page

WAHA's own settings page (server environment) would show every WAHA_ setting, keys and
passwords included. This app patches it to show `***` for any name with KEY, PASS, SECRET,
TOKEN, CREDENTIAL or _URL in it. The build stops if a WAHA update changes that code,
so the protection can't silently disappear.

## Network

Port 3000 is open on your home network only. Don't forward it on the router and don't put it
behind the Cloudflare tunnel: the gateway app is the only thing that goes there. After linking,
you can remove the port in the app's Network settings; the gateway reaches WAHA internally.

## Risk

WAHA is an unofficial WhatsApp client. WhatsApp can block numbers that use one.
