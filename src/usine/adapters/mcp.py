"""MCP servers over stdio (JSON-RPC 2.0, one JSON message per line).

config:
  command = ["node", "D:/work/regnes/mcp/server.mjs"]
  env     = {"KEY": "value"}       (optional)
  tool    = "get_rules"            (optional; else inputs.tool)
  tools   = {"context.rules": "get_rules", "game.simulate": "simulate"}   (one server, several capabilities)

Inputs: `arguments` (dict) or every other input is passed as tool arguments.
Outputs: {"content": [...], "text": "<all text parts joined>", "data": <parsed JSON if the text is JSON>}.

A server is started per call: slower than a pool, but a crashed or leaky server never poisons the
next task. `list_tools` is used by discovery and by the dashboard.
"""

from __future__ import annotations

import base64
import json
import os
import queue
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from .. import __version__
from ..contracts import ComponentManifest
from .base import Adapter, AdapterError, Result, RunContext

PROTOCOL_VERSION = "2025-06-18"

# on_progress(progress, total, message): a long tool reports how far it is (MCP notifications/progress)
ProgressFn = Callable[[float, float, str], None]
PROGRESS_TOKEN = "usine-progress"


def _call_params(name: str, arguments: dict[str, Any], on_progress: ProgressFn | None) -> dict[str, Any]:
    params: dict[str, Any] = {"name": name, "arguments": arguments}
    if on_progress is not None:
        params["_meta"] = {"progressToken": PROGRESS_TOKEN}
    return params


def _dispatch_progress(msg: dict[str, Any], params: dict[str, Any] | None, on_progress: ProgressFn | None) -> None:
    """A notifications/progress message that belongs to our request goes to the callback (never raises)."""
    if on_progress is None or msg.get("method") != "notifications/progress":
        return
    p = msg.get("params") or {}
    if p.get("progressToken") != ((params or {}).get("_meta") or {}).get("progressToken"):
        return
    try:
        on_progress(float(p.get("progress") or 0), float(p.get("total") or 0), str(p.get("message") or ""))
    except Exception:  # noqa: BLE001 - reporting progress never fails a tool call
        pass


class McpSession:
    def __init__(self, command: list[str], env: dict[str, str] | None = None, cwd: str | None = None, timeout: float = 60):
        self.timeout = timeout
        try:
            self.proc = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env={**os.environ, **(env or {})},
                cwd=cwd,
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
        except OSError as e:
            raise AdapterError(f"cannot start MCP server {command[0]}: {e}") from e
        self._q: queue.Queue[dict[str, Any]] = queue.Queue()
        self._next = 1
        threading.Thread(target=self._reader, daemon=True).start()
        self._stderr: list[str] = []
        threading.Thread(target=self._err_reader, daemon=True).start()

    def _reader(self) -> None:
        assert self.proc.stdout
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self._q.put(json.loads(line))
            except json.JSONDecodeError:
                continue  # servers sometimes print logs on stdout

    def _err_reader(self) -> None:
        assert self.proc.stderr
        for line in self.proc.stderr:
            self._stderr.append(line)
            del self._stderr[:-50]

    def _send(self, msg: dict[str, Any]) -> None:
        assert self.proc.stdin
        try:
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()
        except OSError as e:
            raise AdapterError(f"MCP server closed its input: {''.join(self._stderr)[-400:]}") from e

    def request(self, method: str, params: dict[str, Any] | None = None, on_progress: ProgressFn | None = None, deadline: float | None = None) -> Any:
        rid = self._next
        self._next += 1
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
        while True:
            if deadline is not None and time.monotonic() > deadline:
                self._cancel(rid, "deadline reached")
                raise AdapterError(f"MCP {method}: deadline reached")
            wait = self.timeout if deadline is None else max(0.05, min(self.timeout, deadline - time.monotonic()))
            try:
                msg = self._q.get(timeout=wait)
            except queue.Empty as e:
                if deadline is not None and time.monotonic() >= deadline:
                    self._cancel(rid, "deadline reached")
                    raise AdapterError(f"MCP {method}: deadline reached") from e
                self._cancel(rid, "no answer")
                if self.proc.poll() is not None:  # the server died: no need to wait for the whole timeout
                    raise AdapterError(
                        f"MCP {method}: server exited ({self.proc.returncode}); stderr: {''.join(self._stderr)[-300:]}"
                    ) from e
                raise AdapterError(f"MCP {method}: no answer after {self.timeout:.0f}s; stderr: {''.join(self._stderr)[-300:]}") from e
            if msg.get("id") != rid:
                _dispatch_progress(msg, params, on_progress)  # notification or unrelated message
                continue
            if "error" in msg:
                raise AdapterError(f"MCP {method} error: {msg['error'].get('message')}")
            return msg.get("result")

    def _cancel(self, rid: int, reason: str) -> None:
        try:
            self.notify("notifications/cancelled", {"requestId": rid, "reason": reason})
        except AdapterError:
            pass

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def initialize(self) -> dict[str, Any]:
        res = self.request(
            "initialize",
            {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": {"name": "usine", "version": __version__}},
        )
        self.notify("notifications/initialized")
        return res or {}

    def list_tools(self) -> list[dict[str, Any]]:
        return (self.request("tools/list") or {}).get("tools", [])

    def call_tool(self, name: str, arguments: dict[str, Any], on_progress: ProgressFn | None = None, deadline: float | None = None) -> dict[str, Any]:
        return self.request("tools/call", _call_params(name, arguments, on_progress), on_progress=on_progress, deadline=deadline) or {}

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=3)
        except Exception:
            self.proc.kill()

    def __enter__(self) -> McpSession:
        self.initialize()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


HTTP_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")


class McpHttpSession:
    """Streamable HTTP client, same surface as McpSession (initialize, list_tools, call_tool, close).

    config = {"url": "http://127.0.0.1:8189/mcp", "headers": {...}, "token_env": "NAME_OF_ENV_VAR"}.
    One endpoint takes every JSON-RPC message as a POST; the answer is application/json or
    text/event-stream. `Mcp-Session-Id` and `MCP-Protocol-Version` are echoed on later requests; a 404 for
    the session means it is gone. The token is read from the environment variable named by `token_env`,
    so no secret lives in a manifest."""

    def __init__(self, url: str, headers: dict[str, str] | None = None, token_env: str | None = None, timeout: float = 60):
        if not re.match(r"^https?://", url or ""):
            raise AdapterError(f"MCP URL invalid: {url!r}")
        self.url = url
        self.timeout = timeout
        self.headers = {str(k): str(v) for k, v in (headers or {}).items()}
        token = os.environ.get(token_env or "", "") if token_env else ""
        if token_env and not token:
            raise AdapterError(f"MCP token variable {token_env} is empty or unset")
        if token:
            self.headers.setdefault("Authorization", f"Bearer {token}")
        self.session_id: str | None = None
        self.protocol: str | None = None
        self._next = 1

    def _post(self, msg: dict[str, Any], init: bool = False) -> Any:
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **self.headers}
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        if self.protocol and not init:
            h["MCP-Protocol-Version"] = self.protocol
        req = urllib.request.Request(self.url, data=json.dumps(msg).encode("utf-8"), headers=h, method="POST")
        try:
            return urllib.request.urlopen(req, timeout=self.timeout)  # noqa: S310 - http(s) checked in __init__
        except urllib.error.HTTPError as e:
            body = e.read()[:300].decode("utf-8", "replace")
            if e.code == 404 and self.session_id:
                raise AdapterError(f"MCP session expired (404): {body}") from e
            if e.code in (401, 403):
                raise AdapterError(f"MCP server refused access ({e.code}): check the token or headers") from e
            raise AdapterError(f"MCP HTTP {e.code}: {body}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise AdapterError(f"MCP server unreachable at {self.url}: {getattr(e, 'reason', e)}") from e

    @staticmethod
    def _sse_messages(resp: Any) -> Any:
        data: list[str] = []
        for raw in resp:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
            elif not line and data:
                try:
                    yield json.loads("\n".join(data))
                except json.JSONDecodeError:
                    pass
                data = []
        if data:
            try:
                yield json.loads("\n".join(data))
            except json.JSONDecodeError:
                pass

    def request(self, method: str, params: dict[str, Any] | None = None, on_progress: ProgressFn | None = None, deadline: float | None = None) -> Any:
        rid = self._next
        self._next += 1
        resp = self._post({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}, init=(method == "initialize"))
        try:
            sid = resp.headers.get("Mcp-Session-Id")
            if sid and method == "initialize":
                self.session_id = sid
            if "text/event-stream" in (resp.headers.get("Content-Type") or "").lower():
                messages = self._sse_messages(resp)
            else:
                body = resp.read().decode("utf-8", "replace").strip()
                try:
                    parsed = json.loads(body) if body else []
                except json.JSONDecodeError as e:
                    raise AdapterError(f"MCP {method}: answer is not JSON: {body[:200]}") from e
                messages = iter(parsed if isinstance(parsed, list) else [parsed])
            for msg in messages:
                if deadline is not None and time.monotonic() > deadline:
                    raise AdapterError(f"MCP {method}: deadline reached")
                if not isinstance(msg, dict):
                    continue
                if msg.get("id") != rid:
                    _dispatch_progress(msg, params, on_progress)
                    continue
                if "error" in msg:
                    raise AdapterError(f"MCP {method} error: {(msg['error'] or {}).get('message')}")
                return msg.get("result")
        finally:
            resp.close()
        raise AdapterError(f"MCP {method}: no response in the answer")

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        self._post({"jsonrpc": "2.0", "method": method, "params": params or {}}).close()

    def initialize(self) -> dict[str, Any]:
        last: AdapterError | None = None
        for version in HTTP_PROTOCOL_VERSIONS:
            self.session_id = None
            self.protocol = None
            try:
                res = self.request("initialize", {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "usine", "version": __version__}}) or {}
            except AdapterError as e:  # an older server may refuse the version: try the next one
                last = e
                continue
            self.protocol = str(res.get("protocolVersion") or version)
            self.notify("notifications/initialized")
            return res
        raise last or AdapterError("MCP initialize failed")

    def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(20):  # tools/list is paginated
            res = self.request("tools/list", {"cursor": cursor} if cursor else {}) or {}
            tools.extend(res.get("tools", []))
            cursor = res.get("nextCursor")
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any], on_progress: ProgressFn | None = None, deadline: float | None = None) -> dict[str, Any]:
        return self.request("tools/call", _call_params(name, arguments, on_progress), on_progress=on_progress, deadline=deadline) or {}

    def close(self) -> None:
        if not self.session_id:
            return
        h = {**self.headers, "Mcp-Session-Id": self.session_id}
        if self.protocol:
            h["MCP-Protocol-Version"] = self.protocol
        try:
            urllib.request.urlopen(urllib.request.Request(self.url, headers=h, method="DELETE"), timeout=5).close()  # noqa: S310
        except Exception:
            pass  # a server may refuse DELETE; the session simply expires
        self.session_id = None

    def __enter__(self) -> McpHttpSession:
        self.initialize()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


def open_session(cfg: dict[str, Any], timeout: float = 60) -> McpSession | McpHttpSession:
    """The right transport for a server configuration: `url` (Streamable HTTP) or `command` (stdio)."""
    if cfg.get("url") and cfg.get("transport") in (None, "", "http", "streamable-http"):
        return McpHttpSession(str(cfg["url"]), headers=cfg.get("headers"), token_env=cfg.get("token_env"), timeout=timeout)
    cmd = cfg.get("command")
    if not cmd:
        raise AdapterError("no command or url configured")
    return McpSession(list(cmd), env=cfg.get("env"), cwd=cfg.get("cwd"), timeout=timeout)


def _session(manifest: ComponentManifest, timeout: float) -> McpSession | McpHttpSession:
    return open_session(manifest.execution.config, timeout=timeout)


def tool_arguments(manifest: ComponentManifest, ctx: RunContext) -> dict[str, Any]:
    """Build MCP tool keyword arguments from explicit inputs, falling back to schema-valid task params.

    The planner historically put tool arguments (prompt, image, mode, code...) in ``task.params`` while
    ``task.inputs`` stayed empty.  Sending only ctx.inputs called the tool with no argument.  We merge
    params whose keys the capability actually declares, and never forward bookkeeping such as blueprint_id.
    """
    explicit = ctx.inputs.get("arguments")
    if isinstance(explicit, dict):
        return dict(explicit)
    args = {k: v for k, v in ctx.inputs.items() if k != "tool"}
    spec = next((c for c in manifest.capabilities if c.name == ctx.task.capability), None)
    props = ((spec.inputs if spec is not None else {}) or {}).get("properties") or {}
    if props:
        for k, v in (ctx.params or {}).items():
            if k in props and k not in args and k != "tool":
                args[k] = v
    return args


_ERROR_START = re.compile(r"^\s*(?:error|erreur|failed|failure)\b\s*[:!\-\u2013]", re.I)
_TOOL_UNAVAILABLE = (
    "no 3d generator is enabled", "is switched off", "requires an api key", "api key is missing",
    "is not enabled", "is not configured", "not available in this configuration",
)


def tool_error_text(text: str) -> str | None:
    """Some MCP servers return a configuration/refusal message as plain text (isError stays false).

    Return the error line so the adapter fails the task instead of declaring an empty success that lets
    dependants run on nothing (an earlier production 21/12: generate_3d returned 'Error: No 3D generator is enabled')."""
    t = (text or "").strip()
    if not t:
        return None
    lower = t.lower()
    if _ERROR_START.search(t) or any(marker in lower for marker in _TOOL_UNAVAILABLE):
        return t.splitlines()[0][:500]
    return None


class McpAdapter(Adapter):
    name = "mcp"

    def check(self, manifest: ComponentManifest) -> tuple[bool, str]:
        try:
            with _session(manifest, timeout=15) as s:
                n = len(s.list_tools())
            return True, f"{n} tool(s)"
        except AdapterError as e:
            return False, str(e)

    def list_tools(self, manifest: ComponentManifest) -> list[dict[str, Any]]:
        with _session(manifest, timeout=15) as s:
            return s.list_tools()

    def run(self, manifest: ComponentManifest, ctx: RunContext) -> Result:
        from .. import consent

        verdict = consent.may_run(ctx.task, manifest.id, ctx.task.capability, store=ctx.artifacts.store, ticket_id=ctx.task.ticket_id)
        if not verdict["allowed"]:
            from ..events import EventBus

            EventBus(ctx.artifacts.store).emit(
                "consent.denied",
                f"appel MCP refusé sans consentement : {ctx.task.capability} ({verdict['level']} : {', '.join(verdict['reasons'])})",
                ticket_id=ctx.task.ticket_id,
                task_id=ctx.task.id,
                data={"component": manifest.id, "capability": ctx.task.capability, "level": verdict["level"], "reasons": verdict["reasons"]},
            )
            raise AdapterError(
                f"consentement explicite requis pour l'outil MCP {ctx.task.capability} "
                f"(niveau {verdict['level']} : {', '.join(verdict['reasons'])}); aucune décision « Allow {manifest.id} »."
            )
        cfg = manifest.execution.config
        tool = ctx.inputs.get("tool") or ctx.params.get("tool") or (cfg.get("tools") or {}).get(ctx.task.capability) or cfg.get("tool")
        if not tool:
            raise AdapterError("no tool name (config.tool, params.tool or inputs.tool)")
        args = tool_arguments(manifest, ctx)
        spec = next((c for c in manifest.capabilities if c.name == ctx.task.capability), None)
        if not cfg.get("allow_paid"):
            from ..capability_search import call_cost, cost_hint

            # decided by how this call runs (the tool's profile and its arguments), never by its description
            if call_cost(ctx.task.capability, args, spec.inputs if spec is not None else None) == "paid":
                hint = cost_hint(ctx.task.capability)
                raise AdapterError(
                    f"l'outil MCP {tool} utiliserait un service payant ou loué avec ces arguments : l'usine n'utilise aucune API payante "
                    f"(connecteur sans allow_paid)" + (f" ; mode local : {hint}" if hint else "")
                )

        def report(done: float, total: float, message: str) -> None:
            ctx.progress(int(done), int(total), message or tool)
            if message:
                ctx.log(f"{tool}: {message}")

        # idle timeout per message (a tool that reports progress may run long), hard deadline = the task's own
        with _session(manifest, timeout=max(5.0, min(ctx.remaining_s, 600))) as s:
            res = s.call_tool(tool, args, on_progress=report, deadline=ctx.deadline)
        content = res.get("content", [])
        text = "\n".join(c.get("text", "") for c in content if c.get("type") == "text")
        textual_error = tool_error_text(text)
        if res.get("isError") or textual_error:
            raise AdapterError(f"tool {tool} failed: {(textual_error or text)[:500]}")
        files = []
        for n, c in enumerate((c for c in content if c.get("type") in ("image", "audio") and c.get("data")), 1):
            # a picture or a sound given back by a tool is a production of the step, like any file
            mime = str(c.get("mimeType") or "application/octet-stream")
            ext = mime.rsplit("/", 1)[-1].split("+")[0]
            try:
                data = base64.b64decode(c["data"], validate=True)
            except ValueError as e:
                raise AdapterError(f"tool {tool} returned a damaged {c['type']}") from e
            files.append(ctx.save_bytes(f"result/{c['type']}_{n}.{ext}", data, kind="file", mime=mime).id)
        out: dict[str, Any] = {"content": [c for c in content if c.get("type") == "text"], "text": text}
        if files:
            out["files"] = files
        if res.get("structuredContent") is not None:
            out["data"] = res["structuredContent"]
        else:
            try:
                out["data"] = json.loads(text)
            except (json.JSONDecodeError, TypeError):
                pass
        return Result(outputs=out)
