from __future__ import annotations

import json
import logging
import os
import sys
import uuid
from contextvars import ContextVar
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

TRACE_ID: ContextVar[str | None] = ContextVar("novel_trace_id", default=None)
_WARNED = False
_LOGGERS: list[logging.Logger] = []


class SafeRotatingHandler(RotatingFileHandler):
    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802
        _warn_once()


class JsonFormatter(logging.Formatter):
    def __init__(self, instance: str) -> None:
        super().__init__()
        self.instance = instance

    def format(self, record: logging.LogRecord) -> str:
        row: dict[str, Any] = {
            "timestamp": datetime.now(UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "component": "mcp",
            "event": str(record.msg),
            "level": record.levelname.lower(),
            "pid": os.getpid(),
            "process_instance_id": self.instance,
        }
        if isinstance(record.args, dict):
            row.update(record.args)
        return json.dumps(row, ensure_ascii=True, separators=(",", ":"))


def _warn_once() -> None:
    global _WARNED
    if not _WARNED:
        _WARNED = True
        try:
            sys.stderr.write("NovelProduction diagnostics unavailable\n")
        except Exception:
            pass


def start_logging() -> tuple[str, logging.Logger]:
    instance = uuid.uuid4().hex
    logger = logging.getLogger(f"novelproduction.{instance}.mcp")
    try:
        level = getattr(logging, os.getenv("NOVEL_LOG_LEVEL", "INFO").upper())
        if not isinstance(level, int):
            raise ValueError
    except Exception:
        _warn_once()
        level = logging.INFO
    logger.setLevel(level)
    logger.propagate = False
    try:
        enabled = os.getenv("NOVEL_LOG_ENABLED", "true").lower() not in {
            "0",
            "false",
            "no",
            "off",
        }
    except Exception:
        _warn_once()
        enabled = False
    if enabled:
        try:
            folder = Path(
                os.getenv("NOVEL_LOG_DIR")
                or Path(os.getenv("LOCALAPPDATA") or Path.home())
                / "NovelProduction"
                / "logs"
            ).expanduser()
            folder.mkdir(parents=True, exist_ok=True)
            handler = SafeRotatingHandler(
                folder / f"mcp-{os.getpid()}-{instance}.jsonl",
                maxBytes=10 * 1024 * 1024,
                backupCount=5,
                encoding="utf-8",
            )
            handler.setFormatter(JsonFormatter(instance))
            logger.addHandler(handler)
        except Exception:
            _warn_once()
            logger.addHandler(logging.NullHandler())
    else:
        logger.addHandler(logging.NullHandler())
    _LOGGERS.append(logger)
    return instance, logger


def event(logger: logging.Logger, name: str, **fields: Any) -> None:
    try:
        logger.info(name, fields)
    except Exception:
        _warn_once()


def close_logging(instance: str) -> None:
    for logger in _LOGGERS[:]:
        if not logger.name.startswith(f"novelproduction.{instance}."):
            continue
        _LOGGERS.remove(logger)
        for handler in logger.handlers[:]:
            logger.removeHandler(handler)
            try:
                handler.flush()
                handler.close()
            except Exception:
                _warn_once()
