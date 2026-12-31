"""Heartbeat and progress logging for the legacy history operator runner."""

from __future__ import annotations

import json
import os
import stat
import sys
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

ProgressCallback = Callable[[str, int, int], None]


class LegacyHistoryReporter:
    def __init__(
        self,
        log_path: Path,
        *,
        started: float,
        heartbeat_seconds: int,
        total_files: int,
        total_bytes: int,
        total_archives: int,
        progress_callback: ProgressCallback | None,
    ) -> None:
        self.log_path = log_path
        self.started = started
        self.heartbeat_seconds = heartbeat_seconds
        self.total_files = total_files
        self.total_bytes = total_bytes
        self.total_archives = total_archives
        self.progress_callback = progress_callback
        self.run_id = uuid.uuid4().hex
        self.phase = "preflight"
        self.files = 0
        self.bytes = 0
        self.archives = 0
        self.stream: TextIO | None = None
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._heartbeat, daemon=True)

    def start(self) -> None:
        self.stream = _open_jsonl_append(self.log_path)
        self._write("run_started")
        self.thread.start()

    def set_phase(self, phase: str) -> None:
        self.phase = phase
        self._write("phase_changed")

    def copy_progress(self, files: int, byte_count: int) -> None:
        self.files = files
        self.bytes = byte_count
        self._write("copy_progress")
        if self.progress_callback is not None:
            self.progress_callback("copy", files, self.total_files)

    def archive_progress(self, completed: int, _total: int) -> None:
        self.archives = completed
        self._write("import_progress")
        if self.progress_callback is not None:
            self.progress_callback("import", completed, self.total_archives)

    def finish(self, event: str, **details: Any) -> None:
        self._write(event, **details)

    def close(self) -> None:
        self.stop.set()
        if self.thread.is_alive():
            self.thread.join(timeout=self.heartbeat_seconds + 1)
        if self.stream is not None:
            self.stream.close()

    def _heartbeat(self) -> None:
        while not self.stop.wait(self.heartbeat_seconds):
            self._write("heartbeat")
            print(
                f"Phase6 legacy history heartbeat phase={self.phase} "
                f"elapsed_seconds={int(time.monotonic() - self.started)} "
                f"files={self.files}/{self.total_files} "
                f"bytes={self.bytes}/{self.total_bytes} "
                f"archives={self.archives}/{self.total_archives}",
                file=sys.stderr,
                flush=True,
            )

    def _write(self, event: str, **details: Any) -> None:
        record = {
            "event": event,
            "run_id": self.run_id,
            "phase": self.phase,
            "elapsed_seconds": round(time.monotonic() - self.started, 3),
            "files_completed": self.files,
            "files_total": self.total_files,
            "bytes_completed": self.bytes,
            "bytes_total": self.total_bytes,
            "archives_completed": self.archives,
            "archives_total": self.total_archives,
            **{key: value for key, value in details.items() if value is not None},
        }
        with self.lock:
            if self.stream is None:
                raise RuntimeError("log stream is not open")
            self.stream.write(
                json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
            )
            self.stream.flush()


def _open_jsonl_append(path: Path) -> TextIO:
    try:
        before = path.lstat()
    except FileNotFoundError:
        before = None

    if before is None:
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_EXCL
    else:
        if not stat.S_ISREG(before.st_mode):
            raise OSError("log path must be a regular file")
        flags = os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)

    descriptor = os.open(path, flags, 0o666)
    try:
        opened = os.fstat(descriptor)
        current = path.lstat()
        if (
            not stat.S_ISREG(opened.st_mode)
            or not stat.S_ISREG(current.st_mode)
            or not os.path.samestat(opened, current)
            or (before is not None and not os.path.samestat(before, opened))
        ):
            raise OSError("log path changed or is not a regular file")
        return os.fdopen(descriptor, "a", encoding="utf-8", newline="\n")
    except BaseException:
        try:
            os.close(descriptor)
        except OSError:
            pass
        raise
