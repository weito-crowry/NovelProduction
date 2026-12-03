from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
import uuid
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, TypedDict

_LOG_PATTERN = re.compile(
    r"^(?P<component>api)-(?P<pid>[1-9][0-9]*)-"
    r"(?P<instance>[0-9a-f]{32})\.jsonl(?P<backup>\.[1-5])?$"
)
_RETENTION_SECONDS = 14 * 24 * 60 * 60
_MAX_FINISHED_GROUPS = 20


class DiagnosticHolder(TypedDict, total=False):
    api: logging.Logger
    monitor: Any


class SafeRotatingHandler(RotatingFileHandler):
    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802
        _warn_once()


class JsonFormatter(logging.Formatter):
    def __init__(self, component: str, instance: str) -> None:
        super().__init__()
        self.component = component
        self.instance = instance

    def format(self, record: logging.LogRecord) -> str:
        row: dict[str, Any] = {
            "timestamp": datetime.now(UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "component": self.component,
            "event": str(record.msg),
            "level": record.levelname.lower(),
            "pid": os.getpid(),
            "process_instance_id": self.instance,
        }
        if isinstance(record.args, dict):
            row.update(record.args)
        return json.dumps(row, ensure_ascii=True, separators=(",", ":"))


_warned = False
_loggers: list[logging.Logger] = []


def _warn_once() -> None:
    global _warned
    if not _warned:
        _warned = True
        try:
            sys.stderr.write("NovelProduction diagnostics unavailable\n")
        except Exception:
            pass


def _pid_alive(pid: int) -> bool:
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, wintypes.LPDWORD)
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() != 87
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def _prune_logs(
    folder: Path,
    *,
    component: str = "api",
    current_pid: int | None = None,
    now: float | None = None,
    pid_alive: Any = _pid_alive,
    warn: Any = _warn_once,
) -> None:
    current_pid = os.getpid() if current_pid is None else current_pid
    now = time.time() if now is None else now
    groups: dict[tuple[int, str], list[Path]] = {}
    for path in folder.iterdir():
        match = _LOG_PATTERN.fullmatch(path.name)
        if match is None or match.group("component") != component:
            continue
        groups.setdefault(
            (int(match.group("pid")), match.group("instance")), []
        ).append(path)

    finished: list[tuple[float, tuple[int, str], list[Path]]] = []
    for key, paths in groups.items():
        if key[0] == current_pid:
            continue
        try:
            if any(path.is_symlink() or not path.is_file() for path in paths):
                continue
            latest = max(path.stat().st_mtime for path in paths)
        except OSError:
            continue
        try:
            if pid_alive(key[0]):
                continue
        except Exception:
            continue
        finished.append((latest, key, paths))

    finished.sort(key=lambda item: item[0], reverse=True)
    for index, (latest, _key, paths) in enumerate(finished):
        if now - latest <= _RETENTION_SECONDS and index < _MAX_FINISHED_GROUPS:
            continue
        for path in paths:
            try:
                path.unlink()
            except OSError:
                warn()


def start_logging() -> str:
    instance = uuid.uuid4().hex
    enabled = os.getenv("NOVEL_LOG_ENABLED", "true").lower() not in {
        "0",
        "false",
        "no",
        "off",
    }
    try:
        level = getattr(logging, os.getenv("NOVEL_LOG_LEVEL", "INFO").upper())
        if not isinstance(level, int):
            raise ValueError
        folder = Path(
            os.getenv("NOVEL_LOG_DIR")
            or Path(os.getenv("LOCALAPPDATA") or Path.home())
            / "NovelProduction"
            / "logs"
        ).expanduser()
        if enabled:
            folder.mkdir(parents=True, exist_ok=True)
            try:
                _prune_logs(folder, component="api")
            except Exception:
                _warn_once()
    except Exception:
        _warn_once()
        enabled, level = False, logging.INFO
    for component in ("api",):
        logger = logging.getLogger(f"novelproduction.{instance}.{component}")
        logger.setLevel(level)
        logger.propagate = False
        if enabled:
            try:
                handler = SafeRotatingHandler(
                    folder / f"{component}-{os.getpid()}-{instance}.jsonl",
                    maxBytes=10 * 1024 * 1024,
                    backupCount=5,
                    encoding="utf-8",
                )
                handler.setFormatter(JsonFormatter(component, instance))
                logger.addHandler(handler)
            except Exception:
                _warn_once()
                logger.addHandler(logging.NullHandler())
        else:
            logger.addHandler(logging.NullHandler())
        _loggers.append(logger)
    return instance


def get_logger(component: str, instance: str) -> logging.Logger:
    return logging.getLogger(f"novelproduction.{instance}.{component}")


def event(logger: logging.Logger, name: str, **fields: Any) -> None:
    try:
        logger.info(name, fields)
    except Exception:
        _warn_once()


def close_logging(instance: str) -> None:
    for logger in _loggers[:]:
        if not logger.name.startswith(f"novelproduction.{instance}."):
            continue
        _loggers.remove(logger)
        for handler in logger.handlers[:]:
            logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                _warn_once()
