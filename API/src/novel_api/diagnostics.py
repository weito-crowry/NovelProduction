from __future__ import annotations

import json
import logging
import os
import sys
import uuid
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any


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
