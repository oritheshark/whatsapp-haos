import json
import sys
from pathlib import Path

import pytest
from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gateway  # noqa: E402

ANTHROPIC_IP = "160.79.104.10"


@pytest.fixture
async def fake_waha(aiohttp_server):
    seen = []

    async def mcp(request):
        seen.append({
            "method": request.method,
            "key": request.headers.get("X-Api-Key"),
            "auth": request.headers.get("Authorization"),
            "cookie": request.headers.get("Cookie"),
            "session_hdr": request.headers.get("Mcp-Session-Id"),
            "body": await request.read(),
        })
        if request.headers.get("Accept", "").startswith("text/event-stream"):
            resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Mcp-Session-Id": "s1"})
            await resp.prepare(request)
            await resp.write(b"event: message\ndata: {\"ok\":1}\n\n")
            await resp.write_eof()
            return resp
        return web.json_response({"jsonrpc": "2.0", "id": 1, "result": {}}, headers={"Mcp-Session-Id": "s1"})

    async def ping(request):
        return web.Response(text="pong")

    async def session(request):
        if request.headers.get("X-Api-Key") != "ori-read-key":
            return web.Response(status=403)
        return web.json_response({"name": request.match_info["name"], "status": "WORKING"})

    async def other(request):
        seen.append({"other": request.path})
        return web.Response(text="should never be reached")

    app = web.Application()
    app.router.add_route("*", "/mcp", mcp)
    app.router.add_get("/ping", ping)
    app.router.add_get("/api/sessions/{name}", session)
    app.router.add_route("*", "/{tail:.*}", other)
    server = await aiohttp_server(app)
    server.seen = seen
    return server


@pytest.fixture
async def gw_client(aiohttp_client, fake_waha, tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "SECRETS_PATH", tmp_path / "secrets.json")
    monkeypatch.setattr(gateway, "CONFIG_DIR", tmp_path / "config")
    opts = {
        "waha_url": str(fake_waha.make_url("")),
        "accounts": [
            {"name": "ori", "session": "default", "key": "ori-read-key", "tool_allowlist": []},
            {"name": "rivka", "session": "rivka", "key": "rivka-key", "tool_allowlist": ["chats-get-messages"]},
            {"name": "nokey", "session": "x", "key": "", "tool_allowlist": []},
        ],
        "allowed_cidrs": ["160.79.104.0/21"],
        "requests_per_minute": 5,
    }
    accounts = gateway.load_accounts(opts)
    gateway.write_connector_urls(accounts)
    gw = gateway.Gateway(opts, accounts)
    client = await aiohttp_client(gateway.build_app(gw, start_background=False))
    client.gw = gw
    client.tokens = {a.name: a.token for a in accounts}
    client.tmp = tmp_path
    return client


def hdr(ip=ANTHROPIC_IP, **extra):
    h = {"CF-Connecting-IP": ip, "Content-Type": "application/json", "Accept": "application/json"}
    h.update(extra)
    return h


async def test_accounts_without_key_skipped_and_urls_written(gw_client):
    assert set(gw_client.tokens) == {"ori", "rivka"}
    text = (gw_client.tmp / "config" / "connector_urls.txt").read_text()
    assert f"ori: /{gw_client.tokens['ori']}/mcp" in text
    stored = json.loads((gw_client.tmp / "secrets.json").read_text())
    assert stored == gw_client.tokens


async def test_tokens_are_stable_across_restarts(gw_client, tmp_path):
    opts = {"accounts": [{"name": "ori", "session": "default", "key": "k", "tool_allowlist": []}]}
    again = gateway.load_accounts(opts)
    assert again[0].token == gw_client.tokens["ori"]


async def test_forwards_with_account_key_and_strips_caller_credentials(gw_client, fake_waha):
    t = gw_client.tokens["ori"]
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    r = await gw_client.post(
        f"/{t}/mcp", json=body,
        headers=hdr(Authorization="Bearer evil", Cookie="a=b", **{"X-Api-Key": "attacker", "Mcp-Session-Id": "s1"}),
    )
    assert r.status == 200
    assert r.headers["Mcp-Session-Id"] == "s1"
    call = fake_waha.seen[-1]
    assert call["key"] == "ori-read-key"
    assert call["auth"] is None and call["cookie"] is None
    assert call["session_hdr"] == "s1"
    assert json.loads(call["body"]) == body


async def test_each_account_gets_its_own_key(gw_client, fake_waha):
    t = gw_client.tokens["rivka"]
    await gw_client.post(f"/{t}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}, headers=hdr())
    assert fake_waha.seen[-1]["key"] == "rivka-key"


async def test_sse_stream_passes_through(gw_client):
    t = gw_client.tokens["ori"]
    r = await gw_client.get(f"/{t}/mcp", headers=hdr(Accept="text/event-stream"))
    assert r.status == 200
    assert r.headers["Content-Type"].startswith("text/event-stream")
    assert b"data:" in await r.read()


@pytest.mark.parametrize("path", ["/", "/mcp", "/api/sessions", "/dashboard", "/wrongtoken/mcp", "/x/y/mcp"])
async def test_unknown_paths_rejected_and_never_reach_waha(gw_client, fake_waha, path):
    r = await gw_client.get(path, headers=hdr())
    assert r.status == 404
    assert not any("other" in s for s in fake_waha.seen)
    assert gw_client.gw.stats.rejected["unknown_path"] >= 1


async def test_token_of_one_account_with_extra_path_rejected(gw_client):
    t = gw_client.tokens["ori"]
    r = await gw_client.get(f"/{t}/api/sessions", headers=hdr())
    assert r.status == 404


async def test_ip_outside_allowlist_rejected(gw_client):
    t = gw_client.tokens["ori"]
    r = await gw_client.post(f"/{t}/mcp", json={}, headers=hdr(ip="8.8.8.8"))
    assert r.status == 403
    assert gw_client.gw.stats.rejected["ip_not_allowed"] == 1
    assert gw_client.gw.stats.rejected["valid_path_from_blocked_ip"] == 1


async def test_missing_cf_header_falls_back_to_peer_ip_and_is_rejected(gw_client):
    t = gw_client.tokens["ori"]
    r = await gw_client.post(f"/{t}/mcp", json={}, headers={"Content-Type": "application/json"})
    assert r.status == 403


async def test_tool_allowlist_blocks_other_tools(gw_client, fake_waha):
    t = gw_client.tokens["rivka"]
    before = len(fake_waha.seen)
    r = await gw_client.post(
        f"/{t}/mcp",
        json={"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "chats-send-text", "arguments": {}}},
        headers=hdr(),
    )
    data = await r.json()
    assert data["id"] == 7 and data["error"]["code"] == -32601
    assert len(fake_waha.seen) == before
    r = await gw_client.post(
        f"/{t}/mcp",
        json={"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "chats-get-messages"}},
        headers=hdr(),
    )
    assert r.status == 200 and len(fake_waha.seen) == before + 1
    assert gw_client.gw.stats.tools["rivka:chats-get-messages"] == 1


async def test_rate_limit(gw_client):
    t = gw_client.tokens["ori"]
    codes = []
    for _ in range(7):
        r = await gw_client.post(f"/{t}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=hdr(ip="160.79.104.20"))
        codes.append(r.status)
    assert codes[:5] == [200] * 5 and codes[5:] == [429, 429]


async def test_bad_method_and_bad_json(gw_client):
    t = gw_client.tokens["ori"]
    r = await gw_client.put(f"/{t}/mcp", data=b"{}", headers=hdr())
    assert r.status == 405
    r = await gw_client.post(f"/{t}/mcp", data=b"{not json", headers=hdr())
    assert r.status == 400


async def test_body_too_large(gw_client):
    t = gw_client.tokens["ori"]
    r = await gw_client.post(f"/{t}/mcp", data=b"x" * (gateway.MAX_BODY + 10), headers=hdr())
    assert r.status in (413,)


async def test_session_status_and_sensors(gw_client):
    gw = gw_client.gw
    await gw.poll_waha()
    assert gw.waha_up is True
    assert gw.session_status == {"ori": "WORKING", "rivka": "key_cannot_read_status"}
    sensors = gw.sensor_payloads()
    assert sensors["sensor.whatsapp_gateway"]["state"] == "ok"
    assert sensors["sensor.whatsapp_ori_session"]["state"] == "WORKING"
    # no secret ever appears in what Home Assistant gets
    dumped = json.dumps(sensors)
    for secret in ["ori-read-key", "rivka-key", *gw_client.tokens.values()]:
        assert secret not in dumped


async def test_logs_never_contain_tokens_or_keys(gw_client, caplog):
    caplog.set_level("INFO")
    t = gw_client.tokens["ori"]
    await gw_client.post(f"/{t}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=hdr())
    await gw_client.get(f"/{t}x/mcp", headers=hdr())
    # Only the gateway's own logger; the test server's access log is off in production (access_log=None).
    text = "\n".join(r.getMessage() for r in caplog.records if r.name == "gateway")
    assert t not in text and "ori-read-key" not in text
    assert "GATEWAY ACCEPT account=ori" in text and "GATEWAY REJECT reason=unknown_path" in text
