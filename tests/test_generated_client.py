"""Offline tests (httpx.MockTransport) for the generated-tool client: envelope slimming, pagination,
Cloudflare errors, retry policy (writes retry only on 429), headers, deepObject query, grant gate."""
import json

import httpx
import pytest
from fastmcp import FastMCP

from cloudflare_mcp.generated_client import GeneratedClient, slim_envelope
from cloudflare_mcp.tools import generated
from cloudflare_mcp.tools.generated_ops import OPS

BY = {o["name"]: o for o in OPS}
LIST_DNS = "cloudflare_dns_records_for_a_zone_list_dns_records"
CREATE_DNS = "cloudflare_dns_records_for_a_zone_create_dns_record"
PATCH_DNS = "cloudflare_dns_records_for_a_zone_patch_dns_record"
LIST_TOKENS = [o for o in OPS if o["method"] == "GET" and o["path"] == "/user/tokens"][0]["name"]


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def fast(*a, **k):
        return None

    monkeypatch.setattr("cloudflare_mcp.generated_client.asyncio.sleep", fast)


_STATE = {"handler": None, "grant": lambda n: True}


def _factory():
    return GeneratedClient("tok", http_client=httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: _STATE["handler"](req)), base_url="https://api.cloudflare.com/client/v4"))


_APP = FastMCP("t")  # registering ~3.6k tools takes seconds: one shared app, handler and grant swapped per test
generated.register(_APP, _factory, check_grant=lambda n: _STATE["grant"](n), served=("read", "restricted_read", "write", "high_risk"))


def make_app(handler, grant=lambda n: True):
    _STATE["handler"], _STATE["grant"] = handler, grant
    return _APP


async def call(app, name, args):
    tools = await app.get_tools()
    res = await tools[name].run(args)
    return json.loads(res.content[0].text)


def test_slim_envelope_keeps_result_and_pagination():
    body = {"result": [{"id": "a"}], "success": True, "errors": [], "messages": [],
            "result_info": {"page": 1, "per_page": 20, "count": 1, "total_count": 41, "total_pages": 3, "extra": 1}}
    assert slim_envelope(body) == {"result": [{"id": "a"}], "result_info": {"page": 1, "per_page": 20, "count": 1, "total_count": 41, "total_pages": 3}, "has_more": True}
    last = slim_envelope({"result": [], "result_info": {"page": 3, "total_pages": 3}, "messages": [{"code": 1, "message": "m", "x": 1}]})
    assert last["has_more"] is False and last["messages"] == [{"code": 1, "message": "m"}]
    assert slim_envelope({"a": 1}) == {"a": 1}


async def test_list_sends_query_and_returns_slim_envelope():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"result": [{"id": "r1", "name": "x.example"}], "success": True, "errors": [], "messages": [],
                                         "result_info": {"page": 2, "per_page": 5, "count": 1, "total_count": 11, "total_pages": 3}})

    out = await call(make_app(handler), LIST_DNS, {"zone_id": "z1", "page": 2, "per_page": 5})
    req = seen[0]
    assert req.method == "GET" and req.url.path == "/client/v4/zones/z1/dns_records"
    assert req.url.params["page"] == "2" and req.url.params["per_page"] == "5"
    assert req.headers["Authorization"] == "Bearer tok"
    assert out["result"] == [{"id": "r1", "name": "x.example"}]
    assert out["result_info"]["total_pages"] == 3 and out["has_more"] is True
    assert "success" not in out and "errors" not in out and "messages" not in out


async def test_write_body_and_confirm():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"result": {"id": "n1"}, "success": True, "errors": [], "messages": []})

    app = make_app(handler)
    body = {"type": "A", "name": "a.example.com", "content": "198.51.100.4", "ttl": 1}
    assert (await call(app, CREATE_DNS, {"zone_id": "z", "body": body}))["error"]["code"] == "invalid_argument"  # no confirm
    assert not seen
    out = await call(app, CREATE_DNS, {"zone_id": "z", "body": body, "confirm": True})
    assert out == {"result": {"id": "n1"}}
    assert seen[0].method == "POST" and json.loads(seen[0].content) == body


async def test_cloudflare_errors_are_kept():
    def handler(req):
        return httpx.Response(400, json={"success": False, "errors": [{"code": 9005, "message": "Content for A record is invalid"}], "messages": [], "result": None})

    out = await call(make_app(handler), CREATE_DNS, {"zone_id": "z", "body": {"type": "A"}, "confirm": True})
    err = out["error"]
    assert err["code"] == "invalid_argument" and err["http_status"] == 400 and err["retryable"] is False
    assert err["message"] == "Content for A record is invalid"
    assert err["cloudflare_errors"] == [{"code": 9005, "message": "Content for A record is invalid"}]


async def test_success_false_with_200_is_an_error():
    def handler(req):
        return httpx.Response(200, json={"success": False, "errors": [{"code": 1003, "message": "bad zone"}], "result": None})

    out = await call(make_app(handler), LIST_DNS, {"zone_id": "z"})
    assert out["error"]["cloudflare_errors"][0]["code"] == 1003


async def test_write_5xx_is_not_retried_and_message_is_generic():
    n = []

    def handler(req):
        n.append(1)
        return httpx.Response(500, json={"success": False, "errors": [{"code": 1, "message": "internal detail"}]})

    out = await call(make_app(handler), PATCH_DNS, {"zone_id": "z", "dns_record_id": "r", "body": {"ttl": 60}, "confirm": True})
    assert len(n) == 1  # a write must never be re-sent after a 5xx
    assert out["error"]["http_status"] == 500 and out["error"]["retryable"] is False
    assert "Verify before retrying" in out["error"]["message"]


async def test_write_429_is_retried_then_succeeds():
    n = []

    def handler(req):
        n.append(1)
        if len(n) < 3:
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"success": False, "errors": [{"code": 971, "message": "rate"}]})
        return httpx.Response(200, json={"result": {"id": "r"}, "success": True})

    out = await call(make_app(handler), PATCH_DNS, {"zone_id": "z", "dns_record_id": "r", "body": {"ttl": 60}, "confirm": True})
    assert len(n) == 3 and out == {"result": {"id": "r"}}


async def test_read_5xx_is_retried_and_reported_retryable():
    n = []

    def handler(req):
        n.append(1)
        return httpx.Response(503, json={"success": False, "errors": [{"code": 1, "message": "down"}]})

    out = await call(make_app(handler), LIST_DNS, {"zone_id": "z"})
    assert len(n) == 4 and out["error"]["retryable"] is True and out["error"]["http_status"] == 503


async def test_write_network_error_is_not_retried():
    n = []

    def handler(req):
        n.append(1)
        raise httpx.ConnectError("boom")

    out = await call(make_app(handler), PATCH_DNS, {"zone_id": "z", "dns_record_id": "r", "body": {"ttl": 60}, "confirm": True})
    assert len(n) == 1 and out["error"]["code"] == "upstream_error"


async def test_unauthorized_and_not_found_map():
    for status, code in ((401, "unauthorized"), (403, "unauthorized"), (404, "not_found")):
        out = await call(make_app(lambda req, s=status: httpx.Response(s, json={"success": False, "errors": [{"code": 10000, "message": "nope"}]})), LIST_DNS, {"zone_id": "z"})
        assert out["error"]["code"] == code and out["error"]["http_status"] == status


async def test_header_param_and_array_boolean_query():
    ops = [o for o in OPS if any(p["loc"] == "header" for p in o["params"]) and o["method"] == "GET"]
    op = ops[0]
    hp = next(p for p in op["params"] if p["loc"] == "header")
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"result": {}, "success": True})

    args = {p["py"]: "v" for p in op["params"] if p["req"]}
    args[hp["py"]] = "hv"
    await call(make_app(handler), op["name"], args)
    assert seen[0].headers[hp["wire"]] == "hv"
    bop = next(o for o in OPS if o["method"] == "GET" and any(p["loc"] == "query" and p["type"] == "array" and p["item"] == "boolean" for p in o["params"]))
    bp = next(p for p in bop["params"] if p["loc"] == "query" and p["type"] == "array" and p["item"] == "boolean")
    args = {p["py"]: ("CA" if p.get("enum") else "v") for p in bop["params"] if p["req"] and p["type"] == "string"}
    for p in bop["params"]:
        if p["req"] and p["enum"]:
            args[p["py"]] = p["enum"][0]
    args[bp["py"]] = [True, False]
    seen.clear()
    await call(make_app(handler), bop["name"], args)
    assert seen[0].url.params.get_list(bp["wire"]) == ["true", "false"]


async def test_non_json_response_is_wrapped():
    def handler(req):
        return httpx.Response(200, text=";; BIND\nexample.com. 300 IN A 1.2.3.4\n", headers={"content-type": "text/plain"})

    app = make_app(handler)
    name = next(o["name"] for o in OPS if o["path"] == "/zones/{zone_id}/dns_records/export")
    out = await call(app, name, {"zone_id": "z"})
    assert out["content_type"] == "text/plain" and "BIND" in out["text"]


async def test_token_listing_is_restricted_and_gated():
    assert BY[LIST_TOKENS]["cls"] == "restricted_read"
    app = make_app(lambda r: httpx.Response(200, json={"result": []}), grant=lambda n: False)
    assert (await call(app, LIST_TOKENS, {}))["error"]["code"] == "unauthorized"


async def test_default_server_registers_only_hand_written_tools_and_grant_registers_all():
    from cloudflare_mcp.server import build_mcp

    base = set((await build_mcp().get_tools()))
    assert not any(n.startswith("cloudflare_dns_records_for_a_zone") for n in base)
    full = await build_mcp(check_grant=lambda n: True).get_tools()
    reads = [o for o in OPS if o["cls"] == "read"]  # only plain reads are registered (SERVED)
    assert len(full) == len(base) + len(reads)
    assert all(full[o["name"]].meta["requiresExplicitGrant"] is True for o in reads[:50])
    assert not any(o["name"] in full for o in OPS if o["cls"] != "read")
    assert not set(BY) & base  # generated names never shadow the existing hand-written tools


def test_classification_of_sensitive_operations():
    def cls(method, path):
        return next(o["cls"] for o in OPS if o["method"] == method and o["path"] == path)

    assert cls("PATCH", "/zones/{zone_id}/dns_records/{dns_record_id}") == "high_risk"
    assert cls("PUT", "/zones/{zone_id}/dns_records/{dns_record_id}") == "high_risk"
    assert cls("POST", "/zones/{zone_id}/dns_records") == "high_risk"  # creating DNS/firewall/access/ruleset objects is as risky as PUT/PATCH/DELETE
    for path in ("/zones/{zone_id}/dns_records/batch", "/zones/{zone_id}/pagerules", "/accounts/{account_id}/cfd_tunnel",
                 "/accounts/{account_id}/access/apps", "/accounts/{account_id}/gateway/rules", "/zones/{zone_id}/rulesets",
                 "/zones/{zone_id}/custom_hostnames", "/zones/{zone_id}/firewall/access_rules/rules"):
        assert cls("POST", path) == "high_risk", path
    # PII / session / access-credential reads are restricted_read
    for path in ("/accounts/{account_id}/access/user_populations/{user_population_id}/users", "/accounts/{account_id}/gateway/audit_ssh_settings",
                 "/accounts/{account_id}/alerting/v3/destinations/webhooks", "/zones/{zone_id}/session_identifier"):
        assert cls("GET", path) == "restricted_read", path
    # operations whose responses carry no secret are generated (checked against the spec response schemas)
    assert cls("GET", "/accounts/{account_id}/challenges/widgets") in ("read", "restricted_read")
    assert cls("DELETE", "/accounts/{account_id}/secondary_dns/tsigs/{tsig_id}") == "high_risk"
    assert cls("POST", "/accounts/{account_id}/gateway/audit_ssh_settings/rotate_seed") == "high_risk"
    assert cls("POST", "/accounts/{account_id}/cws/basic-auth-credentials/{credential_id}/secrets") == "high_risk"
    for path in ("/accounts/{account_id}/cloudforce-one/v2/collections", "/accounts/{account_id}/media/watermarks", "/accounts/{account_id}/stream/watermarks"):
        assert cls("POST", path) in ("write", "high_risk"), path
    assert cls("DELETE", "/accounts/{account_id}/access/apps/{app_id}") == "high_risk"
    assert cls("PUT", "/accounts/{account_id}/workers/scripts/{script_name}/secrets") == "high_risk"
    assert cls("DELETE", "/zones/{zone_id}") == "high_risk"
    assert cls("POST", "/zones/{zone_id}/purge_cache") == "high_risk"
    # operations that return secret/token plaintext are not generated at all
    paths = {(o["method"], o["path"]) for o in OPS}
    assert ("POST", "/user/tokens") not in paths and ("POST", "/accounts/{account_id}/tokens") not in paths
    assert ("GET", "/accounts/{account_id}/cfd_tunnel/{tunnel_id}/token") not in paths


def test_json_branch_operations_and_enums_are_generated():
    paths = {(o["method"], o["path"]): o for o in OPS}
    for key in (("POST", "/accounts/{account_id}/browser-run/script"), ("POST", "/accounts/{account_id}/browser-run/script/{session_id}"),
                ("GET", "/accounts/{account_id}/workflows/{workflow_name}/instances/{instance_id}/step"),
                ("POST", "/accounts/{account_id}/cloudforce-one/v2/brand-protection/letter/generate")):
        assert key in paths, key
    assert ("POST", "/accounts/{account_id}/browser-run/screenshot") not in paths  # JSON branch carries no payload (binary image)
    wm = paths[("POST", "/accounts/{account_id}/stream/watermarks")]
    assert wm["body"]["kind"] == "json"
    # enums are kept (null stripped from nullable enums; large enums up to 120 values are no longer dropped)
    st = next(p for p in next(o for o in OPS if o["oid"] == "email_security_list_domains" or o["path"].endswith("/email-security/domains") and o["method"] == "GET")["params"] if p["wire"] == "status")
    assert st["enum"] and None not in st["enum"]
    qt = next(p for o in OPS if "/radar/dns/summary/" in o["path"] or o["path"].endswith("/radar/dns/timeseries") for p in o["params"] if p["wire"] == "queryType")
    assert qt["enum"] and "AAAA" in qt["enum"]
    sb = next(p for o in OPS if o["path"] == "/accounts/{account_id}/cloudforce-one/events" and o["method"] == "GET" for p in o["params"] if p["wire"] == "searchBranches")
    assert sb["type"] == "string" and "JSON-encoded" in sb["desc"]


async def test_accept_json_header_and_multipart_file_parts():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"result": {}, "success": True})

    c = GeneratedClient("tok", http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://api.cloudflare.com/client/v4"))
    await c.request("GET", "/zones")
    assert seen[0].headers["Accept"] == "application/json"
    await c.request("PUT", "/accounts/a/workers/scripts/s", multipart_body={
        "metadata": {"content": {"main_module": "w.js"}, "content_type": "application/json"},
        "w.js": {"content": "export default {}", "filename": "w.js", "content_type": "application/javascript+module"},
        "flag": True, "plain": "x"})
    body = seen[1].content.decode()
    assert 'name="w.js"; filename="w.js"' in body and "application/javascript+module" in body
    assert 'name="metadata"' in body and "application/json" in body and '{"main_module": "w.js"}' in body
    assert 'name="flag"' in body and "\r\ntrue\r\n" in body and 'name="plain"' in body
