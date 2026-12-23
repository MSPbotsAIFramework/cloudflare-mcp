"""Secret handling of the generated tools. Offline: httpx.AsyncClient.send is replaced, nothing reaches Cloudflare."""
import json

import httpx
import pytest
from starlette.testclient import TestClient

from cloudflare_mcp.server import build_app
from cloudflare_mcp.tools import explicit, generated
from cloudflare_mcp.tools.generated_notes import DROP_FIELDS, SECRET_TOOLS
from cloudflare_mcp.tools.generated_ops import OPS

OPEN = {explicit.HEADER: "1"}
AUTH = "AUTHTOKEN-9f8e7d6c5b4a"
CREDS = {"X-Cloudflare-Api-Token": AUTH}
OPS_BY_NAME = {o["name"]: o for o in OPS}
SECRET_NOTE = "Returns a password / secret in plain text."


def _value(key, n=700):
    return f"VAL-{key}-" + "x" * n + "-END"


class Mock:
    def __init__(self):
        self.status = 200
        self.body = {"success": True, "errors": [], "messages": [], "result": {}}
        self.sent = []


@pytest.fixture(scope="module")
def mock():
    m = Mock()
    mp = pytest.MonkeyPatch()

    async def send(client, request, **kw):
        m.sent.append(request)
        return httpx.Response(m.status, json=m.body, request=request)

    mp.setattr(httpx.AsyncClient, "send", send)
    yield m
    mp.undo()


@pytest.fixture(scope="module")
def client(mock):
    with TestClient(build_app(check_grant=explicit.opened)) as c:
        yield c


def _rpc(client, method, params=None, headers=None):
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                    headers={"Accept": "application/json, text/event-stream", **CREDS, **(headers or {})})
    assert r.status_code == 200, r.text
    if r.headers["content-type"].startswith("text/event-stream"):
        data = [line[6:] for line in r.text.splitlines() if line.startswith("data: ")]
        return json.loads(data[-1])["result"]
    return r.json()["result"]


def _args(op):
    vals = {"string": "v1", "integer": 7, "number": 1.5, "boolean": True}
    args = {p["py"]: ([vals.get(p["item"], "v1")] if p["type"] == "array" else p["enum"][0] if p.get("enum") else vals.get(p["type"], "v1"))
            for p in op["params"] if p["req"]}
    if op["body"] and op["body"]["req"]:
        args["body"] = "<x/>" if op["body"]["kind"] == "text" else {"k": "v"}
    return args


def _call(client, mock, name, headers=OPEN, args=None, status=200, body=None):
    mock.status = status
    mock.body = body if body is not None else {"success": True, "errors": [], "messages": [], "result": {}}
    mock.sent.clear()
    result = _rpc(client, "tools/call", {"name": name, "arguments": _args(OPS_BY_NAME[name]) if args is None else args}, headers)
    return result, "\n".join(c.get("text", "") for c in result["content"])


def _first(substr):
    return next(o["name"] for o in OPS if substr in o["name"] and o["method"] == "GET")


# --- (5) registry -----------------------------------------------------------------------------------------------

def test_secret_tools_are_registered_ops_in_restricted_classes():
    assert SECRET_TOOLS
    assert SECRET_TOOLS <= set(OPS_BY_NAME)
    assert generated.SECRET_TOOLS == SECRET_TOOLS
    for n in SECRET_TOOLS:
        assert OPS_BY_NAME[n]["cls"] in ("restricted_read", "write", "high_risk"), n
        assert n not in generated.NEVER_SERVED and n not in generated.EXCLUDED, n


# --- (1)(2) secret tools -------------------------------------------------------------------------------------------

def test_secret_tools_are_described_as_such(client):
    listed = {t["name"]: t for t in _rpc(client, "tools/list", headers=OPEN)["tools"]}
    for n in SECRET_TOOLS:
        assert n in listed, n
        assert listed[n]["description"].startswith(SECRET_NOTE), n


@pytest.mark.parametrize("name", sorted(SECRET_TOOLS))
def test_secret_tool_returns_secret_in_full(client, mock, name):
    secrets = {k: _value(k) for k in ("client_secret", "token", "password", "private_key", "streamKey")}
    secrets["nested"] = {"list": [{"api_key": _value("api_key")}]}
    result, text = _call(client, mock, name, body={"success": True, "errors": [], "messages": [], "result": secrets})
    assert not result.get("isError"), text
    assert len(mock.sent) == 1
    for v in (secrets["client_secret"], secrets["token"], secrets["password"], secrets["private_key"], secrets["streamKey"],
              secrets["nested"]["list"][0]["api_key"]):
        assert len(v) > generated.MAX_STR
        assert v in text, name  # in full, not cut at 600 characters
    assert AUTH not in text


@pytest.mark.parametrize("name", sorted(SECRET_TOOLS))
def test_secret_tool_unknown_without_header(client, mock, name):
    result, text = _call(client, mock, name, headers={})
    assert result["isError"] and "Unknown tool" in text
    assert not mock.sent


# --- (3) withheld fields on other tools -------------------------------------------------------------------------------

def _poisoned(prefix=""):
    flat = {k: f"LEAK-{prefix}{k}" for k in DROP_FIELDS}
    return {
        **flat,
        "id": "keep-me",
        "nested": {"deep": {**{k: f"LEAK-deep-{k}" for k in DROP_FIELDS}, "ok": "fine"}},
        "items": [{**{k: f"LEAK-list-{k}" for k in DROP_FIELDS}, "name": "n1"},
                  [{**{k: f"LEAK-listlist-{k}" for k in DROP_FIELDS}, "name": "n2"}]],
        "config": {"upper": {k.upper(): "LEAK-upper-" + k for k in DROP_FIELDS}},
    }


NON_SECRET = [
    _first("pages_project_get_project"),
    _first("access_identity_providers_list_access_identit_0085ff"),
    _first("custom_hostname_for_a_zone_custom_hostname_details"),
    _first("access_identity_providers_get_an_access_ident_ef0dd4"),
]


@pytest.mark.parametrize("name", NON_SECRET)
@pytest.mark.parametrize("shape", ["dict", "list"])
def test_withheld_fields_never_returned(client, mock, name, shape):
    assert name not in SECRET_TOOLS
    poisoned = _poisoned()
    result = poisoned if shape == "dict" else [poisoned, _poisoned("b-")]
    r, text = _call(client, mock, name, body={"success": True, "errors": [], "messages": [], "result": result})
    assert not r.get("isError"), text
    assert "LEAK" not in text
    assert "keep-me" in text and "fine" in text and "n1" in text  # the rest of the record is still there
    for k in DROP_FIELDS:
        assert f'"{k}"' not in text, k


def test_withheld_fields_in_raw_body_not_in_error_or_messages(client, mock):
    name = NON_SECRET[0]
    body = {"success": True, "errors": [], "messages": [{"code": 1, "message": "hello"}], "result": _poisoned(),
            "result_info": {"page": 1, "token": "LEAK-info"}}
    _, text = _call(client, mock, name, body=body)
    assert "LEAK" not in text


def test_params_naming_withheld_fields_do_not_echo_values(client, mock):
    name = NON_SECRET[1]
    op = OPS_BY_NAME[name]
    args = {**_args(op), "per_page": 5}
    r, text = _call(client, mock, name, args=args, body={"success": True, "errors": [], "messages": [], "result": []})
    assert not r.get("isError"), text
    # a filter that is not a declared parameter is refused by the tool schema, and the value is not echoed
    for field in ("client_secret", "token", "password"):
        r2, text2 = _call(client, mock, name, args={**args, field: "LEAK-filter-" + field},
                          body={"success": True, "errors": [], "messages": [], "result": []})
        assert "LEAK-filter" not in json.dumps(mock.sent[0].url.params.multi_items()) if mock.sent else True
        assert AUTH not in text2


def test_query_and_body_values_are_not_reflected(client, mock):
    # a tool that really has a secret-named body field: the value is sent upstream but never comes back
    op = next(o for o in OPS if o["body"] and o["body"]["kind"] == "json" and o["cls"] in ("write", "high_risk")
              and o["name"] not in SECRET_TOOLS and o["method"] in ("POST", "PUT"))
    r, text = _call(client, mock, op["name"], args={**_args(op), "body": {"client_secret": "LEAK-body", "password": "LEAK-body2"}},
                    body={"success": True, "errors": [], "messages": [], "result": {"id": "abc", "client_secret": "LEAK-resp"}})
    assert "LEAK" not in text


# --- (4) error envelopes -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("status", [400, 401, 403, 404, 409, 429, 500, 502])
@pytest.mark.parametrize("name", [NON_SECRET[0], sorted(SECRET_TOOLS)[0], next(n for n in sorted(SECRET_TOOLS) if OPS_BY_NAME[n]["cls"] == "write"),
                                  next(n for n in sorted(SECRET_TOOLS) if OPS_BY_NAME[n]["cls"] == "high_risk")])
def test_authorization_token_never_in_errors(client, mock, name, status):
    body = {"success": False, "result": {"client_secret": "LEAK-errresult", "token": "LEAK-errtoken"},
            "errors": [{"code": 1003, "message": "Invalid request"}], "messages": []}
    r, text = _call(client, mock, name, status=status, body=body)
    assert AUTH not in text
    assert AUTH not in json.dumps(r)
    assert "LEAK" not in text
    assert mock.sent and mock.sent[0].headers["authorization"] == f"Bearer {AUTH}"  # it was sent, only never shown


def test_authorization_token_not_in_success_output_of_any_class(client, mock):
    for cls in ("read", "restricted_read", "write", "high_risk"):
        name = next(o["name"] for o in OPS if o["cls"] == cls and o["name"] not in SECRET_TOOLS)
        _, text = _call(client, mock, name)
        assert AUTH not in text
