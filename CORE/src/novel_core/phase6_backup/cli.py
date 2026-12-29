from __future__ import annotations

import argparse
import json
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from novel_core.phase6_backup.inventory import inventory_sources
from novel_core.phase6_backup.models import (
    BackupError,
    SourceRoot,
    atomic_write_json,
    check_capacity,
    dump_redacted_report,
    load_json,
    validate_destination,
)
from novel_core.phase6_backup.operations import (
    backup_set,
    discard_incomplete,
    restore_stage,
    restore_work_path,
    verify_backup,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m novel_core.phase6_backup.cli",
        description="Offline Phase 6-B1 backup and isolated stage restore tools.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    inventory = commands.add_parser("inventory", help="list explicit source roots")
    _add_roots(inventory)
    inventory.add_argument("--report-json", type=Path)

    backup = commands.add_parser("backup", help="copy one consistent backup set")
    _add_roots(backup)
    backup.add_argument("--destination-root", required=True, type=Path)
    backup.add_argument("--backup-set-id")
    backup.add_argument("--quiescence-evidence", type=Path)
    backup.add_argument("--resume", action="store_true")
    backup.add_argument("--dry-run", action="store_true")
    backup.add_argument("--report-json", type=Path)

    verify = commands.add_parser("verify", help="verify backup hashes and databases")
    verify.add_argument("--backup", required=True, type=Path)
    verify.add_argument("--report-json", type=Path)

    restore = commands.add_parser("restore", help="restore into a new isolated stage")
    restore.add_argument("--backup", required=True, type=Path)
    restore.add_argument("--stage", required=True, type=Path)
    restore.add_argument("--resume", action="store_true")
    restore.add_argument("--dry-run", action="store_true")
    restore.add_argument("--report-json", type=Path)

    discard = commands.add_parser(
        "discard", help="discard one owned incomplete operation"
    )
    discard.add_argument(
        "--operation-kind", choices=("backup", "restore"), required=True
    )
    discard.add_argument("--operation-id", required=True)
    discard.add_argument("--destination-root", type=Path)
    discard.add_argument("--stage", type=Path)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "inventory":
            return _inventory(args)
        if args.command == "backup":
            return _backup(args)
        if args.command == "verify":
            return _verify(args)
        if args.command == "restore":
            return _restore(args)
        if args.command == "discard":
            return _discard(args)
    except BackupError as exc:
        _emit({"report_version": 1, "status": "failed", "error_code": exc.code})
        return 2
    except Exception:
        _emit(
            {"report_version": 1, "status": "failed", "error_code": "operation_failed"}
        )
        return 2
    parser.error("unsupported command")
    return 2


def _inventory(args: argparse.Namespace) -> int:
    inventory = inventory_sources(_roots(args.root))
    report = dump_redacted_report(
        status="inventory_only",
        backup_set_id="",
        file_count=len(inventory.assets),
        database_count=len(inventory.databases),
        bytes_total=inventory.estimated_bytes,
        checks={"execution": {"status": "not_run"}},
    )
    _write_report(args.report_json, report)
    _emit(report)
    return 0


def _backup(args: argparse.Namespace) -> int:
    roots = _roots(args.root)
    if args.dry_run:
        inventory = inventory_sources(roots)
        destination = validate_destination(args.destination_root, inventory.roots)
        check_capacity(destination, inventory.estimated_bytes)
        report = dump_redacted_report(
            status="dry_run",
            backup_set_id=args.backup_set_id or "",
            file_count=len(inventory.assets),
            database_count=len(inventory.databases),
            bytes_total=inventory.estimated_bytes,
            checks={
                "destination_capacity": {"status": "ok"},
                "writer_quiescence": {"status": "not_attested"},
                "copy": {"status": "not_run"},
            },
        )
        _write_report(args.report_json, report)
        _emit(report)
        return 0
    if args.quiescence_evidence is None:
        raise BackupError("quiescence_evidence_required")
    evidence = load_json(args.quiescence_evidence)
    selected_id = args.backup_set_id or str(uuid.uuid4())
    result = backup_set(
        roots=roots,
        destination_root=args.destination_root,
        backup_set_id=selected_id,
        evidence=evidence,
        resume=args.resume,
    )
    report = _read_report(result.path / "report.json")
    _write_report(args.report_json, report)
    _emit(report)
    return 0 if result.status == "complete" else 2


def _verify(args: argparse.Namespace) -> int:
    report = verify_backup(args.backup)
    _write_report(args.report_json, report)
    _emit(report)
    return 0 if report["status"] == "complete" else 2


def _restore(args: argparse.Namespace) -> int:
    if args.dry_run:
        report = verify_backup(args.backup)
        manifest = load_json(args.backup / "manifest.json")
        roots = tuple(
            SourceRoot(
                role=str(root["role"]),
                alias=str(root["alias"]),
                path=Path(str(root["selected_path"])),
            )
            for root in manifest["source_roots"]
        )
        destination = validate_destination(args.stage, roots)
        total_bytes = int(report.get("bytes_total", 0))
        check_capacity(destination.parent, total_bytes)
        if report["status"] != "complete":
            raise BackupError("backup_set_not_complete")
        report["checks"]["stage_destination"] = {"status": "ready"}
        report["checks"]["stage_copy"] = {"status": "not_run"}
        _write_report(args.report_json, report)
        _emit(report)
        return 0
    result = restore_stage(
        backup_path=args.backup,
        stage_path=args.stage,
        resume=args.resume,
    )
    report = _read_report(result.path / "restore-report.json")
    _write_report(args.report_json, report)
    _emit(report)
    return 0


def _discard(args: argparse.Namespace) -> int:
    selected_id = args.operation_id
    if args.operation_kind == "backup":
        if args.destination_root is None or args.stage is not None:
            raise BackupError("discard_target_required")
        work_path = args.destination_root / f".{selected_id}.wip"
    else:
        if args.stage is None or args.destination_root is not None:
            raise BackupError("discard_target_required")
        work_path = restore_work_path(args.stage, selected_id)
    discard_incomplete(
        operation_kind=args.operation_kind,
        operation_id=selected_id,
        work_path=work_path,
    )
    report = {
        "report_version": 1,
        "status": "discarded",
        "operation_kind": args.operation_kind,
    }
    _emit(report)
    return 0


def _add_roots(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--root",
        action="append",
        required=True,
        metavar="ROLE:ALIAS=PATH",
        help=(
            "repeat: archive, isolated_archive, registry, internal_archive, or novel"
        ),
    )


def _roots(values: list[str]) -> tuple[SourceRoot, ...]:
    roots: list[SourceRoot] = []
    for value in values:
        selector, separator, raw_path = value.partition("=")
        if not separator or not raw_path:
            raise BackupError("invalid_source_root_selector")
        role, colon, alias = selector.partition(":")
        if not colon or not alias:
            raise BackupError("invalid_source_root_selector")
        roots.append(SourceRoot(role=role, alias=alias, path=Path(raw_path)))
    return tuple(roots)


def _read_report(path: Path) -> dict[str, Any]:
    return load_json(path)


def _write_report(path: Path | None, report: dict[str, Any]) -> None:
    if path is not None:
        atomic_write_json(path, report)


def _emit(report: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(report, ensure_ascii=False, sort_keys=True) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
