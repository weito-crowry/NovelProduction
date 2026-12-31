"""Operator CLI for the resumable legacy source-history stage runner."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from novel_core.phase6_backup.models import BackupError, load_json
from novel_core.phase6_conversion.legacy_source_history_runner import (
    LegacyHistoryRunError,
    _destination,
    _state,
    copy_state_path,
    run_legacy_source_history_stage,
    verify_legacy_source_history_copy,
)
from novel_core.phase6_conversion.models import ConversionError


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.verify_only:
            if args.copy_path is None:
                raise LegacyHistoryRunError("arguments_invalid", phase="preflight")
            result = verify_legacy_source_history_copy(args.copy_path)
            _emit({**result, "full_parity": False})
            return 0
        if (
            args.source_stage is None
            or args.conversion_stage is None
            or args.copy_path is None
        ):
            raise LegacyHistoryRunError("arguments_invalid", phase="preflight")
        bindings = load_json(args.bindings_json) if args.bindings_json else {}
        result = run_legacy_source_history_stage(
            source_stage=args.source_stage,
            conversion_stage=args.conversion_stage,
            copy_path=args.copy_path,
            fetch_source_bindings=bindings,
            log_path=args.log_path,
            heartbeat_seconds=args.heartbeat_seconds,
        )
    except LegacyHistoryRunError as error:
        copy_status = _copy_status(args.copy_path)
        code = error.exit_code
        _emit(
            {
                "status": (
                    "incomplete"
                    if error.phase == "copy"
                    and code == 3
                    and copy_status == "incomplete"
                    else "failed"
                ),
                "reason": error.code,
                "phase": error.phase,
                "copy_status": copy_status,
                "exit_code": code,
                "full_parity": False,
            }
        )
        return code
    except (OSError, BackupError, ConversionError, TypeError, ValueError) as error:
        _emit(
            {
                "status": "failed",
                "reason": _reason(error),
                "phase": "preflight",
                "copy_status": _copy_status(args.copy_path),
                "exit_code": 2,
                "full_parity": False,
            }
        )
        return 2
    except Exception as error:
        _emit(
            {
                "status": "failed",
                "reason": "unexpected_error",
                "phase": "unknown",
                "exception_type": type(error).__name__,
                "copy_status": _copy_status(args.copy_path),
                "exit_code": 5,
                "full_parity": False,
            }
        )
        return 5
    _emit({**result, "exit_code": 0, "full_parity": False})
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="novel-phase6-legacy-history")
    parser.add_argument("--source-stage", type=Path)
    parser.add_argument("--conversion-stage", type=Path)
    parser.add_argument("--copy-path", type=Path)
    parser.add_argument("--bindings-json", type=Path)
    parser.add_argument("--log-path", type=Path)
    parser.add_argument("--heartbeat-seconds", type=int, default=30)
    parser.add_argument("--verify-only", action="store_true")
    return parser


def _emit(value: object) -> None:
    sys.stdout.write(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    )


def _copy_status(copy_path: Path | None) -> str:
    if copy_path is None:
        return "not_started"
    try:
        state_path = copy_state_path(_destination(copy_path))
        if not state_path.is_file() or state_path.is_symlink():
            return "not_started"
        return str(_state(state_path).get("status", "unknown"))
    except LegacyHistoryRunError, OSError, ValueError:
        return "unknown"


def _reason(error: BaseException) -> str:
    if isinstance(error, (BackupError, ConversionError)):
        return error.code
    return "operation_failed"


if __name__ == "__main__":
    raise SystemExit(main())
