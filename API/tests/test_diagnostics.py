from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi.testclient import TestClient

from novel_api.app import create_app
from novel_api.config import ApiSettings
from novel_api.diagnostics import SafeRotatingHandler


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
