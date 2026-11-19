"""One request per process, running the MCP client and server in their own venv."""
from __future__ import annotations

import asyncio
import importlib.metadata
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from early_winter.yahoo_mcp import (  # noqa: E402
    ALLOWED_TOOLS, MAX_OUTPUT_BYTES, MAX_REQUEST_BYTES, SERVER_VERSION,
    _now, safe_child_environment, validate_request,
)


async def execute(request):
    from mcp import Client, StdioServerParameters

    tool = request.get("tool")
    arguments = validate_request(tool, request.get("arguments"))
    timeout = request.get("timeout_seconds", 55)
    if type(timeout) not in (float, int) or not 1 <= timeout <= 120:
        raise ValueError("invalid_timeout")
    if importlib.metadata.version("benethos-yahoo-finance-mcp") != SERVER_VERSION:
        raise ValueError("server_version_mismatch")
    params = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-m", "benethos_yahoo_finance_mcp", "--transport", "stdio", "--no-cache", "--log-level", "ERROR"],
        env=safe_child_environment(), cwd=ROOT,
    )
    async with asyncio.timeout(timeout):
        async with Client(params) as client:
            info = client.server_info
            if info.name != "benethos-yahoo-finance-mcp" or info.version != SERVER_VERSION:
                raise ValueError("server_identity_mismatch")
            listed = await client.list_tools()
            tools = {item.name: item for item in listed.tools}
            base = {"status": "ok", "server_version": info.version, "server_name": info.name,
                    "protocol_version": client.protocol_version, "mcp_handshake_verified": True,
                    "diagnostics": {}, "captured_at": _now()}
            if tool == "server_status":
                base["data"] = {"tools": sorted(set(tools) & ALLOWED_TOOLS), "transport": "stdio"}
                return base
            selected = tools.get(tool)
            if selected is None or selected.annotations is None or not selected.annotations.read_only_hint:
                raise ValueError("tool_not_verified_read_only")
            result = await client.call_tool(tool, arguments)
            base["captured_at"] = _now()
            if result.is_error:
                # Server error bodies can include arbitrary upstream response text.
                error_text = " ".join(getattr(item, "text", "") for item in result.content).lower()
                code = "rate_limited" if "rate" in error_text and "limit" in error_text else "upstream_tool_error"
                if "no data" in error_text or "not found" in error_text or "equity" in error_text:
                    code = "data_unavailable"
                return {**base, "status": "error", "data": None, "diagnostics": {"code": code}}
            data = result.structured_content
            if data is None:
                texts = [item.text for item in result.content if getattr(item, "type", None) == "text"]
                if len(texts) != 1:
                    raise ValueError("invalid_tool_content")
                data = json.loads(texts[0])
            if tool == "search" and isinstance(data, dict) and set(data) == {"result"}:
                data = data["result"]
            if not isinstance(data, (dict, list)):
                raise ValueError("invalid_tool_data")
            return {**base, "data": data}


def main():
    try:
        raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
        if len(raw) > MAX_REQUEST_BYTES:
            raise ValueError("request_too_large")
        request = json.loads(raw)
        if not isinstance(request, dict) or set(request) - {"tool", "arguments", "timeout_seconds"}:
            raise ValueError("invalid_request")
        result = asyncio.run(execute(request))
    except Exception as exc:
        # Do not expose environment, server stderr, exception bodies or credentials.
        result = {"status": "error", "data": None, "server_version": SERVER_VERSION,
                  "captured_at": _now(), "diagnostics": {"code": "mcp_bridge_error", "error_type": type(exc).__name__}}
    encoded = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(encoded) > MAX_OUTPUT_BYTES:
        encoded = json.dumps({"status": "error", "data": None, "server_version": SERVER_VERSION,
                              "captured_at": _now(), "diagnostics": {"code": "output_limit_exceeded"}}).encode("utf-8")
    sys.stdout.buffer.write(encoded)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
