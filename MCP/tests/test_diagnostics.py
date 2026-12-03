from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from novel_mcp.api_client import ApiClient, BackendUnavailableError
from novel_mcp.config import McpSettings
from novel_mcp.mcp_server import create_server


def test_api_trace_timeout_and_redaction(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    marker = "private-marker-83f9"
    seen: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["X-Novel-Trace-Id"])
        assert marker not in str(request.headers)
        if request.url.path == "/timeout":
            raise httpx.ReadTimeout("private timeout marker", request=request)
        return httpx.Response(200, json={"ok": True})

    async def run() -> None:
        client = ApiClient(
            McpSettings(api_url="http://api.test"),
            transport=httpx.MockTransport(handler),
        )
        try:
            await client.request_json("GET", "/health", params={"secret": marker})
            with pytest.raises(BackendUnavailableError):
                await client.request_json("GET", "/timeout")
        finally:
            await client.aclose()

    asyncio.run(run())
    assert len(seen) == 2
    assert len(seen[0]) == 36
    files = list(tmp_path.glob("mcp-*.jsonl"))
    assert len(files) == 1
    logs = files[0].read_text(encoding="utf-8")
    rows = [json.loads(line) for line in logs.splitlines()]
    assert any(row["event"] == "http_end" and row.get("status") == 200 for row in rows)
    assert any(
        row["event"] == "http_end" and row.get("exception_type") == "ReadTimeout"
        for row in rows
    )
    assert marker not in logs


def test_call_tool_records_success_and_domain_error(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    server = create_server(McpSettings(api_url="http://127.0.0.1:8765"))

    async def success_tool() -> dict[str, bool]:
        return {"ok": True}

    async def domain_tool() -> dict[str, Any]:
        return {"ok": False, "error": {"code": "NOT_FOUND", "secret": "hidden"}}

    server.add_tool(success_tool, name="diagnostic_success", structured_output=True)
    server.add_tool(domain_tool, name="diagnostic_domain", structured_output=True)

    async def run() -> None:
        try:
            await server.call_tool("diagnostic_success", {})
            await server.call_tool("diagnostic_domain", {})
            with pytest.raises(Exception):  # noqa: B017
                await server.call_tool("private-unknown-tool", {})
        finally:
            await server.aclose()

    asyncio.run(run())
    logs = "".join(
        path.read_text(encoding="utf-8") for path in tmp_path.glob("*.jsonl")
    )
    rows = [json.loads(line) for line in logs.splitlines()]
    assert any(
        row["event"] == "tool_end" and row["result"] == "success" for row in rows
    )
    assert any(row.get("error_code") == "NOT_FOUND" for row in rows)
    assert any(row.get("tool") == "unknown" for row in rows)
    assert "hidden" not in logs


def test_disabled_mcp_logging(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("NOVEL_LOG_ENABLED", "false")
    from novel_mcp.diagnostics import close_logging, start_logging

    instance, logger = start_logging()
    try:
        logger.info("event")
    finally:
        close_logging(instance)
    assert not list(tmp_path.glob("*.jsonl"))
