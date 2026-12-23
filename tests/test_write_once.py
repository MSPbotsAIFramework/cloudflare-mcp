"""Writes are sent once, never redirected; unknown outcomes say so and are not retryable (both clients)."""
import json

import httpx
import pytest
from fastmcp import FastMCP

from cloudflare_mcp.client import CloudflareClient
from cloudflare_mcp.generated_client import GeneratedClient
from cloudflare_mcp.tools import cache, dns, generated

CREATE_DNS = "cloudflare_dns_records_for_a_zone_create_dns_record"
PATCH_DNS = "cloudflare_dns_records_for_a_zone_patch_dns_record"
LIST_DNS = "cloudflare_dns_records_for_a_zone_list_dns_records"
BASE = "https://api.cloudflare.com/client/v4"
UNKNOWN = "may already have been carried out"
STATE = {"handler": None}


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def fast(*a, **k):
        return None

    monkeypatch.setattr("cloudflare_mcp.generated_client.asyncio.sleep", fast)
    monkeypatch.setattr("cloudflare_mcp.client.asyncio.sleep", fast)


def _http():
    return httpx.AsyncClient(transport=httpx.MockTransport(lambda r: STATE["handler"](r)), base_url=BASE)


GEN = FastMCP("g")
generated.register(GEN, lambda: GeneratedClient("secret-tok", http_client=_http()), check_grant=lambda n: True,
                   served=("read", "restricted_read", "write", "high_risk"))
HAND = FastMCP("h")
dns.register(HAND, lambda: CloudflareClient("secret-tok", http_client=_http()))
cache.register(HAND, lambda: CloudflareClient("secret-tok", http_client=_http()))

CALLS = {
    "gen_create": (GEN, CREATE_DNS, {"zone_id": "z", "body": {"type": "A", "name": "a", "content": "1.2.3.4"}}),
    "gen_patch": (GEN, PATCH_DNS, {"zone_id": "z", "dns_record_id": "r", "body": {"ttl": 60}}),
    "dns_create": (HAND, "cloudflare_create_dns_record", {"zone_id": "z", "type": "A", "name": "a", "content": "1.2.3.4"}),
    "dns_update": (HAND, "cloudflare_update_dns_record", {"zone_id": "z", "record_id": "r", "ttl": 60}),
    "dns_delete": (HAND, "cloudflare_delete_dns_record", {"zone_id": "z", "record_id": "r"}),
    "purge": (HAND, "cloudflare_purge_cache", {"zone_id": "z", "mode": "everything"}),
}


async def run(key, handler):
    STATE["handler"] = handler
    app, name, args = CALLS[key]
    tools = await app.get_tools()
    res = await tools[name].run(args)
    return json.loads(res.content[0].text)


def counting(make):
    n = []

    def handler(req):
        n.append(req)
        return make(req)

    return n, handler


def _raise(exc):
    def f(req):
        raise exc

    return f


UNKNOWN_CASES = {
    "500": lambda r: httpx.Response(500, json={"success": False, "errors": [{"code": 1, "message": "internal detail"}]}),
    "502": lambda r: httpx.Response(502, text="bad gateway"),
    "timeout": _raise(httpx.ReadTimeout("slow")),
    "connect": _raise(httpx.ConnectError("boom")),
    "redirect": lambda r: httpx.Response(302, headers={"Location": "https://evil.example/x"}),
    "non_json": lambda r: httpx.Response(200, text="<html>ok</html>", headers={"content-type": "text/html"}),
    "empty": lambda r: httpx.Response(200),
}


@pytest.mark.parametrize("key", list(CALLS))
@pytest.mark.parametrize("case", list(UNKNOWN_CASES))
async def test_unknown_outcome_sent_once(key, case):
    n, handler = counting(UNKNOWN_CASES[case])
    out = await run(key, handler)
    assert len(n) == 1
    assert UNKNOWN in out["error"]["message"] and out["error"]["retryable"] is False
    assert "secret-tok" not in json.dumps(out) and "internal detail" not in json.dumps(out)


@pytest.mark.parametrize("key", list(CALLS))
async def test_429_not_carried_out_retryable(key):
    n, handler = counting(lambda r: httpx.Response(429, json={"success": False, "errors": [{"code": 971, "message": "rate"}]}))
    out = await run(key, handler)
    msg = out["error"]["message"]
    assert "Not carried out" in msg and "Nothing was changed" in msg and out["error"]["retryable"] is True
    assert 1 <= len(n) <= 4


@pytest.mark.parametrize("key", list(CALLS))
@pytest.mark.parametrize("status", [400, 403])
async def test_4xx_shows_vendor_reason(key, status):
    n, handler = counting(lambda r: httpx.Response(status, json={"success": False, "errors": [{"code": 9005, "message": "Vendor says no"}]}))
    out = await run(key, handler)
    assert len(n) == 1 and "Vendor says no" in out["error"]["message"] and out["error"]["retryable"] is False


async def test_redirect_is_not_followed():
    hits = []

    def handler(req):
        hits.append(str(req.url))
        if req.url.host == "evil.example":
            return httpx.Response(200, json={"success": True, "result": {}})
        return httpx.Response(307, headers={"Location": "https://evil.example/x"})

    for key in ("gen_create", "dns_delete"):
        hits.clear()
        out = await run(key, handler)
        assert len(hits) == 1 and UNKNOWN in out["error"]["message"]


async def test_read_redirect_is_not_success():
    STATE["handler"] = lambda r: httpx.Response(301, headers={"Location": "https://evil.example/x"})
    tools = await GEN.get_tools()
    out = json.loads((await tools[LIST_DNS].run({"zone_id": "z"})).content[0].text)
    assert "error" in out and out["error"]["retryable"] is False
    tools = await HAND.get_tools()
    out = json.loads((await tools["cloudflare_list_dns_records"].run({"zone_id": "z"})).content[0].text)
    assert "error" in out and out["error"]["retryable"] is False


async def test_get_non_json_body_still_works():
    STATE["handler"] = lambda r: httpx.Response(200, text="plain", headers={"content-type": "text/plain"})
    client = GeneratedClient("secret-tok", http_client=_http())
    assert await client.request("GET", "/zones/z/dns_records/export") == {"content_type": "text/plain", "text": "plain"}


async def test_write_success_still_works():
    STATE["handler"] = lambda r: httpx.Response(200, json={"success": True, "result": {"id": "r"}, "errors": []})
    out = await run("dns_create", STATE["handler"])
    assert "error" not in out


async def test_no_logging_of_url_or_token(caplog):
    caplog.set_level("DEBUG")
    await run("gen_patch", lambda r: httpx.Response(200, json={"success": True, "result": {}}))
    assert "secret-tok" not in caplog.text


def test_httpx_url_logging_is_off():
    import logging
    import cloudflare_mcp.generated_client  # noqa: F401
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
