## 2026.11.1-8
- The dashboard settings page (server environment) shows *** for keys, passwords, tokens and URLs instead of their values.

## 2026.11.1-7
- HTTPS on by default on port 3000: self-signed certificate made once, or your own from /ssl (certfile/keyfile). Open Web UI uses https.

## 2026.11.1-6
- Open Web UI button on the app page opens the WAHA dashboard.

## 2026.11.1-5
- Stop WAHA from printing a generated Swagger login to the log: set a random one that is never printed.

## 2026.11.1-4
- Fix start: run a local Redis inside the app (WAHA Apps/MCP need it). Use app_config map type.

## 2026.11.1-3
- Fix start: pass WAHA_API_KEY_PLAIN, which WAHA needs when Apps (MCP) are on.

## 2026.11.1-2
- Build change only (base image set in the Dockerfile; build.yaml removed). No need to update if 2026.11.1-1 runs.

## 2026.11.1-1
- First version: WAHA 2026.11.1, GOWS engine, hashed API key, session data in /data.
