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
from novel_mcp.tunnel_diagnostics import (
    TunnelDiagnosticsRunner,
    main,
    parser,
)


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
        process_metrics=lambda _pid: (_ for _ in ()).throw(OSError()),
        prune=lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError()),
        prune_interval=0,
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
        and row["child_rss_bytes"] is None
        and row["child_handle_count"] is None
        and row["child_thread_count"] is None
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


def test_tunnel_launch_failure_records_safe_exit_127(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("NOVEL_LOG_ENABLED", "true")

    def fail_to_spawn(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("private executable path")

    runner = TunnelDiagnosticsRunner(
        "missing-client.exe", "private-profile", popen_factory=fail_to_spawn
    )

    assert runner.run() == 127
    rows = [
        json.loads(line)
        for path in tmp_path.glob("tunnel-*.jsonl")
        for line in path.read_text(encoding="utf-8").splitlines()
    ]
    assert [row["event"] for row in rows] == ["tunnel_start", "tunnel_exit"]
    assert rows[-1]["exit_code"] == 127
    assert "private" not in json.dumps(rows)


def test_tunnel_interrupt_kills_after_two_finite_timeouts(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("NOVEL_LOG_ENABLED", "false")

    class Child:
        pid = 99123
        stdout = io.BytesIO()
        stderr = io.BytesIO()

        def __init__(self) -> None:
            self.terminated = False
            self.killed = False

        def wait(self, timeout: float | None = None) -> int:
            if timeout is None:
                raise KeyboardInterrupt
            if self.killed:
                raise OSError("private wait failure")
            raise subprocess.TimeoutExpired("owned-child", timeout)

        def poll(self) -> int | None:
            return -9 if self.killed else None

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self.killed = True

    child = Child()
    runner = TunnelDiagnosticsRunner(
        "client.exe",
        "profile",
        popen_factory=lambda *_args, **_kwargs: child,
    )

    assert runner.run() == 130
    assert child.terminated and child.killed


def test_tunnel_cli_parser_and_main_forward_safe_options(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("TUNNEL_CLIENT_EXE", "configured-client.exe")
    parsed = parser().parse_args(["--profile", "novel-production"])
    assert parsed.executable == "configured-client.exe"
    assert parsed.client_log_file is None

    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    class FakeRunner:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            calls.append((args, kwargs))

        def run(self) -> int:
            return 23

    monkeypatch.setattr(
        "novel_mcp.tunnel_diagnostics.TunnelDiagnosticsRunner", FakeRunner
    )
    assert (
        main(
            [
                "--profile",
                "novel-production",
                "--executable",
                "explicit-client.exe",
                "--client-log-file",
                str(tmp_path / "native.jsonl"),
            ]
        )
        == 23
    )
    assert calls == [
        (
            ("explicit-client.exe", "novel-production"),
            {"client_log_file": tmp_path / "native.jsonl"},
        )
    ]
