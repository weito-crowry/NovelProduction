from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from time import monotonic
from typing import Any

import httpx
import pytest

import novel_mcp.diagnostics as diagnostics
import novel_mcp.runtime_monitor as runtime_monitor
from novel_mcp.api_client import ApiClient, BackendUnavailableError
from novel_mcp.config import McpSettings
from novel_mcp.diagnostics import _pid_alive, _prune_logs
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

    async def malformed_code_tool() -> dict[str, Any]:
        return {"ok": False, "error": {"code": ["private"], "secret": "hidden"}}

    server.add_tool(success_tool, name="diagnostic_success", structured_output=True)
    server.add_tool(domain_tool, name="diagnostic_domain", structured_output=True)
    server.add_tool(
        malformed_code_tool, name="diagnostic_malformed", structured_output=True
    )

    async def run() -> None:
        try:
            await server.call_tool("diagnostic_success", {})
            await server.call_tool("diagnostic_domain", {})
            malformed = await server.call_tool("diagnostic_malformed", {})
            assert malformed.structured_content["error"]["code"] == ["private"]
            with pytest.raises(Exception):  # noqa: B017
                await server.call_tool("private-unknown-tool", {})
            await server.aclose()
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
    assert any(row["event"] == "mcp_stop" and row["phase"] == "closing" for row in rows)
    assert sum(row["event"] == "mcp_stop" for row in rows) == 1
    assert "hidden" not in logs


def test_mcp_tool_http_trace_ids_match_and_are_isolated_concurrently(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    marker = "trace-secret-bd73"
    headers: list[str] = []
    inflight_snapshots: list[dict[str, Any]] = []

    async def transport(request: httpx.Request) -> httpx.Response:
        headers.append(request.headers["X-Novel-Trace-Id"])
        inflight_snapshots.append(server._monitor._snapshot())
        return httpx.Response(200, json={"ok": True})

    server = create_server(
        McpSettings(api_url="http://api.test"),
        transport=httpx.MockTransport(transport),
    )

    async def trace_probe() -> dict[str, Any]:
        return await server._api_client.request_json(
            "GET", "/safe", params={"private": marker}
        )

    server.add_tool(trace_probe, name="trace_probe", structured_output=True)

    async def run() -> None:
        try:
            await asyncio.gather(
                server.call_tool("trace_probe", {}),
                server.call_tool("trace_probe", {}),
            )
        finally:
            await server.aclose()

    asyncio.run(run())
    assert len(headers) == 2 and len(set(headers)) == 2
    assert all(
        snapshot["inflight_count"] == 2
        and snapshot["tool_inflight_count"] == 1
        and snapshot["http_inflight_count"] == 1
        for snapshot in inflight_snapshots
    )
    assert server._monitor._snapshot()["inflight_count"] == 0
    logs = "".join(
        path.read_text(encoding="utf-8") for path in tmp_path.glob("mcp-*.jsonl")
    )
    rows = [json.loads(line) for line in logs.splitlines()]
    for trace_id in headers:
        related = [row for row in rows if row.get("trace_id") == trace_id]
        assert {row["event"] for row in related} >= {
            "tool_start",
            "http_start",
            "http_end",
            "tool_end",
        }
    assert marker not in logs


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


def test_mcp_retention_prunes_old_rotation_and_preserves_live_group(
    tmp_path: Path,
) -> None:
    import os

    now = 2_000_000_000.0
    old = now - 15 * 24 * 60 * 60
    expired = []
    for suffix in ("", ".1", ".5"):
        path = tmp_path / f"mcp-81001-{'a' * 32}.jsonl{suffix}"
        path.write_text("{}\n", encoding="utf-8")
        os.utime(path, (old, old))
        expired.append(path)
    live = tmp_path / f"mcp-81002-{'b' * 32}.jsonl"
    live.write_text("{}\n", encoding="utf-8")
    os.utime(live, (old, old))
    unrelated = tmp_path / f"api-81003-{'c' * 32}.jsonl"
    unrelated.write_text("keep", encoding="utf-8")

    _prune_logs(
        tmp_path,
        current_pid=81003,
        now=now,
        pid_alive=lambda pid: pid == 81002,
    )

    assert all(not path.exists() for path in expired)
    assert live.exists() and unrelated.exists()
    assert _pid_alive(os.getpid())
    assert not _pid_alive(2**30)


def test_mcp_server_monitor_lifecycle_and_heartbeat(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    server = create_server(McpSettings(api_url="http://api.test"))
    server._monitor.interval = 0.01
    server._monitor.progress_interval = 0.005
    server._monitor.prune_interval = 0.02
    server._monitor._process_metrics = lambda: {
        "rss_bytes": 123,
        "handle_count": 4,
        "thread_count": 2,
    }
    prune_calls: list[Path] = []

    def fail_prune(folder: Path, **_: Any) -> None:
        prune_calls.append(folder)
        raise OSError("private prune failure")

    server._monitor._prune = fail_prune
    log_path = Path(server._diagnostic_logger.handlers[0].baseFilename)

    async def run() -> None:
        assert await server.start_monitor()
        thread = server._monitor._thread
        await asyncio.sleep(0.065)
        await server.aclose()
        await server.aclose()
        assert thread is not None and not thread.is_alive()

    asyncio.run(run())
    rows = [
        json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()
    ]
    assert sum(row["event"] == "heartbeat" for row in rows) >= 2
    assert prune_calls
    assert sum(row["event"] == "mcp_stop" for row in rows) == 1
    assert not any(
        thread.name == "novel-mcp-diagnostic-monitor"
        for thread in __import__("threading").enumerate()
    )


def test_mcp_server_monitor_is_disabled_with_logging(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("NOVEL_LOG_ENABLED", "false")
    server = create_server(McpSettings(api_url="http://api.test"))
    try:
        assert not asyncio.run(server.start_monitor())
        assert server._monitor._thread is None
    finally:
        asyncio.run(server.aclose())


def test_mcp_startup_prune_failure_keeps_file_logging(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import novel_mcp.diagnostics as diagnostics

    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    monkeypatch.setattr(
        diagnostics,
        "_prune_logs",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError()),
    )
    instance, logger = diagnostics.start_logging()
    diagnostics.event(logger, "test")
    diagnostics.close_logging(instance)
    assert list(tmp_path.glob("mcp-*.jsonl"))


def test_mcp_tool_cancellation_clears_monitor_inflight(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    server = create_server(McpSettings(api_url="http://api.test"))
    server._monitor.interval = 0.01

    async def wait_tool() -> dict[str, bool]:
        await asyncio.Event().wait()
        return {"ok": True}

    server.add_tool(wait_tool, name="wait_tool", structured_output=True)
    log_path = Path(server._diagnostic_logger.handlers[0].baseFilename)

    async def run() -> None:
        assert await server.start_monitor()
        call = asyncio.create_task(server.call_tool("wait_tool", {}))
        await asyncio.sleep(0.02)
        assert server._monitor._snapshot()["inflight_count"] > 0
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        assert server._monitor._snapshot()["inflight_count"] == 0
        await server.aclose()

    asyncio.run(run())
    rows = [
        json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()
    ]
    assert any(row["event"] == "tool_end" and row["result"] == "cancel" for row in rows)


def test_invalid_log_level_falls_back_to_info_and_warns(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("NOVEL_LOG_LEVEL", "NOT_A_LEVEL")
    monkeypatch.setattr(diagnostics, "_WARNED", False)

    instance, logger = diagnostics.start_logging()
    try:
        assert logger.level == logging.INFO
        diagnostics.event(logger, "fallback")
    finally:
        diagnostics.close_logging(instance)

    assert "diagnostics unavailable" in capsys.readouterr().err
    rows = [
        json.loads(line)
        for path in tmp_path.glob("mcp-*.jsonl")
        for line in path.read_text(encoding="utf-8").splitlines()
    ]
    assert any(row["event"] == "fallback" for row in rows)


def test_logging_directory_failure_uses_null_handler(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    not_a_directory = tmp_path / "file"
    not_a_directory.write_text("occupied", encoding="utf-8")
    monkeypatch.setenv("NOVEL_LOG_DIR", str(not_a_directory))
    monkeypatch.setattr(diagnostics, "_WARNED", False)

    instance, logger = diagnostics.start_logging()
    try:
        assert len(logger.handlers) == 1
        assert isinstance(logger.handlers[0], logging.NullHandler)
        diagnostics.event(logger, "discarded")
    finally:
        diagnostics.close_logging(instance)

    assert "diagnostics unavailable" in capsys.readouterr().err
    assert not list(tmp_path.glob("*.jsonl"))


def test_warning_write_failure_is_ignored(monkeypatch: Any) -> None:
    class BrokenStderr:
        def write(self, _text: str) -> None:
            raise OSError("private stderr detail")

    monkeypatch.setattr(diagnostics, "_WARNED", False)
    monkeypatch.setattr(diagnostics.sys, "stderr", BrokenStderr())

    diagnostics._warn_once()
    diagnostics._warn_once()

    assert diagnostics._WARNED


def test_pid_permission_and_unknown_errors_are_treated_as_alive(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(diagnostics.sys, "platform", "linux")

    def deny(_pid: int, _signal: int) -> None:
        raise PermissionError

    monkeypatch.setattr(diagnostics.os, "kill", deny)
    assert _pid_alive(91001)

    def unknown(_pid: int, _signal: int) -> None:
        raise OSError("unavailable")

    monkeypatch.setattr(diagnostics.os, "kill", unknown)
    assert _pid_alive(91002)


def test_retention_keeps_newest_twenty_and_continues_after_unlink_failure(
    tmp_path: Path, monkeypatch: Any
) -> None:
    now = 2_000_000_000.0
    groups: list[Path] = []
    for index in range(1, 23):
        path = tmp_path / f"mcp-{92000 + index}-{'a' * 32}.jsonl"
        path.write_text("{}\n", encoding="utf-8")
        os.utime(path, (now - index, now - index))
        groups.append(path)
    original_unlink = Path.unlink
    warnings: list[str] = []

    def unlink(path: Path, *args: Any, **kwargs: Any) -> None:
        if path == groups[-1]:
            raise OSError("private delete failure")
        original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    _prune_logs(
        tmp_path,
        now=now,
        current_pid=99999,
        pid_alive=lambda _pid: False,
        warn=lambda: warnings.append("warned"),
    )

    assert all(path.exists() for path in groups[:20])
    assert not groups[20].exists()
    assert groups[21].exists()
    assert warnings == ["warned"]


def test_runtime_snapshot_keeps_metrics_failure_null_and_validates_kind(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    server = create_server(McpSettings(api_url="http://api.test"))
    server._monitor._started_at = monotonic()

    def fail_metrics() -> dict[str, int | None]:
        raise OSError("private metrics failure")

    server._monitor._process_metrics = fail_metrics
    request_id = server._monitor.begin(kind="tool")
    try:
        with pytest.raises(ValueError, match="unsupported inflight kind"):
            server._monitor.begin(kind="secret")
        snapshot = server._monitor._snapshot()
        assert snapshot["rss_bytes"] is None
        assert snapshot["handle_count"] is None
        assert snapshot["thread_count"] is None
        assert snapshot["inflight_count"] == 1
        assert snapshot["tool_inflight_count"] == 1
    finally:
        server._monitor.finish(request_id)
        asyncio.run(server.aclose())

    assert server._monitor._snapshot()["inflight_count"] == 0


def test_runtime_monitor_thread_start_failure_cleans_up_task(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    server = create_server(McpSettings(api_url="http://api.test"))

    class FailingThread:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def start(self) -> None:
            raise RuntimeError("private thread startup failure")

    monkeypatch.setattr(runtime_monitor, "Thread", FailingThread)

    async def run() -> None:
        assert not await server.start_monitor()
        assert server._monitor._thread is None
        assert server._monitor._loop_task is None
        await server.aclose()

    asyncio.run(run())
