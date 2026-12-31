"""Models and stable identity rules for Phase 6-B2 conversion."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

LEDGER_SCHEMA_VERSION = 1
TRANSFORM_VERSION = "phase6b2-raw-artifacts-v1"
PROJECTED_TABLE = "raw_artifacts"
PROJECTED_STORE = "source-store-v3"
LEGACY_ONLY_STORE = "legacy-preserved"
LEGACY_SOURCE_HISTORY_IMPORT_STATE_FILE = "legacy-source-history-import.json"
LEGACY_SOURCE_HISTORY_IMPORT_STATE_VERSION = 1


class ConversionError(RuntimeError):
    """Expected conversion failure with a redacted stable code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class ArchiveSelection:
    asset_id: str
    workspace_id: str
    project_uuid: str
    workspace_key: str
    database_path: Path
    database_sha256: str
    table_names: tuple[str, ...]
    expected_table_counts: dict[str, int]


@dataclass(frozen=True, slots=True)
class TablePlan:
    selection: ArchiveSelection
    source_table: str
    target_store: str
    transform_version: str
    source_sha256: str
    source_row_count: int
    target_candidate_count: int
    projected_count: int
    unprojected_count: int


def operation_id(
    *,
    backup_set_id: str,
    stable_workspace_id: str,
    legacy_project_uuid: str,
    source_table: str,
    target_store: str,
    transform_version: str,
) -> str:
    """Hash the complete immutable migration unit identity."""
    import hashlib
    import json

    payload = json.dumps(
        [
            backup_set_id,
            stable_workspace_id,
            legacy_project_uuid,
            source_table,
            target_store,
            transform_version,
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def report_counts(plans: tuple[TablePlan, ...]) -> dict[str, Any]:
    grouped: dict[str, dict[str, int]] = {}
    for plan in plans:
        summary = grouped.setdefault(
            plan.source_table,
            {
                "source_row_count": 0,
                "target_candidate_count": 0,
                "projected_count": 0,
                "unprojected_count": 0,
            },
        )
        summary["source_row_count"] += plan.source_row_count
        summary["target_candidate_count"] += plan.target_candidate_count
        summary["projected_count"] += plan.projected_count
        summary["unprojected_count"] += plan.unprojected_count
    table_summaries = []
    for table, counts in sorted(grouped.items()):
        if counts["source_row_count"] == 0:
            status = "empty_preserved"
        elif counts["projected_count"] == 0:
            status = "unprojected_legacy_preserved"
        elif counts["unprojected_count"] == 0:
            status = "projected"
        else:
            status = "projected_subset"
        table_summaries.append({"source_table": table, **counts, "status": status})
    return {
        "table_count": len(table_summaries),
        "operation_count": len(plans),
        "table_summaries": table_summaries,
        "source_row_count": sum(plan.source_row_count for plan in plans),
        "target_candidate_count": sum(plan.target_candidate_count for plan in plans),
        "projected_count": sum(plan.projected_count for plan in plans),
        "unprojected_count": sum(plan.unprojected_count for plan in plans),
        "full_parity": False,
    }
