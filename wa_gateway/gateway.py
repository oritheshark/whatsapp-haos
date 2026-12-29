"""WhatsApp MCP gateway.

Sits between Cloudflare's tunnel and WAHA's built-in MCP server (/mcp).

* Each WhatsApp account gets its own secret path: /<token>/mcp.
  The token picks the account, and the gateway adds that account's
  WAHA app key (scoped, e.g. read-only). Callers never see a WAHA key.
* Only /<token>/mcp is forwarded. Nothing else of WAHA is reachable.
* Optional allow-list of caller IPs (taken from CF-Connecting-IP).
* Optional per-account allow-list of MCP tools.
* Simple per-IP rate limit.
* Logs one line per request (never message content) and publishes
  Home Assistant sensors that a daily security check can read.
"""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import logging
import os
import secrets
import time
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout, web

OPTIONS_PATH = Path(os.environ.get("OPTIONS_PATH", "/data/options.json"))
SECRETS_PATH = Path(os.environ.get("SECRETS_PATH", "/config/secrets.json"))
CONFIG_DIR = Path(os.environ.get("CONFIG_DIR", "/config"))
SUPERVISOR_URL = os.environ.get("SUPERVISOR_URL", "http://supervisor/core/api")
SUPERVISOR_TOKEN = os.environ.get("SUPERVISOR_TOKEN", "")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "8099"))
PUBLISH_EVERY = int(os.environ.get("PUBLISH_EVERY", "300"))
MAX_BODY = 1_000_000

# Headers passed from Claude to WAHA, and from WAHA back to Claude.
REQ_HEADERS = ("content-type", "accept", "mcp-session-id", "mcp-protocol-version", "last-event-id")
RESP_HEADERS = ("content-type", "mcp-session-id", "cache-control")

log = logging.getLogger("gateway")


@dataclass
class Account:
    name: str
    session: str
    key: str
    token: str
    tool_allowlist: frozenset[str]


@dataclass
class Stats:
    day: date = field(default_factory=date.today)
    accepted: Counter = field(default_factory=Counter)  # per account
    rejected: Counter = field(default_factory=Counter)  # per reason
    tools: Counter = field(default_factory=Counter)  # "account:tool"
    last_accepted_at: str | None = None
    last_rejected_at: str | None = None
    last_rejected_reason: str | None = None

    def roll(self) -> None:
        today = date.today()
        if today != self.day:
            log.info(
                "GATEWAY DAILY date=%s accepted=%s rejected=%s tools=%s",
                self.day.isoformat(), dict(self.accepted), dict(self.rejected), dict(self.tools),
            )
            self.day = today
            self.accepted.clear()
            self.rejected.clear()
            self.tools.clear()


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def load_options() -> dict:
    return json.loads(OPTIONS_PATH.read_text())


def load_accounts(opts: dict) -> list[Account]:
    """Builds accounts and keeps one secret token per account name in secrets.json."""
    stored: dict[str, str] = {}
    if SECRETS_PATH.exists():
        stored = json.loads(SECRETS_PATH.read_text())
    accounts: list[Account] = []
    seen: set[str] = set()
    for raw in opts.get("accounts", []):
        name = raw["name"]
        if name in seen:
            raise SystemExit(f"duplicate account name: {name}")
        seen.add(name)
        if not raw.get("key"):
            log.warning("account %s has no WAHA app key yet; it is skipped", name)
            continue
        token = stored.get(name) or secrets.token_urlsafe(32)
        stored[name] = token
        accounts.append(
            Account(
                name=name,
                session=raw.get("session") or "default",
                key=raw["key"],
                token=token,
                tool_allowlist=frozenset(raw.get("tool_allowlist") or []),
            )
        )
    # Tokens of removed accounts are dropped, so their URLs stop working.
    stored = {a.name: a.token for a in accounts}
    SECRETS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SECRETS_PATH.write_text(json.dumps(stored))
    os.chmod(SECRETS_PATH, 0o600)
    return accounts


def write_connector_urls(accounts: list[Account]) -> None:
    """Writes the secret paths to the app's config folder (not to the log)."""
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        path = CONFIG_DIR / "connector_urls.txt"
        lines = [
            "# Secret connector paths. Put your tunnel hostname in front, e.g.",
            "# https://wa.example.com/<path>",
            "# To rotate a path: delete that account in secrets.json (same folder) and restart the app.",
            "",
        ]
        lines += [f"{a.name}: /{a.token}/mcp" for a in accounts]
        path.write_text("\n".join(lines) + "\n")
        os.chmod(path, 0o600)
    except OSError as err:  # config folder not mapped (e.g. in tests)
        log.warning("could not write connector_urls.txt: %s", err)


class Gateway:
    def __init__(self, opts: dict, accounts: list[Account]):
        self.waha_url = opts["waha_url"].rstrip("/")
        # WAHA's self-signed certificate can't be verified; the link stays inside
        # Home Assistant's internal network. Set waha_verify_tls with a real certificate.
        self.ssl = None if opts.get("waha_verify_tls", False) else False
        self.accounts = accounts
        self.cidrs = [ipaddress.ip_network(c, strict=False) for c in opts.get("allowed_cidrs", [])]
        self.rpm = int(opts.get("requests_per_minute", 60))
        self.hits: dict[str, deque] = defaultdict(deque)
        self.stats = Stats()
        self.session_status: dict[str, str] = {}
        self.waha_up: bool | None = None
        self.started_at = now_iso()
        self.http: ClientSession | None = None

    # ---- checks -------------------------------------------------------

    def client_ip(self, request: web.Request) -> str:
        return request.headers.get("CF-Connecting-IP") or request.remote or "unknown"

    def ip_allowed(self, ip: str) -> bool:
        if not self.cidrs:
            return True
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return False
        return any(addr in net for net in self.cidrs)

    def rate_ok(self, ip: str) -> bool:
        window = self.hits[ip]
        now = time.monotonic()
        while window and now - window[0] > 60:
            window.popleft()
        if len(window) >= self.rpm:
            return False
        window.append(now)
        return True

    def find_account(self, path: str) -> Account | None:
        parts = path.strip("/").split("/")
        if len(parts) != 2 or parts[1] != "mcp":
            return None
        token = parts[0]
        found = None
        for acc in self.accounts:  # compare against all, in constant time
            if hmac.compare_digest(acc.token.encode(), token.encode()):
                found = acc
        return found

    def reject(self, request: web.Request, ip: str, reason: str, status: int) -> web.Response:
        self.stats.roll()
        self.stats.rejected[reason] += 1
        self.stats.last_rejected_at = now_iso()
        self.stats.last_rejected_reason = reason
        # Never log the path itself. A valid secret path from a blocked IP means the path leaked.
        acc = self.find_account(request.path)
        log.warning(
            "GATEWAY REJECT reason=%s ip=%s method=%s valid_path_for=%s ua=%r",
            reason, ip, request.method, acc.name if acc else "none", request.headers.get("User-Agent", "")[:60],
        )
        if acc is not None and reason == "ip_not_allowed":
            self.stats.rejected["valid_path_from_blocked_ip"] += 1
        return web.Response(status=status, text="Not found" if status == 404 else "Forbidden")

    # ---- main handler -------------------------------------------------

    async def handle(self, request: web.Request) -> web.StreamResponse:
        ip = self.client_ip(request)
        if not self.ip_allowed(ip):
            return self.reject(request, ip, "ip_not_allowed", 403)
        if not self.rate_ok(ip):
            return self.reject(request, ip, "rate_limited", 429)
        acc = self.find_account(request.path)
        if acc is None:
            return self.reject(request, ip, "unknown_path", 404)
        if request.method not in ("GET", "POST", "DELETE"):
            return self.reject(request, ip, "method_not_allowed", 405)

        body = b""
        rpc_methods: list[str] = []
        tools: list[str] = []
        if request.method == "POST":
            if request.content_length and request.content_length > MAX_BODY:
                return self.reject(request, ip, "body_too_large", 413)
            body = await request.content.read(MAX_BODY + 1)
            if len(body) > MAX_BODY:
                return self.reject(request, ip, "body_too_large", 413)
            try:
                payload = json.loads(body) if body else None
            except ValueError:
                return self.reject(request, ip, "bad_json", 400)
            msgs = payload if isinstance(payload, list) else [payload]
            for msg in msgs:
                if not isinstance(msg, dict):
                    continue
                method = str(msg.get("method", ""))
                if method:
                    rpc_methods.append(method)
                if method == "tools/call":
                    name = str((msg.get("params") or {}).get("name", ""))
                    tools.append(name)
                    if acc.tool_allowlist and name not in acc.tool_allowlist:
                        self.reject(request, ip, "tool_not_allowed", 403)
                        log.warning("GATEWAY BLOCKED_TOOL account=%s tool=%s", acc.name, name)
                        return web.json_response(
                            {
                                "jsonrpc": "2.0",
                                "id": msg.get("id"),
                                "error": {"code": -32601, "message": f"Tool '{name}' is not allowed by the gateway"},
                            },
                            status=200,
                        )

        self.stats.roll()
        self.stats.accepted[acc.name] += 1
        self.stats.last_accepted_at = now_iso()
        for t in tools:
            self.stats.tools[f"{acc.name}:{t}"] += 1
        log.info(
            "GATEWAY ACCEPT account=%s ip=%s method=%s rpc=%s tools=%s",
            acc.name, ip, request.method, ",".join(rpc_methods) or "-", ",".join(tools) or "-",
        )
        return await self.forward(request, acc, body)

    async def forward(self, request: web.Request, acc: Account, body: bytes) -> web.StreamResponse:
        assert self.http is not None
        headers = {k: v for k, v in request.headers.items() if k.lower() in REQ_HEADERS}
        headers["X-Api-Key"] = acc.key
        try:
            upstream = await self.http.request(
                request.method, f"{self.waha_url}/mcp", headers=headers, data=body or None, ssl=self.ssl
            )
        except Exception as err:  # noqa: BLE001
            log.error("GATEWAY UPSTREAM_ERROR account=%s error=%s", acc.name, type(err).__name__)
            return web.Response(status=502, text="WhatsApp server unreachable")
        resp = web.StreamResponse(status=upstream.status)
        for k, v in upstream.headers.items():
            if k.lower() in RESP_HEADERS:
                resp.headers[k] = v
        await resp.prepare(request)
        try:
            async for chunk in upstream.content.iter_any():
                await resp.write(chunk)
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            upstream.release()
        try:
            await resp.write_eof()
        except ConnectionResetError:
            pass
        return resp

    # ---- Home Assistant sensors ----------------------------------------

    async def poll_waha(self) -> None:
        assert self.http is not None
        try:
            async with self.http.get(f"{self.waha_url}/ping", timeout=ClientTimeout(total=10), ssl=self.ssl) as r:
                self.waha_up = r.status == 200
        except Exception:  # noqa: BLE001
            self.waha_up = False
        for acc in self.accounts:
            status = "unknown"
            if self.waha_up:
                try:
                    async with self.http.get(
                        f"{self.waha_url}/api/sessions/{acc.session}",
                        headers={"X-Api-Key": acc.key},
                        timeout=ClientTimeout(total=10),
                        ssl=self.ssl,
                    ) as r:
                        if r.status == 200:
                            status = str((await r.json()).get("status", "unknown"))
                        elif r.status in (401, 403):
                            status = "key_cannot_read_status"
                        elif r.status == 404:
                            status = "session_not_found"
                        else:
                            status = f"http_{r.status}"
                except Exception:  # noqa: BLE001
                    status = "error"
            if self.session_status.get(acc.name) != status:
                log.info("GATEWAY SESSION account=%s session=%s status=%s", acc.name, acc.session, status)
            self.session_status[acc.name] = status

    def sensor_payloads(self) -> dict[str, dict]:
        s = self.stats
        main = {
            "state": "ok" if self.waha_up else "waha_unreachable",
            "attributes": {
                "friendly_name": "WhatsApp MCP gateway",
                "icon": "mdi:shield-lock",
                "started_at": self.started_at,
                "day": s.day.isoformat(),
                "accepted_today": sum(s.accepted.values()),
                "accepted_by_account": dict(s.accepted),
                "rejected_today": sum(s.rejected.values()),
                "rejected_by_reason": dict(s.rejected),
                "tools_called_today": dict(s.tools),
                "last_accepted_at": s.last_accepted_at,
                "last_rejected_at": s.last_rejected_at,
                "last_rejected_reason": s.last_rejected_reason,
                "accounts": [a.name for a in self.accounts],
                "ip_allowlist": [str(c) for c in self.cidrs],
            },
        }
        out = {"sensor.whatsapp_gateway": main}
        for acc in self.accounts:
            out[f"sensor.whatsapp_{acc.name}_session"] = {
                "state": self.session_status.get(acc.name, "unknown"),
                "attributes": {
                    "friendly_name": f"WhatsApp session {acc.name}",
                    "icon": "mdi:whatsapp",
                    "waha_session": acc.session,
                    "tool_allowlist": sorted(acc.tool_allowlist),
                },
            }
        return out

    async def publish(self) -> None:
        if not SUPERVISOR_TOKEN or self.http is None:
            return
        hdrs = {"Authorization": f"Bearer {SUPERVISOR_TOKEN}"}
        for entity, payload in self.sensor_payloads().items():
            try:
                async with self.http.post(
                    f"{SUPERVISOR_URL}/states/{entity}", headers=hdrs, json=payload,
                    timeout=ClientTimeout(total=10),
                ) as r:
                    if r.status >= 300:
                        log.warning("could not update %s: HTTP %s", entity, r.status)
            except Exception as err:  # noqa: BLE001
                log.warning("could not update %s: %s", entity, type(err).__name__)

    async def background(self) -> None:
        while True:
            self.stats.roll()
            await self.poll_waha()
            await self.publish()
            await asyncio.sleep(PUBLISH_EVERY)


def build_app(gw: Gateway, start_background: bool = True) -> web.Application:
    app = web.Application(client_max_size=MAX_BODY + 1)
    app.router.add_route("*", "/{tail:.*}", gw.handle)

    async def on_start(app: web.Application) -> None:
        gw.http = ClientSession(timeout=ClientTimeout(total=None, connect=10))
        if start_background:
            app["bg"] = asyncio.create_task(gw.background())

    async def on_stop(app: web.Application) -> None:
        if "bg" in app:
            app["bg"].cancel()
        if gw.http:
            await gw.http.close()

    app.on_startup.append(on_start)
    app.on_cleanup.append(on_stop)
    return app


def main() -> None:
    opts = load_options()
    level = str(opts.get("log_level", "info")).upper()
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)  # access log would show full tokens
    if "CHANGE-ME" in opts.get("waha_url", ""):
        log.error("Set waha_url to the WAHA app's hostname first (see the docs).")
    accounts = load_accounts(opts)
    write_connector_urls(accounts)
    for a in accounts:
        log.info(
            "GATEWAY ACCOUNT name=%s session=%s path_start=/%s... tool_allowlist=%s",
            a.name, a.session, a.token[:4], sorted(a.tool_allowlist) or "all (WAHA key scopes apply)",
        )
    gw = Gateway(opts, accounts)
    web.run_app(build_app(gw), port=LISTEN_PORT, access_log=None, print=None)


if __name__ == "__main__":
    main()
