# Copyright 2026 MSPbots.ai
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Generated tools ship switched off: listed and run only for requests that carry the explicit header.

Everything is offline: httpx.AsyncClient.send is replaced, nothing reaches the vendor.
"""
import asyncio
import json

import httpx
import pytest
from starlette.testclient import TestClient

from cloudflare_mcp import __main__ as entry
from cloudflare_mcp.server import build_app, build_mcp
from cloudflare_mcp.tools import explicit
from cloudflare_mcp.tools.generated_ops import OPS

OPEN = {explicit.HEADER: "1"}
CREDS = {"X-Cloudflare-Api-Token": "tok"}


def _result(response):
    if response.headers["content-type"].startswith("text/event-stream"):  # the transport answers as one SSE message
        data = [line[6:] for line in response.text.splitlines() if line.startswith("data: ")]
        return json.loads(data[-1])["result"]
    return response.json()["result"]


@pytest.fixture
def rpc(monkeypatch):
    sent = []

    async def send(client, request, **kw):
        sent.append(request)
        return httpx.Response(200, json={"success": True, "errors": [], "messages": [], "result": []}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    app = build_app(check_grant=explicit.opened)
    with TestClient(app) as client:

        def call(method, params=None, headers=None):
            r = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                headers={"Accept": "application/json, text/event-stream", **CREDS, **(headers or {})},
            )
            assert r.status_code == 200, r.text
            return _result(r)

        call.sent = sent
        yield call


def tools(result):
    return {t["name"]: t for t in result["tools"]}


def _served(cls):
    return [op["name"] for op in OPS if op["cls"] == cls]


def _args(op):
    vals = {"string": "v1", "integer": 7, "number": 1.5, "boolean": True}
    args = {p["py"]: ([vals.get(p["item"], "v1")] if p["type"] == "array" else p["enum"][0] if p.get("enum") else vals.get(p["type"], "v1"))
            for p in op["params"] if p["req"]}
    if op["body"] and op["body"]["req"]:
        args["body"] = "<x/>" if op["body"]["kind"] == "text" else {"k": "v"}
    return args


ALL = ("read", "restricted_read", "write", "high_risk")


def test_listed_only_with_the_header(rpc):
    plain = tools(rpc("tools/list"))
    opened = tools(rpc("tools/list", headers=OPEN))
    original = set(asyncio.run(build_mcp().get_tools()))  # fastmcp 2.x: name -> tool
    assert set(plain) == original  # without the header: exactly the tools there were before
    new = set(opened) - set(plain)
    assert new == {n for c in ALL for n in _served(c)} and new
    for cls in ALL:
        assert _served(cls), cls
        assert set(_served(cls)) <= new
        assert not set(_served(cls)) & set(plain)
    assert all(opened[n]["_meta"][explicit.MARK] is True for n in new)
    assert {n: opened[n] for n in plain} == plain
    assert set(tools(rpc("tools/list"))) == set(plain)


def test_old_hand_written_tools_are_visible_without_the_header(rpc):
    plain = tools(rpc("tools/list"))
    assert "cloudflare_list_zones" in plain
    assert explicit.MARK not in (plain["cloudflare_list_zones"].get("_meta") or {})
    assert not {n for c in ALL for n in _served(c)} & set(plain)


@pytest.mark.parametrize("cls", ALL)
def test_a_new_tool_is_refused_without_the_header(rpc, cls):
    op = next(o for o in OPS if o["cls"] == cls)
    refused = rpc("tools/call", {"name": op["name"], "arguments": _args(op)})
    assert refused["isError"] and "Unknown tool" in refused["content"][0]["text"]
    assert not rpc.sent  # nothing went to the vendor


@pytest.mark.parametrize("cls", ALL)
def test_a_new_tool_runs_with_the_header(rpc, cls):
    op = next(o for o in OPS if o["cls"] == cls)
    result = rpc("tools/call", {"name": op["name"], "arguments": _args(op)}, OPEN)
    assert not result.get("isError"), result
    assert len(rpc.sent) == 1  # exactly one request, no confirm needed


def test_no_confirm_parameter_on_a_change_tool(rpc):
    listed = tools(rpc("tools/list", headers=OPEN))
    for cls in ("write", "high_risk"):
        for name in _served(cls)[:50]:
            assert "confirm" not in listed[name]["inputSchema"].get("properties", {})


def test_annotations_over_the_wire(rpc):
    listed = tools(rpc("tools/list", headers=OPEN))
    rd = listed[_served("read")[0]]["annotations"]
    assert rd["readOnlyHint"] is True
    delete = next(o for o in OPS if o["method"] == "DELETE" and o["cls"] in ("write", "high_risk"))
    ann = listed[delete["name"]]["annotations"]
    assert ann["destructiveHint"] is True and ann["readOnlyHint"] is False


@pytest.mark.parametrize("cls,note", [("write", "[write: changes data]"), ("high_risk", "[high risk:"), ("restricted_read", "[sensitive data:")])
def test_descriptions_over_the_wire(rpc, cls, note):
    listed = tools(rpc("tools/list", headers=OPEN))
    d = listed[_served(cls)[0]]["description"]
    assert note in d and "[not yet tested with a live account]" in d


def test_production_entry_passes_the_gate(monkeypatch):
    seen = {}

    def fake(check_grant=None):
        seen["check_grant"] = check_grant
        return object()

    monkeypatch.setattr(entry, "build_app", fake)
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: None)
    entry.main()
    assert seen["check_grant"] is explicit.opened
