"""MCP over Streamable HTTP: handshake, session id, JSON and SSE answers, pagination, errors, registry."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from usine.adapters.base import AdapterError
from usine.adapters.mcp import McpHttpSession, open_session
from usine.app import build
from usine.config import load
from usine.web import Api

TOOLS = [
    {"name": "echo", "description": "Renvoie le texte donné.", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
    {"name": "add", "description": "Additionne deux nombres.", "inputSchema": {"type": "object", "properties": {"a": {"type": "number"}, "b": {"type": "number"}}}},
]


class _Server:
    """A minimal Streamable HTTP MCP server. mode = json | sse ; token = required bearer (or None)."""

    def __init__(self, mode: str = "json", token: str | None = None, paginate: bool = False):
        self.mode, self.token, self.paginate = mode, token, paginate
        self.seen: list[dict] = []
        self.deleted = False
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # silence
                pass

            def _auth_ok(self):
                if outer.token and self.headers.get("Authorization") != f"Bearer {outer.token}":
                    self.send_response(401)
                    self.end_headers()
                    return False
                return True

            def do_DELETE(self):
                outer.deleted = self.headers.get("Mcp-Session-Id") == "sess-1"
                self.send_response(200)
                self.end_headers()

            def do_POST(self):
                if not self._auth_ok():
                    return
                msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen.append({"method": msg.get("method"), "session": self.headers.get("Mcp-Session-Id"), "proto": self.headers.get("MCP-Protocol-Version")})
                if "id" not in msg:  # notification
                    self.send_response(202)
                    self.end_headers()
                    return
                m, p = msg["method"], msg.get("params") or {}
                extra = {}
                if m == "initialize":
                    result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "Http Forge", "version": "2"}}
                    extra["Mcp-Session-Id"] = "sess-1"
                elif m == "tools/list":
                    if outer.paginate and not p.get("cursor"):
                        result = {"tools": TOOLS[:1], "nextCursor": "c2"}
                    elif outer.paginate:
                        result = {"tools": TOOLS[1:]}
                    else:
                        result = {"tools": TOOLS}
                elif m == "tools/call":
                    a = p.get("arguments") or {}
                    if p["name"] == "echo":
                        result = {"content": [{"type": "text", "text": json.dumps({"echo": a.get("text")})}]}
                    elif p["name"] == "add":
                        result = {"content": [{"type": "text", "text": json.dumps({"sum": a["a"] + a["b"]})}]}
                    else:
                        result = {"isError": True, "content": [{"type": "text", "text": "unknown"}]}
                else:
                    result = {}
                body = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
                self.send_response(200)
                for k, v in extra.items():
                    self.send_header(k, v)
                if outer.mode == "sse":
                    payload = ("event: message\ndata: " + json.dumps({"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progressToken": (p.get("_meta") or {}).get("progressToken"), "progress": 1, "total": 4, "message": "etape 1"}}) + "\n\n"
                               "event: message\ndata: " + json.dumps(body) + "\n\n").encode()
                    self.send_header("Content-Type", "text/event-stream")
                else:
                    payload = json.dumps(body).encode()
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/mcp"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server_factory():
    made: list[_Server] = []

    def make(**kw):
        s = _Server(**kw)
        made.append(s)
        return s

    yield make
    for s in made:
        s.stop()


@pytest.mark.parametrize("mode", ["json", "sse"])
def test_http_session_handshake_tools_and_call(server_factory, mode):
    srv = server_factory(mode=mode)
    with open_session({"url": srv.url}, timeout=5) as s:
        assert isinstance(s, McpHttpSession)
        assert [t["name"] for t in s.list_tools()] == ["echo", "add"]
        res = s.call_tool("add", {"a": 2, "b": 3})
        assert json.loads(res["content"][0]["text"]) == {"sum": 5}
    # session id and protocol version are echoed after the handshake, and the session is closed with DELETE
    after = [x for x in srv.seen if x["method"] != "initialize"]
    assert after and all(x["session"] == "sess-1" and x["proto"] == "2025-06-18" for x in after)
    assert srv.deleted


def test_http_pagination(server_factory):
    srv = server_factory(paginate=True)
    with open_session({"url": srv.url}, timeout=5) as s:
        assert [t["name"] for t in s.list_tools()] == ["echo", "add"]


def test_http_token_comes_from_the_environment_and_is_enforced(server_factory, monkeypatch):
    srv = server_factory(token="s3cret")
    with pytest.raises(AdapterError, match="empty or unset"):
        open_session({"url": srv.url, "token_env": "USINE_TEST_MCP_TOKEN"}, timeout=5)
    monkeypatch.setenv("USINE_TEST_MCP_TOKEN", "wrong")
    with pytest.raises(AdapterError, match="refused access"):
        open_session({"url": srv.url, "token_env": "USINE_TEST_MCP_TOKEN"}, timeout=5).initialize()
    monkeypatch.setenv("USINE_TEST_MCP_TOKEN", "s3cret")
    with open_session({"url": srv.url, "token_env": "USINE_TEST_MCP_TOKEN"}, timeout=5) as s:
        assert len(s.list_tools()) == 2


def test_http_server_down_is_a_clear_error():
    with pytest.raises(AdapterError, match="unreachable"):
        open_session({"url": "http://127.0.0.1:9/mcp"}, timeout=2).initialize()
    with pytest.raises(AdapterError, match="invalid"):
        McpHttpSession("ftp://x")


def test_registry_adds_an_http_server_and_runs_its_skill(server_factory, tmp_path, monkeypatch):
    monkeypatch.setenv("USINE_HOME", str(tmp_path))
    srv = server_factory(mode="sse")
    u = build(load())
    try:
        res = Api(u).mcp_add_server({"id": "mcp.forge", "name": "Http Forge", "url": srv.url})
        assert res["ok"] and res["introspection"]["server"]["transport"] == "http"
        names = {c.name for c in u.registry.components["mcp.forge"].capabilities}
        assert {"mcp.forge.echo", "mcp.forge.add"} <= names
        cfg = u.registry.components["mcp.forge"].execution.config
        assert cfg["url"] == srv.url and "command" not in cfg
    finally:
        u.close()


def test_http_progress_notifications_reach_the_callback(server_factory):
    srv = server_factory(mode="sse")
    seen = []
    with open_session({"url": srv.url}, timeout=5) as s:
        s.call_tool("add", {"a": 1, "b": 1}, on_progress=lambda d, t, m: seen.append((d, t, m)))
    assert seen == [(1.0, 4.0, "etape 1")]


def test_stdio_progress_and_deadline(tmp_path):
    import sys
    import time

    server = tmp_path / "slow.py"
    server.write_text(
        "import json, sys, time\n"
        "for line in sys.stdin:\n"
        "    m = json.loads(line)\n"
        "    if 'id' not in m: continue\n"
        "    if m['method'] == 'tools/call':\n"
        "        tok = (m['params'].get('_meta') or {}).get('progressToken')\n"
        "        for i in range(1, 4):\n"
        "            print(json.dumps({'jsonrpc':'2.0','method':'notifications/progress','params':{'progressToken':tok,'progress':i,'total':3,'message':'p%d'%i}}), flush=True)\n"
        "            time.sleep(0.05)\n"
        "        if m['params']['arguments'].get('hang'): time.sleep(30)\n"
        "        r = {'content':[{'type':'text','text':'ok'}]}\n"
        "    else:\n"
        "        r = {'protocolVersion':'2025-06-18','capabilities':{},'tools':[]}\n"
        "    print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':r}), flush=True)\n",
        encoding="utf-8",
    )
    seen = []
    with open_session({"command": [sys.executable, str(server)]}, timeout=10) as s:
        res = s.call_tool("t", {}, on_progress=lambda d, t, m: seen.append(m))
        assert res["content"][0]["text"] == "ok" and seen == ["p1", "p2", "p3"]
        start = time.monotonic()
        with pytest.raises(AdapterError, match="deadline"):
            s.call_tool("t", {"hang": True}, on_progress=lambda *a: None, deadline=time.monotonic() + 0.3)
        assert time.monotonic() - start < 5
