"""Redacted command line for Phase 6-B2 stage conversion."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

from novel_core.phase6_backup.models import BackupError
from novel_core.phase6_conversion.models import ConversionError
from novel_core.phase6_conversion.operations import (
    apply_conversion,
    dry_run_conversion,
    resume_conversion,
    verify_conversion_source_binding,
)
from novel_core.phase6_conversion.source import verify_backup_stage

_ASSET_ID = re.compile(r"^[0-9a-f]{24}$", re.ASCII)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "verify":
            source = verify_backup_stage(args.source_stage)
            output = None
            if args.output_stage is not None:
                output = verify_conversion_source_binding(
                    source_stage=args.source_stage,
                    output_stage=args.output_stage,
                )
            _emit(
                {
                    "status": "complete",
                    "source_stage": "verified",
                    "archive_database_asset_ids": [
                        str(item.get("asset_id"))
                        for item in source["manifest"].get("databases", [])
                        if isinstance(item, dict)
                        and item.get("source_root_role") == "archive"
                    ],
                    "output_stage": "verified" if output is not None else "not_checked",
                    "full_parity": False,
                    "table_summaries": (
                        output.get("table_summaries", []) if output is not None else []
                    ),
                }
            )
            return 0

        selections = _parse_selections(args.archive)
        if args.command == "dry-run":
            _emit(
                dry_run_conversion(
                    source_stage=args.source_stage,
                    selections=selections,
                )
            )
        elif args.command == "apply":
            _emit(
                apply_conversion(
                    source_stage=args.source_stage,
                    output_stage=args.output_stage,
                    selections=selections,
                )
            )
        elif args.command == "resume":
            _emit(
                resume_conversion(
                    source_stage=args.source_stage,
                    output_stage=args.output_stage,
                    selections=selections,
                )
            )
        else:
            raise ConversionError("unsupported_command")
        return 0
    except (ConversionError, BackupError, OSError, ValueError, TypeError) as error:
        reason = (
            error.code
            if isinstance(error, ConversionError)
            else "invalid_or_unverified_input"
        )
        _emit({"status": "failed", "reason": reason, "full_parity": False})
        return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="novel-phase6-convert")
    commands = parser.add_subparsers(dest="command", required=True)

    verify = commands.add_parser("verify")
    verify.add_argument("--source-stage", type=Path, required=True)
    verify.add_argument("--output-stage", type=Path)

    for name in ("dry-run", "apply", "resume"):
        command = commands.add_parser(name)
        command.add_argument("--source-stage", type=Path, required=True)
        command.add_argument(
            "--archive",
            action="append",
            required=True,
            metavar="ASSET_ID=WORKSPACE_UUID",
        )
        if name != "dry-run":
            command.add_argument("--output-stage", type=Path, required=True)
    return parser


def _parse_selections(values: list[str]) -> dict[str, str]:
    selections: dict[str, str] = {}
    for value in values:
        asset_id, separator, workspace_id = value.partition("=")
        if not separator or _ASSET_ID.fullmatch(asset_id) is None:
            raise ConversionError("archive_selection_invalid")
        try:
            if str(UUID(workspace_id)) != workspace_id:
                raise ValueError
        except (ValueError, TypeError, AttributeError) as error:
            raise ConversionError("workspace_id_invalid") from error
        if asset_id in selections:
            raise ConversionError("archive_asset_selected_twice")
        selections[asset_id] = workspace_id
    return selections


def _emit(value: object) -> None:
    sys.stdout.write(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    )


if __name__ == "__main__":
    raise SystemExit(main())
