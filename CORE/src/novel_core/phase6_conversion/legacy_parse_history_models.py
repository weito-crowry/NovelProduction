"""Typed operation and progress records for legacy parse history import."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class LegacyParseHistoryProgress:
    """Actual table/row progress for a later operator runner."""

    phase: Literal[
        "workspace_started",
        "table_started",
        "table_rows",
        "table_complete",
        "workspace_complete",
    ]
    workspace_id: str
    source_table: str | None
    rows_completed: int
    rows_total: int
    workspaces_completed: int
    workspaces_total: int


@dataclass(frozen=True, slots=True)
class LegacyParseHistoryTableOperation:
    source_table: str
    target_store: str
    source_sha256: str
    source_row_count: int


LegacyParseHistoryProgressCallback = Callable[[LegacyParseHistoryProgress], None]
