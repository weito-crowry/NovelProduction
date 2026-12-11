from __future__ import annotations

import asyncio
import ctypes
import json
import os
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

from novel_mcp.ops_probe import probe_stdio

_FAKE_SERVER = textwrap.dedent(
    r"""
    import json
    import os
    import sys
    import time

    mode = sys.argv[1]
    pid_file = sys.argv[2]
    event_file = sys.argv[3]
    sys.stderr.write("SECRET_STDERR_DIAGNOSTIC\n")
    sys.stderr.flush()
    tools = [] if mode == "missing-tool" else [{
        "name": "project_list",
        "description": "Read-only project listing",
        "inputSchema": {"type": "object", "properties": {}},
    }]

    def send(value):
        sys.stdout.write(json.dumps(value, separators=(",", ":")) + "\n")
        sys.stdout.flush()

    for line in sys.stdin:
        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            continue
        method = request.get("method")
        request_id = request.get("id")
        with open(event_file, "a", encoding="utf-8") as stream:
            stream.write(json.dumps({"method": method}) + "\n")
        if method == "initialize":
            send({
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "protocolVersion": request["params"]["protocolVersion"],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "fixture", "version": "1"},
                },
            })
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": request_id, "result": {"tools": tools}})
        elif method == "tools/call":
            with open(pid_file, "w", encoding="utf-8") as stream:
                stream.write(str(os.getpid()))
            if mode == "timeout":
                time.sleep(20)
                continue
            if mode == "jsonrpc-error":
                send({
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32603, "message": "SECRET_RAW_ERROR_BODY"},
                })
                continue
            payload = (
                {
                    "ok": False,
                    "error": {
                        "code": "BACKEND_UNAVAILABLE",
                        "message": "SECRET_DOMAIN_BODY",
                    },
                }
                if mode == "domain-error"
                else {
                    "ok": True,
                    "data": {"projects": [{"project_id": "SECRET_PROJECT_ID"}]},
                }
            )
            send({
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload)}],
                    "structuredContent": payload,
                    "isError": False,
                },
            })
        elif method == "ping" and request_id is not None:
            send({"jsonrpc": "2.0", "id": request_id, "result": {}})
    """
)


def _run_fixture(
    tmp_path: Path, mode: str, timeout_seconds: float = 1.0
) -> dict[str, Any]:
    return asyncio.run(
        probe_stdio(
            api_url="http://127.0.0.1:1",
            timeout_seconds=timeout_seconds,
            command=sys.executable,
            args=[
                "-c",
                _FAKE_SERVER,
                mode,
                str(tmp_path / "child.pid"),
                str(tmp_path / "methods.jsonl"),
            ],
            cwd=tmp_path,
        )
    )


def test_probe_returns_ok_after_initialize_list_and_read_only_project_list(
    tmp_path: Path,
) -> None:
    result = _run_fixture(tmp_path, "success")

    assert result["outcome"] == "ok"
    assert result["phase"] == "complete"
    assert result["tool_count"] == 1
    assert "SECRET_PROJECT_ID" not in json.dumps(result)
    methods = [
        json.loads(line)["method"]
        for line in (tmp_path / "methods.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert methods.index("initialize") < methods.index("notifications/initialized")
    assert methods.index("notifications/initialized") < methods.index("tools/list")
    assert methods.index("tools/list") < methods.index("tools/call")


def test_probe_returns_jsonrpc_error_without_raw_body(tmp_path: Path) -> None:
    result = _run_fixture(tmp_path, "jsonrpc-error")
    rendered = json.dumps(result)

    assert result["outcome"] == "jsonrpc_error"
    assert result["phase"] == "project_list"
    assert result["error_code"] == -32603
    assert "SECRET_RAW_ERROR_BODY" not in rendered


def test_probe_returns_domain_error_code_without_raw_body(tmp_path: Path) -> None:
    result = _run_fixture(tmp_path, "domain-error")
    rendered = json.dumps(result)

    assert result["outcome"] == "tool_error"
    assert result["error_code"] == "BACKEND_UNAVAILABLE"
    assert "SECRET_DOMAIN_BODY" not in rendered


def test_probe_times_out_and_cleans_up_stdio_child(tmp_path: Path) -> None:
    result = _run_fixture(tmp_path, "timeout", timeout_seconds=2.0)
    pid_file = tmp_path / "child.pid"

    assert result["outcome"] == "timeout"
    assert result["phase"] == "project_list"
    assert pid_file.is_file()
    child_pid = int(pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and _process_is_alive(child_pid):
        time.sleep(0.05)
    assert not _process_is_alive(child_pid)


def test_probe_reports_missing_project_list_tool(tmp_path: Path) -> None:
    result = _run_fixture(tmp_path, "missing-tool")

    assert result["outcome"] == "tool_missing"
    assert result["phase"] == "tools/list"
    assert result["tool_count"] == 0


def test_probe_suppresses_secret_payload_and_stderr(tmp_path: Path) -> None:
    result = _run_fixture(tmp_path, "success")

    rendered = json.dumps(result)
    assert "SECRET_PROJECT_ID" not in rendered
    assert "SECRET_RAW_ERROR_BODY" not in rendered
    assert "SECRET_DOMAIN_BODY" not in rendered


def _process_is_alive(pid: int) -> bool:
    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetExitCodeProcess.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        kernel32.GetExitCodeProcess.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        exit_code = ctypes.c_uint32()
        try:
            return bool(
                kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                and exit_code.value == 259
            )
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True
