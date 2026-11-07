"""The router as an MCP client (the connector brief, row 3; rules 2.57, Connectors): three messages over streamable
HTTP with `requests`, already a dependency, so nothing new is installed. `initialize` (protocol 2025-06-18, clientInfo
`super-router`) and `notifications/initialized` open a session; its `Mcp-Session-Id` and `MCP-Protocol-Version` ride on
every request after. `tools/list` follows `nextCursor`; `tools/call` returns the joined text items. An answer is one JSON
body or an event stream (`data:` lines; the message whose `id` matches is the answer).

A key goes only in `Authorization: Bearer`, never in a URL, a log row, an error's words or a repr. Every failure (an HTTP
error, a JSON-RPC error, a tool's `isError`, a timeout, a body past 2 MB, read by stream and then stopped) is
`McpError(why)`, redacted, never carrying the key or the request body. `https` only, but `http://127.0.0.1` for tests
(the brief's [my call])."""
import json
import re
import time
from urllib.parse import urlparse

import requests

from router import safety

PROTOCOL = "2025-06-18"
CLIENT = {"name": "super-router", "version": "1"}
TIMEOUT = 60                    # seconds, a whole request (the brief's [my call])
MAX_BODY = 2 * 1024 * 1024      # 2 MB, read by stream, then stopped
MAX_PAGES = 50                  # tools/list pages, so a server can't page forever
WHY_MAX = 300


class McpError(Exception):
    """A connector call that failed; `why` is safe to store and show."""

    def __init__(self, why):
        super().__init__(why)
        self.why = why


def check_url(url):
    """The URL as given, or McpError: https with a host and no user part, or http on 127.0.0.1 (tests)."""
    if not isinstance(url, str) or not url:
        raise McpError("a connector's URL is empty")
    u = urlparse(url)
    if u.username is not None or u.password is not None or "@" in (u.netloc or ""):
        raise McpError("a connector's URL may not hold a user name or password")
    if u.scheme == "https" and u.hostname:
        return url
    if u.scheme == "http" and u.hostname == "127.0.0.1":
        return url
    raise McpError("a connector's URL must be https (http only on 127.0.0.1, for tests)")


class Session:
    """One server's session. Opened by the first request; `key` is sent as `Authorization: Bearer` and nowhere else."""

    def __init__(self, url, key=None, timeout=TIMEOUT):
        self.url = check_url(url)
        self._key = key or None
        self.timeout = timeout
        self._http = requests.Session()
        self._session_id = None
        self._version = None
        self._next = 0
        self.server = None   # serverInfo from initialize

    def __repr__(self):
        return f"Session({self.url})"

    # ---------- the three messages ----------

    def list_tools(self):
        """Every tool the server lists, its pages followed."""
        self._open()
        found, cursor = [], None
        for _ in range(MAX_PAGES):
            result = self._rpc("tools/list", {"cursor": cursor} if cursor else {})
            tools = result.get("tools") if isinstance(result, dict) else None
            if not isinstance(tools, list):
                raise McpError("the server's tool list isn't a list")
            found.extend(t for t in tools if isinstance(t, dict) and isinstance(t.get("name"), str))
            cursor = result.get("nextCursor")
            if not cursor:
                return found
        raise McpError(f"the server's tool list ran past {MAX_PAGES} pages")

    def call(self, name, arguments):
        """(text, False): the tool's text items joined by a line break. A tool that says `isError` is McpError."""
        self._open()
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if not isinstance(result, dict):
            raise McpError("the server's answer has no result")
        items = result.get("content") if isinstance(result.get("content"), list) else []
        text = "\n".join(i["text"] for i in items if isinstance(i, dict) and isinstance(i.get("text"), str))
        if result.get("isError"):
            raise McpError(self._safe(f"the tool returned an error: {text}"))
        return text, False

    # ---------- the wire ----------

    def _open(self):
        if self._session_id is not None or self._version is not None:
            return
        result = self._rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": CLIENT},
                           opening=True)
        version = result.get("protocolVersion") if isinstance(result, dict) else None
        self._version = version if isinstance(version, str) and version else PROTOCOL
        self.server = result.get("serverInfo") if isinstance(result, dict) else None
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, notification=True)

    def _headers(self):
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self._key:
            h["Authorization"] = f"Bearer {self._key}"
        if self._session_id:
            h["Mcp-Session-Id"] = self._session_id
        if self._version:
            h["MCP-Protocol-Version"] = self._version
        return h

    def _rpc(self, method, params, opening=False):
        self._next += 1
        rid = self._next
        message = self._post({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}, rid=rid,
                             opening=opening)
        if not isinstance(message, dict):
            raise McpError(f"{method}: the server's answer isn't a JSON-RPC message")
        if "error" in message:
            err = message["error"] if isinstance(message["error"], dict) else {}
            raise McpError(self._safe(f"{method}: the server said: {err.get('message') or 'an error'}"))
        return message.get("result")

    def _post(self, body, *, rid=None, notification=False, opening=False):
        deadline = time.monotonic() + self.timeout
        try:
            reply = self._http.post(self.url, data=json.dumps(body), headers=self._headers(), stream=True,
                                    timeout=(min(10, self.timeout), self.timeout), allow_redirects=False)
        except requests.exceptions.Timeout:
            raise McpError(f"timed out after {self.timeout:g} s") from None
        except (requests.RequestException, OSError) as e:
            raise McpError(self._safe(f"couldn't reach the server ({type(e).__name__})")) from None
        try:
            if reply.status_code >= 400 or (300 <= reply.status_code < 400):
                raise McpError(f"HTTP {reply.status_code}")
            if opening:
                sid = reply.headers.get("Mcp-Session-Id")
                if sid:
                    self._session_id = sid
            if notification:
                return None
            raw = self._read(reply, deadline)
            kind = (reply.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        finally:
            reply.close()
        if kind == "text/event-stream":
            return _from_stream(raw, rid)
        try:
            return json.loads(raw)
        except ValueError:
            raise McpError("the server's answer isn't JSON") from None

    def _read(self, reply, deadline):
        chunks, size = [], 0
        try:
            for chunk in reply.iter_content(chunk_size=65536):
                size += len(chunk)
                if size > MAX_BODY:
                    raise McpError("the answer ran past the 2 MB limit; stopped")
                if time.monotonic() > deadline:
                    raise McpError(f"timed out after {self.timeout:g} s")
                chunks.append(chunk)
        except requests.exceptions.Timeout:
            raise McpError(f"timed out after {self.timeout:g} s") from None
        except requests.RequestException as e:
            raise McpError(f"the answer broke off ({type(e).__name__})") from None
        return b"".join(chunks).decode("utf-8", errors="replace")

    def _safe(self, why):
        """One line, at most WHY_MAX characters, with the key masked."""
        text = safety.one_line(re.sub(r"\s*\n\s*", " · ", why.strip()))  # the owner's P: a line break reads " · ", never a mark
        if self._key:
            text = text.replace(self._key, "[REDACTED]")
        return text if len(text) <= WHY_MAX else text[:WHY_MAX] + "…"


def _from_stream(raw, rid):
    """The message in an event stream whose `id` is `rid`: each event's `data:` lines joined, read as JSON."""
    events, data = [], []
    for line in raw.splitlines() + [""]:
        if line == "":
            if data:
                events.append("\n".join(data))
            data = []
        elif line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
    for event in events:
        try:
            message = json.loads(event)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("id") == rid:
            return message
    raise McpError("the server's event stream holds no answer to the request")
