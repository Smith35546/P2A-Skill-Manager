"""Read-only MCP tools for the local Skill catalog over stdio."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from queue import Full, Queue, ShutDown
import re
import sqlite3
import stat
import sys
from threading import Thread
import time

from p2a import __version__
from p2a.catalog import (AmbiguousSkill, Catalog, CatalogScopeError, DEFAULT_SEARCH_LIMIT, MAX_CATEGORY_LENGTH,
                         MAX_ID_LENGTH, MAX_LIMIT, MAX_OFFSET, MAX_QUERY_LENGTH, MAX_SEARCH_LIMIT,
                         _EVIDENCE_FIELDS)
from p2a.contracts import canonical
from p2a.skill_document import ManagerError
from p2a.monitor_diagnostics import DiagnosticStream


PROTOCOL = "2025-11-25"
STRUCTURED_PROTOCOLS = {PROTOCOL, "2025-06-18"}
SUPPORTED_PROTOCOLS = STRUCTURED_PROTOCOLS | {"2025-03-26"}
STABLE_SKILL_ID = re.compile(r"sk-[0-9a-f]{32}")
DIAGNOSTIC_QUEUE_LIMIT = 64
DIAGNOSTIC_SHUTDOWN_SECONDS = 0.1


def _tool(name, description, properties, required=()):
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    }


CATEGORY = {"type": "string", "minLength": 1, "maxLength": MAX_CATEGORY_LENGTH}
LIMIT = {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT}
OFFSET = {"type": "integer", "minimum": 0, "maximum": MAX_OFFSET, "default": 0,
          "description": "Use the next_offset returned by the preceding page."}
TOOLS = {
    tool["name"]: tool for tool in (
        _tool("list_skill_catalog", "Browse published Skills or their categories in this session's catalog.", {
            "view": {"type": "string", "enum": ["skills", "categories"],
                     "description": "Defaults to categories, or skills when category is supplied."},
            "category": {**CATEGORY, "description": "List the compact pages of Skills in this exact category."},
            "limit": {**LIMIT, "default": 50}, "offset": OFFSET,
        }),
        _tool("search_skills", "Find published Skills using focused keywords or a short specialist request. "
              "Results include stable IDs, capability summaries, profile status and a brief match_reason.", {
            "query": {"type": "string", "minLength": 1, "maxLength": MAX_QUERY_LENGTH,
                      "description": "Use terms for one specialist need. Literal matches with positive "
                                     "evidence take precedence. Focused matches in the name, description "
                                     "or positive profile fields can supplement a search when there is no "
                                     "literal hit or a query term has only text-only or category support. "
                                     "Check applicability before loading."},
            "category": CATEGORY,
            "limit": {"type": "integer", "minimum": 1, "default": DEFAULT_SEARCH_LIMIT,
                      "description": f"Omit for {DEFAULT_SEARCH_LIMIT} candidates. Larger positive values are "
                                     f"accepted but results are capped at {MAX_SEARCH_LIMIT} candidates."},
            "offset": OFFSET,
        }, ("query",)),
        _tool("get_skill_content", "Read a published Skill's stored instructions or one of its listed "
              "attachments by catalog ID.", {
            "skill_id": {"type": "string", "minLength": 1, "maxLength": MAX_ID_LENGTH,
                         "description": "Use the exact stable ID from search or the catalog."},
            "attachment": {"type": "string", "minLength": 1,
                           "description": "Exact relative path from the Skill's attachment list."},
            "include_profile": {"type": "boolean", "default": False,
                                "description": "Include the complete structured ability profile on request."},
        }, ("skill_id",)),
    )
}

USAGE_DATES = {key: {"type": "string", "minLength": 10, "maxLength": 10,
                     "description": description} for key, description in (
                         ("start", "Inclusive UTC date (YYYY-MM-DD)"),
                         ("end", "Exclusive UTC date (YYYY-MM-DD)"))}
USAGE_TOOLS = {
    tool["name"]: tool for tool in (
        _tool("get_usage_summary", "Observed Token statistics for streams explicitly shared with this process. "
              "With multiple streams, only verified root intervals are aggregated. For a single stream, cumulative "
              "and context are the latest observations. Use get_session_usage for individual breakdowns.", USAGE_DATES),
        _tool("get_session_usage", "Observed Token statistics and breakdowns for the explicitly authorized "
              "local alias. This server does not infer or enumerate host conversations.", {
                  **USAGE_DATES, "stream": {"type": "string", "minLength": 1, "maxLength": 64}
              }, ("stream",)),
    )
}


def _response(request_id, **body):
    return {"jsonrpc": "2.0", "id": request_id, **body}


def _error(request_id, code, message):
    return _response(request_id, error={"code": code, "message": message})


def _tool_error(request_id, message, data=None, structured=False):
    result = {
        "content": [{"type": "text", "text": message}], "isError": True,
    }
    if data is not None:
        result["content"].append({"type": "text", "text": canonical(data)})
        if structured:
            result["structuredContent"] = data
    return _response(request_id, result=result)


def _invalid_constant(_value):
    raise ValueError("Invalid JSON constant")


def _valid_argument(value, schema):
    if schema["type"] == "integer":
        return type(value) is int and schema["minimum"] <= value <= schema.get("maximum", value)
    if schema["type"] == "boolean":
        return type(value) is bool
    if not isinstance(value, str):
        return False
    if "enum" in schema:
        return value in schema["enum"]
    length = len(value)
    return schema["minLength"] <= length <= schema.get("maxLength", length)


def _summarize_result(diagnostic, payload):
    if "skill" in payload:
        skill_id = payload["skill"]["skill_id"]
        if STABLE_SKILL_ID.fullmatch(skill_id):
            diagnostic["skill_id"] = skill_id
        diagnostic.update(status="ok", result_count=1)
        return
    rows = payload.get("skills", payload.get("categories"))
    diagnostic.update(status="ok" if rows else "empty", result_count=len(rows))
    if diagnostic["tool"] == "search_skills":
        candidates = []
        for row in rows:
            if STABLE_SKILL_ID.fullmatch(row["skill_id"]):
                fields = {part.partition(": ")[0] for part in row["match_reason"].split("; ")}
                candidates.append({"skill_id": row["skill_id"],
                                   "evidence_fields": [field for field in _EVIDENCE_FIELDS if field in fields]})
        diagnostic["candidates"] = candidates


def _write_diagnostic(pending, event, *, response, scope, response_bytes, elapsed_ns):
    if "error" in response:
        event.update(status="rpc_error", rpc_code=response["error"]["code"])
    event.setdefault("status", "tool_error")
    event.update(schema_version=1, timestamp=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                 scope=scope, response_bytes=response_bytes, duration_ms=round(elapsed_ns / 1_000_000, 3))
    def encode(data):
        return (canonical(data) + "\n").encode("ascii")

    if isinstance(pending, DiagnosticStream):
        pending.emit(event, encode)
        return
    try:
        pending.put_nowait(encode(event))
    except (Full, ShutDown):
        # The sink may be slow, unread or closed. The MCP loop never waits for it.
        pass


def _drain_diagnostics(pending, output=None):
    owned = None
    try:
        if output is None:
            descriptor = sys.stderr.fileno()
        else:
            if not os.fspath(output).lower().endswith(".jsonl") or os.path.islink(output):
                raise ValueError("Diagnostic output must be a local JSONL trace")
            flags = os.O_RDWR | os.O_APPEND | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            try:
                owned = os.open(output, flags | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                owned = os.open(output, flags)
                info = os.fstat(owned)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("Diagnostic output is not a regular unlinked trace")
                line, separator, _ = os.read(owned, 16384).partition(b"\n")
                header = json.loads(line) if separator else None
                if (not isinstance(header, dict) or header.get("schema_version") != 2 or
                    not re.fullmatch(r"[0-9a-f]{32}", str(header.get("instance_id", ""))) or
                    type(header.get("sequence")) is not int or "queue_rejections_total" not in header or
                    header.get("tool") not in TOOLS):
                    raise ValueError("Existing file is not a P2A diagnostic trace")
            descriptor = owned
        while True:
            frame = pending.get()
            while frame:
                written = os.write(descriptor, frame)
                if written == 0:
                    raise OSError("stderr accepted no diagnostic bytes")
                frame = frame[written:]
    except ShutDown:
        return
    except (AttributeError, OSError, ValueError):
        pending.shutdown(immediate=True)
    finally:
        if owned is not None:
            os.close(owned)


@contextmanager
def _diagnostic_output(enabled, version=1, output=None):
    if not enabled:
        yield None
        return
    pending = Queue(maxsize=DIAGNOSTIC_QUEUE_LIMIT)
    writer = Thread(target=_drain_diagnostics, args=(pending, output), daemon=True, name="p2a-diagnostics")
    try:
        writer.start()
    except RuntimeError:
        yield None
        return
    try:
        yield DiagnosticStream(pending) if version == 2 else pending
    finally:
        pending.shutdown()
        writer.join(timeout=DIAGNOSTIC_SHUTDOWN_SECONDS)


class _Session:
    def __init__(self, catalog, usage=None, share_plugin_usage=False):
        self.catalog = catalog
        self.usage = usage
        self.tools = TOOLS if usage is None else TOOLS | USAGE_TOOLS
        if usage and share_plugin_usage:
            original = USAGE_TOOLS["get_usage_summary"]
            self.tools["get_usage_summary"] = _tool(original["name"], original["description"],
                {**USAGE_DATES,"plugin":{"type":"boolean","description":
                    "True for separately authorized catalog response statistics across MCP processes. "
                    "Reference encoding only, unrelated to individual host sessions."}})
        self.protocol = None
        self.ready = False

    def handle(self, line, diagnostic=None):
        try:
            request = json.loads(line.decode("utf-8"), parse_constant=_invalid_constant)
        except (ValueError, RecursionError):
            return _error(None, -32700, "Parse error")
        if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
            return _error(None, -32600, "Invalid request")
        method = request.get("method")
        if not isinstance(method, str):
            return _error(None, -32600, "Invalid request")
        if "id" not in request:
            if method == "notifications/initialized" and self.protocol is not None:
                self.ready = True
            return None

        request_id = request["id"]
        if type(request_id) not in (int, str):
            return _error(None, -32600, "Invalid request ID")
        params = request.get("params", {})
        if not isinstance(params, dict):
            return _error(request_id, -32602, "Parameters must be an object")
        if method == "ping":
            return _response(request_id, result={})
        if method == "initialize":
            return self.initialize(request_id, params)
        if method not in {"tools/list", "tools/call"}:
            return _error(request_id, -32601, "Method not found")
        if not self.ready:
            return _error(request_id, -32002, "Server not initialized")
        if method == "tools/list":
            if "cursor" in params:
                return _error(request_id, -32602, "Invalid cursor")
            return _response(request_id, result={"tools": list(self.tools.values())})
        return self.call_tool(request_id, params, diagnostic)

    def initialize(self, request_id, params):
        if self.protocol is not None:
            return _error(request_id, -32600, "Server already initialized")
        version = params.get("protocolVersion")
        capabilities = params.get("capabilities")
        client = params.get("clientInfo")
        if (not isinstance(version, str) or not version or not isinstance(capabilities, dict)
                or not isinstance(client, dict) or not isinstance(client.get("name"), str)
                or not isinstance(client.get("version"), str)):
            return _error(request_id, -32602, "Invalid initialization parameters")
        self.protocol = version if version in SUPPORTED_PROTOCOLS else PROTOCOL
        return _response(request_id, result={
            "protocolVersion": self.protocol,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "p2a-skill-catalog", "version": __version__},
            "instructions": "This read-only catalog offers published guidance scoped to this session. "
                            "Prefer targeted keyword search for concrete needs. Consider candidate capabilities "
                            "and limitations, then read only applicable stored instructions and necessary attachments. "
                            "Text-only hits are unconfirmed clues, and stale summaries may be out of date.",
        })

    def call_tool(self, request_id, params, diagnostic=None):
        name = params.get("name")
        arguments = params.get("arguments", {})
        if not isinstance(name, str) or not isinstance(arguments, dict):
            return _error(request_id, -32602, "Expected a tool name and an arguments object")
        if name not in self.tools:
            return _error(request_id, -32602, "Unknown tool")
        if diagnostic is not None and name in TOOLS:
            diagnostic["tool"] = name
            if name == "get_skill_content":
                diagnostic["operation"] = "attachment" if "attachment" in arguments else "body"
        schema = self.tools[name]["inputSchema"]
        properties = schema["properties"]
        if arguments.keys() - properties.keys() or set(schema["required"]) - arguments.keys():
            return _tool_error(request_id, "Missing or unexpected tool arguments")
        if not all(_valid_argument(value, properties[key]) for key, value in arguments.items()):
            return _tool_error(request_id, "Tool arguments do not match the input schema")

        if name in USAGE_TOOLS:
            from p2a.monitor_usage import aggregate, query
            path, permitted = self.usage
            requested = arguments.pop("stream", None)
            if name == "get_session_usage" and requested not in permitted:
                return _tool_error(request_id, "Usage unavailable for this stream")
            try:
                if arguments.pop("plugin", False):
                    from p2a.plugin_usage import report
                    payload = report(path, self.catalog, **arguments)
                    payload["groups_truncated"] = len(payload["groups"]) > 20
                    payload["groups"] = payload["groups"][:20]
                elif requested is None and len(permitted) > 1:
                    payload = aggregate(path, permitted, **arguments)
                else:
                    payload = query(path, requested or permitted[0], detail=name == "get_session_usage", **arguments)
            except (ValueError, OSError, sqlite3.Error, CatalogScopeError, ManagerError):
                payload = None
            if payload is None:
                return _tool_error(request_id, "Usage unavailable for this stream or date range")
            if name == "get_usage_summary":
                payload.pop("stream", None)
            return self.tool_result(request_id, payload)

        try:
            if name == "list_skill_catalog":
                view = arguments.pop("view", "skills" if "category" in arguments else "categories")
                if view == "categories":
                    if "category" in arguments:
                        return _tool_error(request_id, "The category filter applies to the skills view")
                    payload = self.catalog.list_categories(**arguments)
                else:
                    payload = self.catalog.list_skill_catalog(**arguments, page=True)
            elif name == "search_skills":
                payload = self.catalog.search_skills(**arguments, page=True)
            else:
                data = self.catalog.get_skill_content(**arguments)
                if data is None:
                    if diagnostic is not None:
                        diagnostic["status"] = "unavailable"
                    return _tool_error(request_id, "Skill content is unavailable")
                payload = {"skill": data}
        except CatalogScopeError:
            return _error(request_id, -32603, "Catalog project scope is unavailable")
        except AmbiguousSkill as exc:
            return _tool_error(request_id, "Ambiguous Skill name. Use a visible candidate ID.",
                               {"error": "ambiguous_skill", "candidates": exc.candidates},
                               structured=self.protocol in STRUCTURED_PROTOCOLS)
        except (ManagerError, UnicodeError):
            return _tool_error(request_id, "Tool arguments do not match the input schema")
        except sqlite3.Error:
            return _error(request_id, -32603, "Catalog unavailable")
        if diagnostic is not None:
            _summarize_result(diagnostic, payload)
        return self.tool_result(request_id, payload)

    def tool_result(self, request_id, payload):
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        result = {"content": [{"type": "text", "text": text}]}
        if self.protocol in STRUCTURED_PROTOCOLS:
            result["structuredContent"] = payload
        return _response(request_id, result=result)


def serve(store, *, project=None, diagnostics=False, diagnostics_version=1, diagnostics_file=None,
          usage=None, plugin_db=None, share_plugin_usage=False):
    """Serve one stdio client until the client closes its input."""
    from p2a.plugin_usage import capture
    with Catalog(store, writable=False, project=project) as catalog, _diagnostic_output(
        diagnostics or diagnostics_file is not None, 2 if diagnostics_file else diagnostics_version, diagnostics_file
    ) as pending, capture(plugin_db, catalog) as recorder:
        session = _Session(catalog, usage, share_plugin_usage)
        scope = "shared" if project is None else "project"
        for line in sys.stdin.buffer:
            diagnostic = {} if pending is not None or recorder is not None else None
            started = time.perf_counter_ns() if pending is not None else 0
            response = session.handle(line, diagnostic)
            if response is not None:
                frame = (canonical(response) + "\n").encode("utf-8")
                elapsed = time.perf_counter_ns() - started if diagnostic else 0
                sys.stdout.buffer.write(frame)
                sys.stdout.buffer.flush()
                if diagnostic and recorder is not None:
                    recorder.submit(diagnostic, frame)
                if diagnostic and pending is not None:
                    _write_diagnostic(pending, diagnostic, response=response, scope=scope,
                                      response_bytes=len(frame), elapsed_ns=elapsed)
