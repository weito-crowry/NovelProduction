"""CLI for the user-run Phase7-B2 parse-history import."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from novel_core.phase6_conversion.legacy_parse_history_runner import (
    LegacyParseHistoryRunError,
    run_legacy_parse_history_import,
    verify_legacy_parse_history_completion,
)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    operation = (
        verify_legacy_parse_history_completion
        if args.verify_only
        else run_legacy_parse_history_import
    )
    try:
        result = operation(
            source_stage=args.source_stage,
            conversion_stage=args.conversion_stage,
            copy_path=args.copy_path,
            log_path=args.log_path,
            heartbeat_seconds=args.heartbeat_seconds,
        )
    except LegacyParseHistoryRunError as error:
        _emit(
            {
                "status": "failed",
                "reason": error.code,
                "phase": error.phase,
                "exit_code": error.exit_code,
                "full_parity": False,
            }
        )
        return error.exit_code
    _emit({**result, "exit_code": 0, "full_parity": False})
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="novel-phase7b2-legacy-parse-history",
        description=(
            "Add immutable legacy parse history to an existing B1 copy. "
            "The source restore and B2 conversion paths are read-only inputs. "
            "No additional B2 copy is made."
        ),
    )
    parser.add_argument(
        "--source-stage",
        type=Path,
        required=True,
        help="completed B1 restore stage used as the source of legacy rows",
    )
    parser.add_argument(
        "--conversion-stage",
        type=Path,
        required=True,
        help="completed B2 stage containing request.json and the conversion ledger",
    )
    parser.add_argument(
        "--copy-path",
        type=Path,
        required=True,
        help="existing B1 copy to update directly; this directory is not recopied",
    )
    parser.add_argument(
        "--log-path",
        type=Path,
        help="JSONL log path; defaults to a stable sibling file and appends each run",
    )
    parser.add_argument(
        "--heartbeat-seconds",
        type=int,
        default=30,
        help="heartbeat interval from 1 to 86400 seconds (default: 30)",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help=(
            "check B1 and parse-history completion markers only; do not scan "
            "legacy rows, raw files, or B2 ledger rows"
        ),
    )
    return parser


def _emit(value: object) -> None:
    sys.stdout.write(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    )


if __name__ == "__main__":
    raise SystemExit(main())
