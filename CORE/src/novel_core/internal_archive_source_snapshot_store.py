"""SQLite persistence for immutable Novel-owned source snapshots and adoptions."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from typing import cast

from novel_core._internal_archive_source_snapshot_models import (
    SourceAdoption,
    SourceSnapshot,
    SourceSnapshotNotFoundError,
    SourceSnapshotValidationError,
)


class InternalArchiveSourceSnapshotStore:
    """Persist source snapshot bytes and adoption records in one story database."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def save_snapshot(self, snapshot: SourceSnapshot) -> SourceSnapshot:
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            row = _fetch_row(
                self._connection,
                "SELECT * FROM archive_source_snapshots "
                "WHERE integrated_project_id = ? AND fingerprint = ?",
                (snapshot.integrated_project_id, snapshot.fingerprint),
            )
            if row is not None:
                self._connection.commit()
                return self._snapshot_from_row(row)

            self._connection.execute(
                """INSERT INTO archive_source_snapshots (
                       snapshot_id, integrated_project_id, novel_slug,
                       workspace_id, archive_project_uuid, restore_id,
                       restore_revision, curation_id, curation_snapshot_id,
                       curation_revision, curation_snapshot_fingerprint,
                       manual_match_revision, episode_id, fingerprint,
                       source_hash, effective_hash, completeness_json,
                       locators_json, content_json, created_at
                   ) VALUES (
                       ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                   )""",
                (
                    snapshot.snapshot_id,
                    snapshot.integrated_project_id,
                    snapshot.novel_slug,
                    snapshot.workspace_id,
                    snapshot.archive_project_uuid,
                    snapshot.restore_id,
                    snapshot.restore_revision,
                    snapshot.curation_id,
                    snapshot.curation_snapshot_id,
                    snapshot.curation_revision,
                    snapshot.curation_snapshot_fingerprint,
                    snapshot.manual_match_revision,
                    snapshot.episode_id,
                    snapshot.fingerprint,
                    snapshot.source_hash,
                    snapshot.effective_hash,
                    _canonical_json(snapshot.completeness),
                    _canonical_json(snapshot.locators),
                    _canonical_json(snapshot.content),
                    snapshot.created_at,
                ),
            )
            self._connection.commit()
            return snapshot
        except Exception:
            if self._connection.in_transaction:
                self._connection.rollback()
            raise

    def get_snapshot(
        self, snapshot_id: str, integrated_project_id: str
    ) -> SourceSnapshot:
        row = _fetch_row(
            self._connection,
            "SELECT * FROM archive_source_snapshots "
            "WHERE snapshot_id = ? AND integrated_project_id = ?",
            (snapshot_id, integrated_project_id),
        )
        if row is None:
            raise SourceSnapshotNotFoundError("source snapshot was not found")
        return self._snapshot_from_row(row)

    def insert_adoption(self, adoption: SourceAdoption, *, work_id: int) -> None:
        self._connection.execute(
            """INSERT INTO archive_source_adoptions (
                   adoption_id, integrated_project_id, snapshot_id, work_id,
                   episode_id, expected_draft_id, expected_revision, draft_id,
                   draft_revision, reason, text_changed, created_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                adoption.adoption_id,
                adoption.integrated_project_id,
                adoption.snapshot_id,
                work_id,
                adoption.episode_id,
                adoption.expected_draft_id,
                adoption.expected_revision,
                adoption.draft_id,
                adoption.draft_revision,
                adoption.reason,
                int(adoption.text_changed),
                adoption.created_at,
            ),
        )

    @staticmethod
    def _snapshot_from_row(row: Mapping[str, object]) -> SourceSnapshot:
        try:
            completeness = json.loads(str(row["completeness_json"]))
            locators = json.loads(str(row["locators_json"]))
            content = json.loads(str(row["content_json"]))
        except (TypeError, json.JSONDecodeError) as error:
            raise SourceSnapshotValidationError(
                "stored source snapshot JSON is invalid"
            ) from error
        if not all(
            isinstance(value, dict) for value in (completeness, locators, content)
        ):
            raise SourceSnapshotValidationError(
                "stored source snapshot JSON has an invalid shape"
            )
        return SourceSnapshot(
            str(row["snapshot_id"]),
            str(row["integrated_project_id"]),
            str(row["novel_slug"]),
            str(row["workspace_id"]),
            str(row["archive_project_uuid"]),
            str(row["restore_id"]),
            cast(int, row["restore_revision"]),
            str(row["curation_id"]),
            cast(int, row["curation_snapshot_id"]),
            cast(int, row["curation_revision"]),
            str(row["curation_snapshot_fingerprint"]),
            cast(int, row["manual_match_revision"]),
            cast(int, row["episode_id"]),
            str(row["fingerprint"]),
            str(row["source_hash"]),
            str(row["effective_hash"]),
            cast(dict[str, object], completeness),
            cast(dict[str, object], locators),
            cast(dict[str, object], content),
            str(row["created_at"]),
        )


def _fetch_row(
    connection: sqlite3.Connection,
    query: str,
    parameters: tuple[object, ...],
) -> dict[str, object] | None:
    cursor = connection.execute(query, parameters)
    row = cursor.fetchone()
    if row is None:
        return None
    if isinstance(row, sqlite3.Row):
        return {str(column[0]): row[column[0]] for column in cursor.description or ()}
    return {
        str(column[0]): value
        for column, value in zip(cursor.description or (), row, strict=True)
    }


def _canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
