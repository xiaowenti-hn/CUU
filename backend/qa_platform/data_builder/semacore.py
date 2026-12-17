"""Read the SIT ontology through the desktop's configured SemaCore connection."""

import json
import tomllib
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .errors import DataBuilderError

SIT_SPACE_ID = 24
MCP_PROTOCOL = "2025-03-26"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


def read_space_graph() -> dict:
    try:
        with (Path.home() / ".codex/config.toml").open("rb") as config_file:
            server = tomllib.load(config_file)["mcp_servers"]["semacore-write"]
        endpoint = server["url"]
        if urlsplit(endpoint).scheme not in {"http", "https"}:
            raise ValueError("HTTP endpoint required")
        configured_headers = server.get("http_headers", {})
    except (OSError, KeyError, ValueError, TypeError) as exc:
        raise DataBuilderError("未找到可用的 SemaCore 连接配置", status_code=503) from exc

    session_headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}

    def send(method: str, params: dict, request_id: int | None = None):
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        if request_id is not None:
            payload["id"] = request_id
        request = Request(endpoint, data=json.dumps(payload).encode(), headers=session_headers)
        for name, value in configured_headers.items():
            request.add_unredirected_header(name, value)
        with urlopen(request, timeout=15) as response:
            session_id = response.headers.get("Mcp-Session-Id")
            if session_id:
                session_headers["Mcp-Session-Id"] = session_id
            if request_id is None:
                return None
            if response.headers.get_content_type() == "text/event-stream":
                return _read_event_result(response, request_id)
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError("MCP response too large")
            return json.loads(raw)["result"]

    try:
        initialized = send("initialize", {
            "protocolVersion": MCP_PROTOCOL, "capabilities": {},
            "clientInfo": {"name": "qa-platform", "version": "0.1.0"},
        }, 1)
        session_headers["MCP-Protocol-Version"] = initialized["protocolVersion"]
        send("notifications/initialized", {})
        result = send("tools/call", {"name": "get_space_graph", "arguments": {"spaceId": SIT_SPACE_ID}}, 2)
        if result.get("isError"):
            raise ValueError("get_space_graph failed")
        graph = json.loads(result["content"][0]["text"])
        if graph["spaceId"] != SIT_SPACE_ID:
            raise ValueError("unexpected space")
        return graph
    except (URLError, OSError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise DataBuilderError(f"读取 SemaCore 空间 {SIT_SPACE_ID} 失败", status_code=502) from exc


def _read_event_result(response, request_id: int) -> dict:
    remaining = MAX_RESPONSE_BYTES
    data = []
    while remaining:
        line = response.readline(remaining + 1)
        if not line or len(line) > remaining:
            break
        remaining -= len(line)
        if line.startswith(b"data:"):
            data.append(line[5:].lstrip(b" ").rstrip(b"\r\n"))
        elif not line.strip() and data:
            message = json.loads(b"\n".join(data))
            if message.get("id") == request_id:
                return message["result"]
            data.clear()
    raise ValueError("MCP response has no result")
