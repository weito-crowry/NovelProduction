from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from novel_mcp.diagnostics import _prune_logs, close_logging, start_logging
from novel_mcp.tunnel_diagnostics import TunnelDiagnosticsRunner


def test_tunnel_wrapper_drains_both_streams_and_discards_raw_output(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("NOVEL_LOG_ENABLED", "true")
    profile_marker = "private-profile-marker"
    output_marker = "private-child-output-marker"
    fixture = tmp_path / "mock_tunnel.py"
    argv_file = tmp_path / "child-argv.json"
    client_log_file = tmp_path / "native-client.jsonl"
    monkeypatch.setenv("TUNNEL_TEST_ARGV_FILE", str(argv_file))
    fixture.write_text(
        "import json, os, sys, time\n"
        "from pathlib import Path\n"
        "Path(os.environ['TUNNEL_TEST_ARGV_FILE']).write_text(json.dumps(sys.argv[1:]))\n"
        f"marker = {output_marker!r}\n"
        "sys.stdout.write('UNKNOWN CONNECTED ' + marker + 'x' * 500000)\n"
        "sys.stdout.flush()\n"
        "sys.stderr.write('UNKNOWN RECONNECTED ' + marker + 'y' * 500000)\n"
        "sys.stderr.flush()\n"
        "time.sleep(0.15)\n"
        "raise SystemExit(7)\n",
        encoding="utf-8",
    )
    runner = TunnelDiagnosticsRunner(
        sys.executable,
        profile_marker,
        client_log_file=client_log_file,
        executable_prefix=(str(fixture),),
        heartbeat_interval=0.02,
        process_metrics=lambda _pid: {
            "rss_bytes": None,
            "handle_count": None,
            "thread_count": None,
        },
    )

    assert runner.run() == 7
    log_files = list(tmp_path.glob("tunnel-*.jsonl"))
    assert len(log_files) == 1
    raw = log_files[0].read_text(encoding="utf-8")
    rows = [json.loads(line) for line in raw.splitlines()]
    assert rows[0]["event"] == "tunnel_start"
    assert any(row["event"] == "tunnel_child_start" for row in rows)
    assert any(
        row["event"] == "heartbeat"
        and row["child_alive"] is True
        and row["stdout_bytes_discarded"] > 0
        and row["stderr_bytes_discarded"] > 0
        for row in rows
    )
    assert rows[-1]["event"] == "tunnel_exit" and rows[-1]["exit_code"] == 7
    assert output_marker not in raw and profile_marker not in raw
    assert "CONNECTED" not in raw and "RECONNECTED" not in raw
    assert json.loads(argv_file.read_text(encoding="utf-8")) == [
        "run",
        "--profile",
        profile_marker,
        "--log.file",
        str(client_log_file),
        "--log.format",
        "json",
    ]


def test_tunnel_wrapper_disabled_logging_still_propagates_exit_code(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("NOVEL_LOG_ENABLED", "false")
    fixture = tmp_path / "mock_tunnel.py"
    fixture.write_text("raise SystemExit(19)\n", encoding="utf-8")
    runner = TunnelDiagnosticsRunner(
        sys.executable, "existing-profile", executable_prefix=(str(fixture),)
    )
    assert runner.run() == 19
    assert not list(tmp_path.glob("tunnel-*.jsonl"))


def test_tunnel_wrapper_interrupt_terminates_only_owned_child(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("NOVEL_LOG_ENABLED", "true")

    class FakeChild:
        pid = 45678
        stdout = io.BytesIO(b"out")
        stderr = io.BytesIO(b"err")

        def __init__(self) -> None:
            self.terminated = False
            self.killed = False

        def wait(self, timeout: float | None = None) -> int:
            if timeout is None:
                raise KeyboardInterrupt
            if self.terminated:
                return -15
            raise subprocess.TimeoutExpired("owned-child", timeout)

        def poll(self) -> int | None:
            return -15 if self.terminated else None

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self.killed = True

    child = FakeChild()
    calls: list[list[str]] = []

    def popen(argv: list[str], **kwargs: Any) -> FakeChild:
        calls.append(argv)
        assert kwargs["shell"] is False
        return child

    runner = TunnelDiagnosticsRunner(
        "mock-tunnel.exe", "unchanged-profile", popen_factory=popen
    )
    assert runner.run() == 130
    assert child.terminated and not child.killed
    assert calls[0][-3:] == ["run", "--profile", "unchanged-profile"]


def test_tunnel_component_prunes_only_its_completed_groups(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("NOVEL_LOG_ENABLED", "true")
    instance, logger = start_logging("tunnel")
    log_path = Path(logger.handlers[0].baseFilename)
    handler = logger.handlers[0]
    assert handler.maxBytes == 10 * 1024 * 1024
    assert handler.backupCount == 5
    logger.info("test")
    close_logging(instance)

    expired = tmp_path / f"tunnel-99999999-{'a' * 32}.jsonl.3"
    expired.write_text("old", encoding="utf-8")
    old = 1.0
    os.utime(expired, (old, old))
    other = tmp_path / f"mcp-99999999-{'b' * 32}.jsonl"
    other.write_text("keep", encoding="utf-8")

    _prune_logs(
        tmp_path,
        component="tunnel",
        current_pid=os.getpid(),
        now=2_000_000_000.0,
        pid_alive=lambda _pid: False,
    )
    assert log_path.exists()
    assert not expired.exists()
    assert other.exists()


def test_tunnel_logging_component_is_allowlisted(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("NOVEL_LOG_ENABLED", "true")
    with pytest.raises(ValueError):
        start_logging("private-path")
