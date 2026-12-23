"""Request adapter for the spec-generated Cloudflare tools (see tools/generated.py).

Differences from CloudflareClient (used by the hand-written tools):
- reads (GET) retry 429/5xx and network errors; every other method retries ONLY on 429
  (the request was rejected before it ran), never on 5xx or a network error, so a write is
  never applied twice;
- the Cloudflare envelope {result, success, errors, messages, result_info} is slimmed: the result
  and the pagination block are kept, empty messages are dropped, and errors are kept as
  Cloudflare's own {code, message} list inside the tool error envelope.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx

from .errors import NOT_RUN, UNKNOWN
from .settings import settings

# httpx logs full request URLs at INFO; some path parameters (deploy hook ids, invite codes) are secrets.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

CONNECT_TIMEOUT = 5.0
READ_TIMEOUT = 30.0
MAX_RETRIES = 3
MAX_TOTAL_RETRY_SECONDS = 100.0
MAX_TEXT = 24000
PAGE_KEYS = ("page", "per_page", "count", "total_count", "total_pages", "cursor", "cursors")
_CODES = {400: "invalid_argument", 401: "unauthorized", 403: "unauthorized", 404: "not_found",
          409: "conflict", 422: "invalid_argument", 429: "rate_limited"}


def _part(v: Any) -> tuple:
    """One multipart part. A plain value is a form field. A dict {"content": ..., "filename": ..., "content_type": ...}
    is a file part (worker modules, uploads): the filename and content type are sent as given."""
    if isinstance(v, dict) and "content" in v and set(v) <= {"content", "filename", "content_type"}:
        content = v["content"]
        if isinstance(content, (dict, list)):
            content = json.dumps(content)
        return (v.get("filename"), content, v.get("content_type") or "application/octet-stream")
    if isinstance(v, bool):
        return (None, "true" if v else "false")
    if isinstance(v, (dict, list)):
        return (None, json.dumps(v), "application/json")
    return (None, str(v))


class CloudflareApiError(Exception):
    """Non-2xx (or success=false) Cloudflare answer. Carries status_code so generated.py can map it,
    and to_envelope() so the Cloudflare error codes/messages reach the caller."""

    def __init__(self, status_code: int, errors: list[dict[str, Any]], method: str, write: bool | None = None):
        self.status_code = status_code
        self.write = (method != "GET") if write is None else write
        # a write is refused (real reason known) only by a 4xx other than 408; 429 is not carried out
        self.refused = self.write and ((400 <= status_code < 500 and status_code not in (408, 429)) or (status_code < 300 and bool(errors)))
        self.retryable = (status_code == 429) if self.write else (status_code == 429 or status_code >= 500)
        self.errors = errors
        self.method = method
        self._code = _CODES.get(status_code, "upstream_error")
        first = next((str(e.get("message")) for e in errors if e.get("message")), None)
        super().__init__(first or f"Cloudflare returned HTTP {status_code}")

    def to_envelope(self) -> str:
        errs: list[dict[str, Any]] = []
        if self.write and self.status_code == 429:
            msg = NOT_RUN
        elif self.write and not self.refused:
            msg = UNKNOWN
        elif 300 <= self.status_code < 400:
            msg = f"Cloudflare answered with a redirect (HTTP {self.status_code}); it was not followed."
        else:
            msg = str(self)
            errs = [{"code": e.get("code"), "message": str(e.get("message", ""))[:300]} for e in self.errors[:5]]
        err: dict[str, Any] = {"code": self._code, "message": msg[:400], "retryable": self.retryable, "http_status": self.status_code}
        if errs:
            err["cloudflare_errors"] = errs
        return json.dumps({"error": err}, ensure_ascii=False)


def _errors(body: Any) -> list[dict[str, Any]]:
    errs = body.get("errors") if isinstance(body, dict) else None
    return [e if isinstance(e, dict) else {"message": str(e)} for e in errs] if isinstance(errs, list) else []


def slim_envelope(body: Any) -> Any:
    """{result, success, errors, messages, result_info} -> result + pagination (+ non-empty messages)."""
    if not (isinstance(body, dict) and ("result" in body or "result_info" in body or "success" in body)):
        return body
    out: dict[str, Any] = {}
    if "result" in body:
        out["result"] = body["result"]
    info = body.get("result_info")
    if isinstance(info, dict):
        ri = {k: info[k] for k in PAGE_KEYS if info.get(k) is not None}
        if ri:
            out["result_info"] = ri
        page, total = info.get("page"), info.get("total_pages")
        if isinstance(page, int) and isinstance(total, int):
            out["has_more"] = page < total
    msgs = body.get("messages")
    if isinstance(msgs, list) and msgs:
        out["messages"] = [{"code": m.get("code"), "message": m.get("message")} if isinstance(m, dict) else m for m in msgs[:5]]
    return out


class GeneratedClient:
    """One instance per tool call, bound to the request's token (never cached)."""

    def __init__(self, token: str, http_client: httpx.AsyncClient | None = None):
        self._token = token
        self._client = http_client or httpx.AsyncClient(
            base_url=settings.cloudflare_base_url,
            timeout=httpx.Timeout(connect=CONNECT_TIMEOUT, read=READ_TIMEOUT, write=READ_TIMEOUT, pool=READ_TIMEOUT),
        )
        self._owns_client = http_client is None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def request(self, method: str, path: str, *, params=None, json_body=None, headers=None,
                      form_body=None, multipart_body=None, content=None, content_type=None, side_effect: bool = False, read_only: bool = False, **_unused: Any) -> Any:
        if not path.startswith("/"):
            raise CloudflareApiError(400, [{"message": "Invalid path"}], method)
        # Operations that can answer in several content types (e.g. browser-run script) are asked for JSON, the only form the tools return.
        hdrs = {"Authorization": f"Bearer {self._token}", "Accept": "application/json", **(headers or {})}
        kw: dict[str, Any] = {"params": params, "headers": hdrs, "follow_redirects": False}
        if json_body is not None:
            kw["json"] = json_body
        elif form_body is not None:
            kw["data"] = form_body
        elif multipart_body is not None:
            kw["files"] = {k: _part(v) for k, v in multipart_body.items()}
        elif content is not None:
            kw["content"] = content.encode() if isinstance(content, str) else content
            if content_type:
                hdrs["Content-Type"] = content_type
        write = (method != "GET" and not read_only) or side_effect  # read_only: a read sent as POST
        attempt, elapsed = 0, 0.0
        while True:
            try:
                resp = await self._client.request(method, path, **kw)
            except (httpx.ConnectError, httpx.TimeoutException):
                if write or attempt >= MAX_RETRIES or elapsed >= MAX_TOTAL_RETRY_SECONDS:
                    raise
                wait = min(2**attempt, 10)
                await asyncio.sleep(wait)
                elapsed += wait
                attempt += 1
                continue
            retry = (not write and resp.status_code == 429) or (not write and resp.status_code in (500, 502, 503, 504))
            if retry and attempt < MAX_RETRIES and elapsed < MAX_TOTAL_RETRY_SECONDS:
                try:
                    wait = min(float(resp.headers.get("Retry-After", "")), 30.0)
                except ValueError:
                    wait = min(2**attempt, 10)
                await asyncio.sleep(wait)
                elapsed += wait
                attempt += 1
                continue
            break
        ctype = resp.headers.get("content-type", "").lower()
        try:
            body: Any = resp.json() if resp.content else None
        except ValueError:
            body = None
        if resp.status_code >= 300 or (isinstance(body, dict) and body.get("success") is False):
            raise CloudflareApiError(resp.status_code, _errors(body), method, write)
        if write and resp.status_code == 200 and (not resp.content or body in ({}, [])):
            raise CloudflareApiError(200, [], method, True)  # an empty 200 confirms nothing
        if body is None and resp.content:
            if write:
                return {"raw_response": resp.text[:300]}  # a 200 that is not JSON confirms nothing
            return {"content_type": ctype.split(";")[0], "text": resp.text[:MAX_TEXT]}
        return slim_envelope(body)
