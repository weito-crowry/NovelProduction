from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from logging import Logger, NullHandler
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any

from novel_mcp.diagnostics import _prune_logs, close_logging, event, start_logging


class TunnelDiagnosticsRunner:
    """Run an existing tunnel-client profile without persisting child output."""

    def __init__(
        self,
        executable: str,
        profile: str,
        *,
        client_log_file: Path | None = None,
        executable_prefix: Sequence[str] = (),
        heartbeat_interval: float = 60.0,
        prune_interval: float = 3600.0,
        popen_factory: Callable[..., Any] = subprocess.Popen,
        process_metrics: Callable[[int], dict[str, int | None]] | None = None,
        prune: Callable[..., None] = _prune_logs,
    ) -> None:
        self.executable = executable
        self.profile = profile
        self.client_log_file = client_log_file
        self.executable_prefix = tuple(executable_prefix)
        self.heartbeat_interval = heartbeat_interval
        self.prune_interval = prune_interval
        self._popen = popen_factory
        self._process_metrics = process_metrics or _unavailable_child_metrics
        self._prune = prune
        self._byte_lock = Lock()
        self._discarded = {"stdout": 0, "stderr": 0}
        self._stop_event = Event()
        self._drainers: list[Thread] = []
        self._heartbeat_thread: Thread | None = None
        self._logger: Logger | None = None
        self._log_dir: Path | None = None
        self._process: Any = None
        self._started_at = 0.0

    def run(self) -> int:
        instance, logger = start_logging("tunnel")
        self._logger = logger
        for handler in logger.handlers:
            filename = getattr(handler, "baseFilename", None)
            if isinstance(filename, str):
                self._log_dir = Path(filename).parent
                break
        self._started_at = time.monotonic()
        argv = [
            self.executable,
            *self.executable_prefix,
            "run",
            "--profile",
            self.profile,
        ]
        if self.client_log_file is not None:
            argv.extend(
                ["--log.file", str(self.client_log_file), "--log.format", "json"]
            )
        child_code: int | None = None
        interrupted = False
        try:
            event(logger, "tunnel_start", wrapper_pid=os.getpid(), child_pid=None)
            try:
                self._process = self._popen(
                    argv,
                    shell=False,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                )
            except Exception:
                child_code = 127
                return 127

            child_pid = _safe_pid(self._process)
            event(
                logger,
                "tunnel_child_start",
                wrapper_pid=os.getpid(),
                child_pid=child_pid,
            )
            self._start_drainers()
            if any(not isinstance(handler, NullHandler) for handler in logger.handlers):
                self._heartbeat_thread = Thread(
                    target=self._heartbeat_loop,
                    name="novel-tunnel-diagnostic-heartbeat",
                    daemon=True,
                )
                self._heartbeat_thread.start()

            try:
                child_code = int(self._process.wait())
            except KeyboardInterrupt:
                interrupted = True
                child_code = self._finish_interrupted_child()
        finally:
            self._stop_child_if_running()
            self._stop_event.set()
            heartbeat = self._heartbeat_thread
            if heartbeat is not None and heartbeat.is_alive():
                heartbeat.join(timeout=1.0)
            self._join_drainers()
            self._close_child_pipes()
            event(
                logger,
                "tunnel_exit",
                wrapper_pid=os.getpid(),
                child_pid=_safe_pid(self._process),
                exit_code=child_code,
            )
            close_logging(instance)
        if interrupted:
            return 130
        return child_code if child_code is not None else 1

    def _start_drainers(self) -> None:
        for name in ("stdout", "stderr"):
            stream = getattr(self._process, name, None)
            if stream is None:
                continue
            thread = Thread(
                target=self._drain,
                args=(name, stream),
                name=f"novel-tunnel-{name}-drain",
                daemon=True,
            )
            thread.start()
            self._drainers.append(thread)

    def _drain(self, name: str, stream: Any) -> None:
        while True:
            try:
                chunk = stream.read(4096)
            except Exception:
                return
            if not chunk:
                return
            with self._byte_lock:
                self._discarded[name] += len(chunk)

    def _heartbeat_loop(self) -> None:
        prune_at = time.monotonic() + self.prune_interval
        while not self._stop_event.wait(self.heartbeat_interval):
            process = self._process
            if process is None or self._stop_event.is_set():
                return
            try:
                alive = process.poll() is None
            except Exception:
                alive = None
            pid = _safe_pid(process)
            try:
                metrics = self._process_metrics(pid) if pid is not None else {}
            except Exception:
                metrics = {}
            with self._byte_lock:
                stdout_bytes = self._discarded["stdout"]
                stderr_bytes = self._discarded["stderr"]
            logger = self._logger
            if logger is None or self._stop_event.is_set():
                return
            event(
                logger,
                "heartbeat",
                wrapper_pid=os.getpid(),
                child_pid=pid,
                child_alive=alive,
                uptime_seconds=round(max(0.0, time.monotonic() - self._started_at), 3),
                child_rss_bytes=metrics.get("rss_bytes"),
                child_handle_count=metrics.get("handle_count"),
                child_thread_count=metrics.get("thread_count"),
                stdout_bytes_discarded=stdout_bytes,
                stderr_bytes_discarded=stderr_bytes,
            )
            if time.monotonic() >= prune_at:
                if self._log_dir is not None:
                    try:
                        self._prune(self._log_dir, component="tunnel")
                    except Exception:
                        _safe_warning()
                prune_at = time.monotonic() + self.prune_interval

    def _finish_interrupted_child(self) -> int | None:
        process = self._process
        if process is None:
            return None
        try:
            return int(process.wait(timeout=5.0))
        except subprocess.TimeoutExpired:
            try:
                process.terminate()
                return int(process.wait(timeout=5.0))
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                    return int(process.wait(timeout=5.0))
                except Exception:
                    return _safe_poll(process)
            except Exception:
                return _safe_poll(process)
        except Exception:
            return _safe_poll(process)

    def _stop_child_if_running(self) -> None:
        process = self._process
        if process is None or _safe_poll(process) is not None:
            return
        try:
            process.terminate()
            process.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                process.wait(timeout=5.0)
            except Exception:
                pass
        except Exception:
            pass

    def _join_drainers(self) -> None:
        for thread in self._drainers:
            if thread.is_alive():
                thread.join(timeout=1.0)
        self._drainers.clear()

    def _close_child_pipes(self) -> None:
        process = self._process
        if process is None:
            return
        for name in ("stdout", "stderr"):
            stream = getattr(process, name, None)
            if stream is None:
                continue
            try:
                stream.close()
            except Exception:
                pass


def _safe_pid(process: Any) -> int | None:
    try:
        value = process.pid
    except Exception:
        return None
    return value if isinstance(value, int) and value > 0 else None


def _safe_poll(process: Any) -> int | None:
    try:
        value = process.poll()
    except Exception:
        return None
    return value if isinstance(value, int) else None


def _unavailable_child_metrics(_pid: int) -> dict[str, int | None]:
    return {"rss_bytes": None, "handle_count": None, "thread_count": None}


def _safe_warning() -> None:
    try:
        sys.stderr.write("NovelProduction tunnel diagnostics unavailable\n")
    except Exception:
        pass


def parser() -> argparse.ArgumentParser:
    value = argparse.ArgumentParser(
        description="Run tunnel-client with safe diagnostics"
    )
    value.add_argument("--profile", required=True)
    value.add_argument(
        "--client-log-file",
        type=Path,
        help="optional tunnel-client JSON log path; omit unsafe raw HTTP logging",
    )
    value.add_argument(
        "--executable",
        default=os.getenv("TUNNEL_CLIENT_EXE")
        or shutil.which("tunnel-client")
        or "tunnel-client",
    )
    return value


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    return TunnelDiagnosticsRunner(
        args.executable,
        args.profile,
        client_log_file=args.client_log_file,
    ).run()


if __name__ == "__main__":
    raise SystemExit(main())
