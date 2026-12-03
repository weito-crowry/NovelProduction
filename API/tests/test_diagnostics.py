from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi.testclient import TestClient

from novel_api.app import create_app
from novel_api.config import ApiSettings
from novel_api.diagnostics import SafeRotatingHandler, _pid_alive, _prune_logs
from novel_api.runtime_monitor import RuntimeMonitor, _process_metrics


def _read_events(folder: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for path in folder.glob("*.jsonl*")
        for line in path.read_text(encoding="utf-8").splitlines()
    ]


def test_api_diagnostic_log_lifecycle_and_redaction(
    tmp_path: Path, monkeypatch: Any
) -> None:
    log_dir = tmp_path / "logs"
    monkeypatch.setenv("NOVEL_LOG_DIR", str(log_dir))
    monkeypatch.setenv("NOVEL_LOG_ENABLED", "true")
    marker = "private-marker-7e4c"
    trace_id = "12345678-1234-5678-1234-567812345678"
    app = create_app(ApiSettings(data_root=tmp_path / "data"))

    with TestClient(app) as client:
        response = client.get(
            f"/api/v1/health?secret={marker}",
            headers={"x-novel-trace-id": trace_id, "x-private": marker},
        )
        assert response.status_code == 200
        missing = client.get("/api/v1/no-such-route")
        assert missing.status_code == 404

    events = _read_events(log_dir)
    names = [row["event"] for row in events]
    assert names.count("api_start") == 1
    assert names.count("api_stop") == 1
    start = next(row for row in events if row["event"] == "request_start")
    end = next(row for row in events if row["event"] == "request_end")
    assert start["trace_id"] == str(UUID(trace_id))
    assert end["trace_id"] == str(UUID(trace_id))
    assert end["status"] == 200
    missing_end = [
        row for row in events if row["event"] == "request_end" and row["status"] == 404
    ]
    assert len(missing_end) == 1
    raw = "\n".join(path.read_text(encoding="utf-8") for path in log_dir.glob("*"))
    assert marker not in raw


def test_diagnostic_rotation_and_disabled_logging(
    tmp_path: Path, monkeypatch: Any
) -> None:
    handler = SafeRotatingHandler(
        tmp_path / "rotate.jsonl", maxBytes=100, backupCount=1, encoding="utf-8"
    )
    try:
        for _ in range(5):
            handler.emit(logging.makeLogRecord({"msg": "x" * 80}))
    finally:
        handler.close()
    assert (tmp_path / "rotate.jsonl.1").exists()

    log_dir = tmp_path / "disabled"
    monkeypatch.setenv("NOVEL_LOG_DIR", str(log_dir))
    monkeypatch.setenv("NOVEL_LOG_ENABLED", "false")
    app = create_app(ApiSettings(data_root=tmp_path / "disabled-data"))
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200
    assert not list(log_dir.glob("*.jsonl"))


def test_api_retention_groups_age_limit_and_live_processes(tmp_path: Path) -> None:
    now = 2_000_000_000.0
    old = now - 15 * 24 * 60 * 60

    def add(pid: int, instance: str, suffix: str = "", mtime: float = old) -> Path:
        path = tmp_path / f"api-{pid}-{instance}.jsonl{suffix}"
        path.write_text("{}\n", encoding="utf-8")
        import os

        os.utime(path, (mtime, mtime))
        return path

    add(71001, "a" * 32)
    add(71001, "a" * 32, ".1")
    partial_base = add(71002, "b" * 32)
    add(71002, "b" * 32, ".5", now)
    current = add(71003, "c" * 32)
    alive = add(71004, "d" * 32)
    inaccessible = add(71005, "e" * 32)
    other = tmp_path / f"mcp-71005-{'e' * 32}.jsonl"
    other.write_text("{}\n", encoding="utf-8")
    unrelated = tmp_path / "api-not-a-log.jsonl"
    unrelated.write_text("keep", encoding="utf-8")

    _prune_logs(
        tmp_path,
        current_pid=71003,
        now=now,
        pid_alive=lambda pid: (
            (_ for _ in ()).throw(PermissionError()) if pid == 71005 else pid == 71004
        ),
    )

    assert not (tmp_path / f"api-71001-{'a' * 32}.jsonl").exists()
    assert not (tmp_path / f"api-71001-{'a' * 32}.jsonl.1").exists()
    assert partial_base.exists()
    assert (tmp_path / f"api-71002-{'b' * 32}.jsonl.5").exists()
    assert current.exists() and alive.exists() and inaccessible.exists()
    assert other.exists() and unrelated.exists()
    assert _pid_alive(__import__("os").getpid())
    assert not _pid_alive(2**30)


def test_api_retention_caps_finished_groups_and_continues_delete_errors(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import os

    now = 2_000_000_000.0
    for index in range(22):
        path = tmp_path / f"api-{72000 + index}-{index:032x}.jsonl"
        path.write_text("{}\n", encoding="utf-8")
        os.utime(path, (now - index, now - index))
    failed = tmp_path / f"api-73000-{'f' * 32}.jsonl"
    failed.write_text("{}\n", encoding="utf-8")
    os.utime(failed, (now - 100, now - 100))
    original_unlink = Path.unlink

    def unlink(path: Path, *args: Any, **kwargs: Any) -> None:
        if path == failed:
            raise PermissionError("denied")
        original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    warnings: list[bool] = []
    _prune_logs(
        tmp_path,
        current_pid=79999,
        now=now,
        pid_alive=lambda _pid: False,
        warn=lambda: warnings.append(True),
    )
    remaining = list(tmp_path.glob("api-*.jsonl"))
    assert len(remaining) == 21
    assert failed.exists()
    assert warnings


def test_api_runtime_monitor_heartbeat_inflight_prune_and_stop(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("NOVEL_LOG_ENABLED", "true")
    from novel_api.diagnostics import close_logging, get_logger, start_logging

    instance = start_logging()
    logger = get_logger("api", instance)
    prune_calls: list[Path] = []

    def prune(folder: Path, **_: Any) -> None:
        prune_calls.append(folder)
        raise OSError("private prune failure")

    monitor = RuntimeMonitor(
        logger,
        component="api",
        log_dir=tmp_path,
        interval=0.02,
        progress_interval=0.01,
        stall_threshold=0.01,
        prune_interval=0.03,
        prune=prune,
        process_metrics=lambda: {
            "rss_bytes": 1234,
            "handle_count": 12,
            "thread_count": 7,
        },
    )

    async def run() -> None:
        assert await monitor.start()
        thread = monitor._thread
        request_id = monitor.begin()
        time.sleep(0.07)
        await asyncio.sleep(0.025)
        monitor.finish(request_id)
        await monitor.stop()
        await monitor.stop()
        assert thread is not None and not thread.is_alive()

    try:
        asyncio.run(run())
    finally:
        close_logging(instance)
    rows = [
        json.loads(line)
        for path in tmp_path.glob("api-*.jsonl")
        for line in path.read_text(encoding="utf-8").splitlines()
    ]
    heartbeats = [row for row in rows if row["event"] == "heartbeat"]
    assert len(heartbeats) >= 2
    assert any(row["inflight_count"] == 1 for row in heartbeats)
    assert any(row["request_inflight_count"] == 1 for row in heartbeats)
    assert any(row["oldest_inflight_age_seconds"] is not None for row in heartbeats)
    assert any(row["loop_stalled"] is True for row in heartbeats)
    assert all(
        row["rss_bytes"] == 1234 and row["handle_count"] == 12 for row in heartbeats
    )
    assert prune_calls
    assert not any(
        t.name == "novel-api-diagnostic-monitor"
        for t in __import__("threading").enumerate()
    )


def test_api_runtime_monitor_disabled_and_windows_process_metrics(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("NOVEL_LOG_ENABLED", "false")
    from novel_api.diagnostics import close_logging, get_logger, start_logging

    instance = start_logging()
    monitor = RuntimeMonitor(
        get_logger("api", instance), component="api", log_dir=tmp_path, interval=0.01
    )
    try:
        assert not asyncio.run(monitor.start())
    finally:
        close_logging(instance)
    assert monitor._thread is None
    failed_metrics = RuntimeMonitor(
        get_logger("api", instance),
        component="api",
        log_dir=tmp_path,
        process_metrics=lambda: (_ for _ in ()).throw(OSError()),
    )
    snapshot = failed_metrics._snapshot()
    assert snapshot["rss_bytes"] is None
    assert snapshot["handle_count"] is None
    assert snapshot["thread_count"] is None
    if os.name == "nt":
        metrics = _process_metrics()
        assert metrics["rss_bytes"] is not None and metrics["rss_bytes"] > 0
        assert metrics["handle_count"] is not None and metrics["handle_count"] > 0
        assert metrics["thread_count"] is not None and metrics["thread_count"] > 0


def test_api_lifespan_starts_and_stops_runtime_monitor(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import novel_api.app as app_module

    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))

    class FastMonitor(RuntimeMonitor):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs.update(interval=0.01, progress_interval=0.005)
            kwargs["process_metrics"] = lambda: {
                "rss_bytes": 123,
                "handle_count": 4,
                "thread_count": 2,
            }
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(app_module, "RuntimeMonitor", FastMonitor)
    app = create_app(ApiSettings(data_root=tmp_path / "data"))
    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200
        time.sleep(0.035)
    rows = _read_events(tmp_path)
    assert any(row["event"] == "heartbeat" for row in rows)
    assert rows[-1]["event"] == "api_stop"


def test_api_startup_prune_failure_keeps_file_logging(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import novel_api.diagnostics as diagnostics

    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    monkeypatch.setattr(
        diagnostics,
        "_prune_logs",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError()),
    )
    instance = diagnostics.start_logging()
    logger = diagnostics.get_logger("api", instance)
    diagnostics.event(logger, "test")
    diagnostics.close_logging(instance)
    assert list(tmp_path.glob("api-*.jsonl"))
