from __future__ import annotations

import asyncio
import os
import sys
import time
from logging import Logger, NullHandler
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any
from uuid import uuid4

from novel_mcp.diagnostics import _prune_logs, _warn_once, event


def _process_metrics() -> dict[str, int | None]:
    values: dict[str, int | None] = {
        "rss_bytes": None,
        "handle_count": None,
        "thread_count": None,
    }
    if sys.platform == "win32":
        import ctypes

        try:
            from ctypes import wintypes

            class MemoryCounters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            process = kernel32.GetCurrentProcess()
            counters = MemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            psapi.GetProcessMemoryInfo.argtypes = (
                wintypes.HANDLE,
                ctypes.POINTER(MemoryCounters),
                wintypes.DWORD,
            )
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            if psapi.GetProcessMemoryInfo(process, ctypes.byref(counters), counters.cb):
                values["rss_bytes"] = int(counters.WorkingSetSize)
        except Exception:
            pass
        try:
            from ctypes import wintypes

            handle_count = wintypes.DWORD()
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            kernel32.GetProcessHandleCount.argtypes = (
                wintypes.HANDLE,
                ctypes.POINTER(wintypes.DWORD),
            )
            kernel32.GetProcessHandleCount.restype = wintypes.BOOL
            if kernel32.GetProcessHandleCount(
                kernel32.GetCurrentProcess(), ctypes.byref(handle_count)
            ):
                values["handle_count"] = int(handle_count.value)
        except Exception:
            pass
        try:
            from ctypes import wintypes

            class ThreadEntry32(ctypes.Structure):
                _fields_ = [
                    ("dwSize", wintypes.DWORD),
                    ("cntUsage", wintypes.DWORD),
                    ("th32ThreadID", wintypes.DWORD),
                    ("th32OwnerProcessID", wintypes.DWORD),
                    ("tpBasePri", wintypes.LONG),
                    ("tpDeltaPri", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD),
                ]

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateToolhelp32Snapshot.argtypes = (
                wintypes.DWORD,
                wintypes.DWORD,
            )
            kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            kernel32.Thread32First.argtypes = (
                wintypes.HANDLE,
                ctypes.POINTER(ThreadEntry32),
            )
            kernel32.Thread32First.restype = wintypes.BOOL
            kernel32.Thread32Next.argtypes = (
                wintypes.HANDLE,
                ctypes.POINTER(ThreadEntry32),
            )
            kernel32.Thread32Next.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
            kernel32.CloseHandle.restype = wintypes.BOOL
            snapshot = kernel32.CreateToolhelp32Snapshot(0x00000004, 0)
            if snapshot != ctypes.c_void_p(-1).value:
                try:
                    entry = ThreadEntry32()
                    entry.dwSize = ctypes.sizeof(entry)
                    thread_total = 0
                    found = kernel32.Thread32First(snapshot, ctypes.byref(entry))
                    while found:
                        if entry.th32OwnerProcessID == os.getpid():
                            thread_total += 1
                        found = kernel32.Thread32Next(snapshot, ctypes.byref(entry))
                    values["thread_count"] = thread_total
                finally:
                    kernel32.CloseHandle(snapshot)
        except Exception:
            pass
    else:
        try:
            pages = int(Path("/proc/self/statm").read_text().split()[1])
            get_page_size = getattr(os, "sysconf", None)
            if callable(get_page_size):
                values["rss_bytes"] = pages * int(get_page_size("SC_PAGE_SIZE"))
        except Exception:
            pass
        try:
            for line in Path("/proc/self/status").read_text().splitlines():
                if line.startswith("Threads:"):
                    values["thread_count"] = int(line.split()[1])
                    break
        except Exception:
            pass
    return values


class RuntimeMonitor:
    def __init__(
        self,
        logger: Logger,
        *,
        component: str,
        log_dir: Path | None,
        interval: float = 60.0,
        progress_interval: float = 5.0,
        stall_threshold: float = 15.0,
        prune_interval: float = 3600.0,
        prune: Any = _prune_logs,
        process_metrics: Any = _process_metrics,
    ) -> None:
        self.logger = logger
        self.component = component
        self.log_dir = log_dir
        self.interval = interval
        self.progress_interval = progress_interval
        self.stall_threshold = stall_threshold
        self.prune_interval = prune_interval
        self._prune = prune
        self._process_metrics = process_metrics
        self._lock = Lock()
        self._inflight: dict[str, tuple[float, str]] = {}
        self._last_progress: float | None = None
        self._started_at = 0.0
        self._loop_task: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event = Event()
        self._thread: Thread | None = None
        self._started = False

    @property
    def enabled(self) -> bool:
        return any(
            not isinstance(handler, NullHandler) for handler in self.logger.handlers
        )

    async def start(self) -> bool:
        if not self.enabled:
            return False
        if self._started:
            return True
        if self._thread is not None and self._thread.is_alive():
            return False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        self._started = True
        self._loop = loop
        self._started_at = time.monotonic()
        with self._lock:
            self._last_progress = self._started_at
        self._stop_event.clear()
        self._loop_task = loop.create_task(self._progress_loop())
        self._thread = Thread(
            target=self._monitor_loop,
            name=f"novel-{self.component}-diagnostic-monitor",
            daemon=True,
        )
        try:
            self._thread.start()
        except Exception:
            self._stop_event.set()
            self._loop_task.cancel()
            await asyncio.gather(self._loop_task, return_exceptions=True)
            self._started = False
            self._thread = None
            self._loop_task = None
            return False
        return True

    async def _progress_loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                await asyncio.sleep(self.progress_interval)
                with self._lock:
                    self._last_progress = time.monotonic()
        except asyncio.CancelledError:
            raise

    async def stop(self) -> None:
        thread = self._thread
        if not self._started and (thread is None or not thread.is_alive()):
            return
        self._started = False
        task = self._loop_task
        self._loop_task = None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._stop_event.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)
        if thread is None or not thread.is_alive():
            self._thread = None

    def begin(self, request_id: str | None = None, *, kind: str = "request") -> str:
        if kind not in {"request", "tool", "http"}:
            raise ValueError("unsupported inflight kind")
        key = request_id or str(uuid4())
        with self._lock:
            self._inflight[key] = (time.monotonic(), kind)
        return key

    def finish(self, request_id: str) -> None:
        with self._lock:
            self._inflight.pop(request_id, None)

    def _snapshot(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            count = len(self._inflight)
            by_kind = {
                kind: [
                    started
                    for started, entry_kind in self._inflight.values()
                    if entry_kind == kind
                ]
                for kind in ("request", "tool", "http")
            }
            oldest = min(
                (started for started, _kind in self._inflight.values()), default=None
            )
            progress = self._last_progress
        age = None if progress is None else max(0.0, now - progress)
        try:
            process = self._process_metrics()
        except Exception:
            process = {}
        return {
            "uptime_seconds": round(max(0.0, now - self._started_at), 3),
            "rss_bytes": process.get("rss_bytes"),
            "handle_count": process.get("handle_count"),
            "thread_count": process.get("thread_count"),
            "inflight_count": count,
            "oldest_inflight_age_seconds": (
                None if oldest is None else round(max(0.0, now - oldest), 3)
            ),
            "request_inflight_count": len(by_kind["request"]),
            "oldest_request_age_seconds": self._oldest_age(by_kind["request"], now),
            "tool_inflight_count": len(by_kind["tool"]),
            "oldest_tool_age_seconds": self._oldest_age(by_kind["tool"], now),
            "http_inflight_count": len(by_kind["http"]),
            "oldest_http_age_seconds": self._oldest_age(by_kind["http"], now),
            "event_loop_progress_age_seconds": None if age is None else round(age, 3),
            "loop_stalled": None if age is None else age > self.stall_threshold,
        }

    @staticmethod
    def _oldest_age(started: list[float], now: float) -> float | None:
        return None if not started else round(max(0.0, now - min(started)), 3)

    def _monitor_loop(self) -> None:
        prune_at = time.monotonic() + self.prune_interval
        while not self._stop_event.wait(self.interval):
            if not self._started:
                return
            try:
                heartbeat = self._snapshot()
                if self._stop_event.is_set() or not self._started:
                    return
                event(
                    self.logger,
                    "heartbeat",
                    component=self.component,
                    **heartbeat,
                )
            except Exception:
                pass
            if self._stop_event.is_set() or not self._started:
                return
            if time.monotonic() >= prune_at:
                if self.log_dir is not None:
                    try:
                        self._prune(self.log_dir, component=self.component)
                    except Exception:
                        _warn_once()
                prune_at = time.monotonic() + self.prune_interval


def logger_log_dir(logger: Logger) -> Path | None:
    for handler in logger.handlers:
        filename = getattr(handler, "baseFilename", None)
        if isinstance(filename, str):
            return Path(filename).parent
    return None
