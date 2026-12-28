"""Versioned SQLite persistence for curation decisions and frozen snapshots."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from novel_core._internal_archive_curation_models import (
    CurationCandidateSeed,
    CurationCounts,
    CurationDecisionOperation,
    CurationDecisionReceipt,
    CurationEvidenceRef,
    CurationInputValidationError,
    CurationListingSeed,
    CurationRevisionConflictError,
    CurationRunReceipt,
    CurationSnapshot,
    CurationStoreNotInitializedError,
    CurationStoreOwnershipError,
    CurationStoreSchemaError,
    ManualMatchDecisionOperation,
    ManualMatchReceipt,
)
from novel_core._internal_archive_curation_schema import create_schema, validate_schema
from novel_core._internal_archive_curation_store_read import (
    _candidate_row,
    _CurationStoreReader,
    _max_revision,
)

_DATABASE_NAME = "post-curation.sqlite3"


class InternalArchiveCurationStore(_CurationStoreReader):
    """Persist explicit curation choices in a dedicated workspace database."""

    def __init__(self, workspace_root: Path, workspace_id: str) -> None:
        self.root = workspace_root
        self.database_path = workspace_root / _DATABASE_NAME
        self.workspace_id = workspace_id

    @classmethod
    def initialize(
        cls, workspace_root: Path, workspace_id: str
    ) -> InternalArchiveCurationStore:
        root = Path(workspace_root).expanduser().resolve(strict=True)
        database_path = root / _DATABASE_NAME
        if database_path.exists() or database_path.is_symlink():
            return cls.open(root, workspace_id)
        created = False
        try:
            with database_path.open("xb"):
                created = True
            store = cls(root, workspace_id)
            with closing(store._connect()) as connection:
                connection.execute("BEGIN EXCLUSIVE")
                create_schema(connection, workspace_id)
                connection.commit()
        except BaseException:
            if created:
                database_path.unlink(missing_ok=True)
            raise
        return cls.open(root, workspace_id)

    @classmethod
    def open(
        cls, workspace_root: Path, workspace_id: str
    ) -> InternalArchiveCurationStore:
        try:
            root = Path(workspace_root).expanduser().resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise CurationStoreNotInitializedError(
                "the internal Archive workspace was not found"
            ) from error
        database_path = root / _DATABASE_NAME
        if not database_path.is_file() or database_path.is_symlink():
            raise CurationStoreNotInitializedError(
                "the curation store was not explicitly initialized"
            )
        store = cls(root, workspace_id)
        try:
            with closing(store._connect()) as connection:
                row = connection.execute(
                    "SELECT workspace_id FROM curation_workspace_metadata "
                    "WHERE singleton = 1"
                ).fetchone()
                if row is None or str(row["workspace_id"]) != workspace_id:
                    raise CurationStoreOwnershipError(
                        "the curation store belongs to another internal workspace"
                    )
                validate_schema(connection)
        except CurationStoreOwnershipError, CurationStoreSchemaError:
            raise
        except sqlite3.DatabaseError as error:
            raise CurationStoreSchemaError(
                "the curation database could not be opened"
            ) from error
        return store

    def create_run(
        self,
        *,
        curation_id: str,
        project_uuid: str,
        classification_run_id: str,
        classification_status: str,
        article_coverage: str,
        input_fingerprint: str,
        candidates: tuple[CurationCandidateSeed, ...],
        listings: tuple[CurationListingSeed, ...],
    ) -> CurationRunReceipt:
        now = _now()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT * FROM curation_runs WHERE curation_id = ?", (curation_id,)
            ).fetchone()
            if existing is not None:
                _assert_run_identity(
                    existing,
                    workspace_id=self.workspace_id,
                    project_uuid=project_uuid,
                    classification_run_id=classification_run_id,
                    classification_status=classification_status,
                    article_coverage=article_coverage,
                    input_fingerprint=input_fingerprint,
                )
                connection.commit()
                return self.get_receipt(curation_id, reused=True)
            try:
                connection.execute(
                    """INSERT INTO curation_runs (
                           curation_id, workspace_id, project_uuid,
                           classification_run_id, classification_status,
                           article_coverage, input_fingerprint, created_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        curation_id,
                        self.workspace_id,
                        project_uuid,
                        classification_run_id,
                        classification_status,
                        article_coverage,
                        input_fingerprint,
                        now,
                    ),
                )
                connection.executemany(
                    """INSERT INTO curation_candidates (
                           curation_id, subject_key, actor_status, actor_reason,
                           listing_status, listing_reason, proposal, proposal_reason,
                           semantic_work_belonging, semantic_post_kind,
                           semantic_task_id, semantic_result_id,
                           semantic_result_revision, semantic_result_fingerprint,
                           semantic_work_reason, semantic_kind_reason,
                           semantic_hold_reason, semantic_evidence_json,
                           observations_json
                       ) VALUES (
                           ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                       )""",
                    (
                        (
                            curation_id,
                            item.subject_key,
                            item.actor_status,
                            item.actor_reason,
                            item.listing_status,
                            item.listing_reason,
                            item.proposal,
                            item.proposal_reason,
                            item.semantic_work_belonging,
                            item.semantic_post_kind,
                            item.semantic_task_id,
                            item.semantic_result_id,
                            item.semantic_result_revision,
                            item.semantic_result_fingerprint,
                            item.semantic_work_reason,
                            item.semantic_kind_reason,
                            item.semantic_hold_reason,
                            _json(item.semantic_evidence_refs),
                            _json(item.observations),
                        )
                        for item in candidates
                    ),
                )
                self._insert_listings(connection, curation_id, listings)
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        return self.get_receipt(curation_id)

    def apply_decisions(
        self,
        *,
        curation_id: str,
        expected_revision: int,
        request_fingerprint: str,
        actor_label: str,
        operations: tuple[CurationDecisionOperation, ...],
    ) -> CurationDecisionReceipt:
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """SELECT revision, operation_count FROM curation_revisions
                   WHERE curation_id = ? AND request_fingerprint = ?""",
                (curation_id, request_fingerprint),
            ).fetchone()
            if existing is not None:
                connection.commit()
                return CurationDecisionReceipt(
                    curation_id,
                    int(existing["revision"]),
                    request_fingerprint,
                    int(existing["operation_count"]),
                    True,
                )
            current = _max_revision(connection, "curation_revisions", curation_id)
            if current != expected_revision:
                connection.rollback()
                raise CurationRevisionConflictError(
                    f"expected revision {expected_revision}, "
                    f"current revision is {current}"
                )
            revision = current + 1
            try:
                connection.execute(
                    """INSERT INTO curation_revisions VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        curation_id,
                        revision,
                        request_fingerprint,
                        actor_label,
                        len(operations),
                        _now(),
                    ),
                )
                for operation in operations:
                    if (
                        _candidate_row(connection, curation_id, operation.subject_key)
                        is None
                    ):
                        raise CurationInputValidationError(
                            "decision subject is outside this curation run"
                        )
                    connection.execute(
                        """INSERT INTO curation_decisions VALUES (
                               ?, ?, ?, ?, ?, ?, ?, ?
                           )""",
                        (
                            curation_id,
                            operation.subject_key,
                            revision,
                            operation.decision,
                            operation.reason,
                            _json(operation.evidence_refs),
                            actor_label,
                            _now(),
                        ),
                    )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        return CurationDecisionReceipt(
            curation_id, revision, request_fingerprint, len(operations), False
        )

    def apply_manual_decisions(
        self,
        *,
        curation_id: str,
        expected_revision: int,
        request_fingerprint: str,
        actor_label: str,
        operations: tuple[ManualMatchDecisionOperation, ...],
    ) -> ManualMatchReceipt:
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """SELECT revision, operation_count FROM manual_match_revisions
                   WHERE curation_id = ? AND request_fingerprint = ?""",
                (curation_id, request_fingerprint),
            ).fetchone()
            if existing is not None:
                connection.commit()
                return ManualMatchReceipt(
                    curation_id,
                    int(existing["revision"]),
                    request_fingerprint,
                    int(existing["operation_count"]),
                    True,
                )
            current = _max_revision(connection, "manual_match_revisions", curation_id)
            if current != expected_revision:
                connection.rollback()
                raise CurationRevisionConflictError(
                    f"expected manual revision {expected_revision}, "
                    f"current revision is {current}"
                )
            revision = current + 1
            try:
                connection.execute(
                    """INSERT INTO manual_match_revisions VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        curation_id,
                        revision,
                        request_fingerprint,
                        actor_label,
                        len(operations),
                        _now(),
                    ),
                )
                for operation in operations:
                    member = connection.execute(
                        """SELECT 1 FROM curation_match_candidates
                           WHERE curation_id = ? AND article_parse_run_id = ?
                             AND article_post_ordinal = ? AND candidate_ordinal = ?
                             AND subject_key = ?""",
                        (
                            curation_id,
                            operation.article_parse_run_id,
                            operation.article_post_ordinal,
                            operation.candidate_ordinal,
                            operation.subject_key,
                        ),
                    ).fetchone()
                    if member is None:
                        raise CurationInputValidationError(
                            "manual match candidate does not belong to this listing"
                        )
                    prior = connection.execute(
                        """SELECT COALESCE(MAX(revision), 0) + 1
                           FROM manual_match_decisions
                           WHERE curation_id = ? AND article_parse_run_id = ?
                             AND article_post_ordinal = ? AND candidate_ordinal = ?""",
                        (
                            curation_id,
                            operation.article_parse_run_id,
                            operation.article_post_ordinal,
                            operation.candidate_ordinal,
                        ),
                    ).fetchone()
                    connection.execute(
                        """INSERT INTO manual_match_decisions VALUES (
                               ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                           )""",
                        (
                            curation_id,
                            operation.article_parse_run_id,
                            operation.article_post_ordinal,
                            operation.candidate_ordinal,
                            operation.subject_key,
                            1 if prior is None else int(prior[0]),
                            revision,
                            operation.decision,
                            operation.reason,
                            _json(operation.evidence_refs),
                            actor_label,
                            _now(),
                        ),
                    )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        return ManualMatchReceipt(
            curation_id, revision, request_fingerprint, len(operations), False
        )

    def create_snapshot(
        self,
        *,
        curation_id: str,
        expected_revision: int,
        fingerprint: str,
        ordered_subject_keys: tuple[str, ...],
    ) -> CurationSnapshot:
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT snapshot_id FROM curation_snapshots WHERE fingerprint = ?",
                (fingerprint,),
            ).fetchone()
            if existing is not None:
                connection.commit()
                return self.get_snapshot(int(existing[0]), reused=True)
            current = _max_revision(connection, "curation_revisions", curation_id)
            if current != expected_revision:
                connection.rollback()
                raise CurationRevisionConflictError(
                    f"expected revision {expected_revision}, "
                    f"current revision is {current}"
                )
            rows = _current_decision_rows(connection, curation_id, current)
            counts = _counts_from_rows(rows)
            run = connection.execute(
                """SELECT classification_status, article_coverage FROM curation_runs
                   WHERE curation_id = ?""",
                (curation_id,),
            ).fetchone()
            if run is None:
                raise CurationStoreSchemaError("curation run was not found")
            adopted = tuple(
                str(row["subject_key"])
                for row in rows
                if str(row["decision"] or "undecided") == "adopt"
            )
            if len(set(ordered_subject_keys)) != len(ordered_subject_keys) or set(
                ordered_subject_keys
            ) != set(adopted):
                connection.rollback()
                raise CurationInputValidationError(
                    "snapshot order must list each adopted subject exactly once"
                )
            complete = (
                counts.hold == 0
                and counts.undecided == 0
                and str(run["classification_status"]) == "succeeded"
                and str(run["article_coverage"]) == "complete"
            )
            cursor = connection.execute(
                """INSERT INTO curation_snapshots (
                       curation_id, curation_revision, fingerprint,
                       complete, counts_json, created_at
                   ) VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    curation_id,
                    current,
                    fingerprint,
                    int(complete),
                    _json(counts),
                    _now(),
                ),
            )
            if cursor.lastrowid is None:
                raise CurationStoreSchemaError("snapshot insert returned no ID")
            snapshot_id = cursor.lastrowid
            current_by_subject = {str(row["subject_key"]): row for row in rows}
            for ordinal, subject_key in enumerate(ordered_subject_keys, start=1):
                decision = current_by_subject[subject_key]
                candidate = connection.execute(
                    """SELECT * FROM curation_candidates
                       WHERE curation_id = ? AND subject_key = ?""",
                    (curation_id, subject_key),
                ).fetchone()
                if candidate is None or decision["revision"] is None:
                    raise CurationStoreSchemaError(
                        "adopted snapshot subject has no decision revision"
                    )
                connection.execute(
                    """INSERT INTO curation_snapshot_items VALUES (
                           ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                       )""",
                    (
                        snapshot_id,
                        curation_id,
                        ordinal,
                        subject_key,
                        int(decision["revision"]),
                        str(decision["reason"]),
                        str(decision["evidence_json"]),
                        str(candidate["observations_json"]),
                        candidate["semantic_task_id"],
                        candidate["semantic_result_id"],
                        candidate["semantic_result_revision"],
                        candidate["semantic_result_fingerprint"],
                    ),
                )
            connection.commit()
        return self.get_snapshot(snapshot_id)

    def _insert_listings(
        self,
        connection: sqlite3.Connection,
        curation_id: str,
        listings: tuple[CurationListingSeed, ...],
    ) -> None:
        for listing in listings:
            connection.execute(
                "INSERT INTO curation_listings VALUES (?, ?, ?, ?, ?, ?)",
                (
                    curation_id,
                    listing.article_parse_run_id,
                    listing.article_post_ordinal,
                    listing.resolution,
                    listing.reason,
                    listing.subject_key,
                ),
            )
            connection.executemany(
                "INSERT INTO curation_match_candidates VALUES (?, ?, ?, ?, ?, ?)",
                (
                    (
                        curation_id,
                        item.article_parse_run_id,
                        item.article_post_ordinal,
                        item.candidate_ordinal,
                        item.subject_key,
                        item.mechanical_status,
                    )
                    for item in listing.candidates
                ),
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            f"{self.database_path.as_uri()}?mode=rw", uri=True, timeout=5.0
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection


def _current_decision_rows(
    connection: sqlite3.Connection, curation_id: str, revision: int
) -> list[sqlite3.Row]:
    return connection.execute(
        """SELECT c.subject_key, d.revision, d.decision, d.reason, d.evidence_json
           FROM curation_candidates AS c
           LEFT JOIN curation_decisions AS d
             ON d.curation_id = c.curation_id AND d.subject_key = c.subject_key
            AND d.revision = (
                SELECT MAX(d2.revision) FROM curation_decisions AS d2
                WHERE d2.curation_id = c.curation_id
                  AND d2.subject_key = c.subject_key AND d2.revision <= ?
            )
           WHERE c.curation_id = ? ORDER BY c.subject_key""",
        (revision, curation_id),
    ).fetchall()


def _counts_from_rows(rows: list[sqlite3.Row]) -> CurationCounts:
    counts = {"adopt": 0, "exclude": 0, "hold": 0, "undecided": 0}
    for row in rows:
        counts[str(row["decision"] or "undecided")] += 1
    return CurationCounts(**counts)


def _assert_run_identity(
    row: sqlite3.Row,
    *,
    workspace_id: str,
    project_uuid: str,
    classification_run_id: str,
    classification_status: str,
    article_coverage: str,
    input_fingerprint: str,
) -> None:
    if (
        str(row["workspace_id"]) != workspace_id
        or str(row["project_uuid"]) != project_uuid
        or str(row["classification_run_id"]) != classification_run_id
        or str(row["classification_status"]) != classification_status
        or str(row["article_coverage"]) != article_coverage
        or str(row["input_fingerprint"]) != input_fingerprint
    ):
        raise CurationStoreSchemaError("curation identity fingerprint collided")


def _json(value: object) -> str:
    return json.dumps(_plain(value), ensure_ascii=False, separators=(",", ":"))


def _plain(value: object) -> object:
    if isinstance(value, CurationCounts):
        return {
            "adopt": value.adopt,
            "exclude": value.exclude,
            "hold": value.hold,
            "undecided": value.undecided,
        }
    if isinstance(value, CurationEvidenceRef):
        return {"parse_run_id": value.parse_run_id, "post_ordinal": value.post_ordinal}
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    return value


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
