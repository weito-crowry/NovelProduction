"""Readback helpers for immutable internal Archive curation records."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from typing import cast

from novel_core._internal_archive_curation_helpers import validate_page
from novel_core._internal_archive_curation_models import (
    CurationArticleCoverage,
    CurationCandidate,
    CurationClassificationStatus,
    CurationCounts,
    CurationDecision,
    CurationEvidenceRef,
    CurationInputValidationError,
    CurationPage,
    CurationProposal,
    CurationRecordNotFoundError,
    CurationRunReceipt,
    CurationSnapshot,
    CurationSnapshotItem,
    CurationStoreSchemaError,
    ManualMatchDecisionRecord,
    ManualMatchDecisionValue,
    ManualMatchResolution,
    ManualMatchState,
)


class _CurationStoreReader:
    def _connect(self) -> sqlite3.Connection:
        raise NotImplementedError

    def list_receipts(
        self, project_uuid: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[int, tuple[CurationRunReceipt, ...]]:
        validate_page(limit, offset)
        with closing(self._connect()) as connection:
            total_row = connection.execute(
                "SELECT COUNT(*) FROM curation_runs WHERE project_uuid = ?",
                (project_uuid,),
            ).fetchone()
            rows = connection.execute(
                """SELECT curation_id FROM curation_runs
                   WHERE project_uuid = ? ORDER BY created_at DESC, curation_id
                   LIMIT ? OFFSET ?""",
                (project_uuid, limit, offset),
            ).fetchall()
        items = tuple(self.get_receipt(str(row["curation_id"])) for row in rows)
        return (0 if total_row is None else int(total_row[0]), items)

    def get_receipt(
        self, curation_id: str, *, reused: bool = False
    ) -> CurationRunReceipt:
        with closing(self._connect()) as connection:
            row = connection.execute(
                """SELECT r.*,
                          (SELECT COUNT(*) FROM curation_candidates AS c
                           WHERE c.curation_id = r.curation_id) AS candidate_count,
                          (SELECT COUNT(*) FROM curation_listings AS l
                           WHERE l.curation_id = r.curation_id) AS listing_count
                   FROM curation_runs AS r WHERE r.curation_id = ?""",
                (curation_id,),
            ).fetchone()
            if row is None:
                raise CurationRecordNotFoundError("curation run was not found")
            current = _max_revision(connection, "curation_revisions", curation_id)
            manual = _max_revision(connection, "manual_match_revisions", curation_id)
        return CurationRunReceipt(
            str(row["curation_id"]),
            str(row["workspace_id"]),
            str(row["project_uuid"]),
            str(row["classification_run_id"]),
            cast(CurationClassificationStatus, str(row["classification_status"])),
            cast(CurationArticleCoverage, str(row["article_coverage"])),
            str(row["input_fingerprint"]),
            int(row["candidate_count"]),
            int(row["listing_count"]),
            current,
            manual,
            reused,
        )

    def get_candidate(self, curation_id: str, subject_key: str) -> CurationCandidate:
        with closing(self._connect()) as connection:
            row = _candidate_row(connection, curation_id, subject_key)
        if row is None:
            raise CurationInputValidationError("curation subject was not found")
        return _candidate_from_row(row)

    def list_candidates(
        self, curation_id: str, *, limit: int, offset: int
    ) -> CurationPage:
        with closing(self._connect()) as connection:
            total_row = connection.execute(
                "SELECT COUNT(*) FROM curation_candidates WHERE curation_id = ?",
                (curation_id,),
            ).fetchone()
            rows = connection.execute(
                """SELECT c.*, d.revision AS decision_revision,
                          d.decision, d.reason AS decision_reason,
                          d.evidence_json AS decision_evidence_json,
                          d.actor_label AS decision_actor
                   FROM curation_candidates AS c
                   LEFT JOIN curation_decisions AS d
                     ON d.curation_id = c.curation_id
                    AND d.subject_key = c.subject_key
                    AND d.revision = (
                        SELECT MAX(d2.revision) FROM curation_decisions AS d2
                        WHERE d2.curation_id = c.curation_id
                          AND d2.subject_key = c.subject_key
                    )
                   WHERE c.curation_id = ?
                   ORDER BY c.subject_key LIMIT ? OFFSET ?""",
                (curation_id, limit, offset),
            ).fetchall()
            counts = _current_counts(connection, curation_id)
            revision = _max_revision(connection, "curation_revisions", curation_id)
        return CurationPage(
            0 if total_row is None else int(total_row[0]),
            tuple(_candidate_from_row(row) for row in rows),
            counts,
            revision,
        )

    def list_snapshots(
        self, curation_id: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[int, tuple[CurationSnapshot, ...]]:
        validate_page(limit, offset)
        with closing(self._connect()) as connection:
            total_row = connection.execute(
                "SELECT COUNT(*) FROM curation_snapshots WHERE curation_id = ?",
                (curation_id,),
            ).fetchone()
            rows = connection.execute(
                """SELECT snapshot_id FROM curation_snapshots
                   WHERE curation_id = ? ORDER BY curation_revision, snapshot_id
                   LIMIT ? OFFSET ?""",
                (curation_id, limit, offset),
            ).fetchall()
        items = tuple(self.get_snapshot(int(row["snapshot_id"])) for row in rows)
        return (0 if total_row is None else int(total_row[0]), items)

    def list_decision_history(
        self,
        curation_id: str,
        subject_key: str,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[int, tuple[dict[str, object], ...]]:
        validate_page(limit, offset)
        with closing(self._connect()) as connection:
            total_row = connection.execute(
                """SELECT COUNT(*) FROM curation_decisions
                   WHERE curation_id = ? AND subject_key = ?""",
                (curation_id, subject_key),
            ).fetchone()
            rows = connection.execute(
                """SELECT * FROM curation_decisions
                   WHERE curation_id = ? AND subject_key = ?
                   ORDER BY revision DESC LIMIT ? OFFSET ?""",
                (curation_id, subject_key, limit, offset),
            ).fetchall()
        items = tuple(
            {
                "curation_id": str(row["curation_id"]),
                "subject_key": str(row["subject_key"]),
                "revision": int(row["revision"]),
                "decision": str(row["decision"]),
                "reason": str(row["reason"]),
                "evidence_refs": _evidence_refs(str(row["evidence_json"])),
                "actor_label": str(row["actor_label"]),
                "created_at": str(row["created_at"]),
            }
            for row in rows
        )
        return (0 if total_row is None else int(total_row[0]), items)

    def resolve_manual_match(
        self,
        curation_id: str,
        article_parse_run_id: str,
        article_post_ordinal: int,
        *,
        manual_revision: int | None = None,
    ) -> ManualMatchResolution:
        with closing(self._connect()) as connection:
            current_revision = _max_revision(
                connection, "manual_match_revisions", curation_id
            )
            if manual_revision is not None and (
                not isinstance(manual_revision, int)
                or isinstance(manual_revision, bool)
                or not 0 <= manual_revision <= current_revision
            ):
                raise CurationInputValidationError(
                    "manual match revision is outside the curation history"
                )
            listing = connection.execute(
                """SELECT 1 FROM curation_listings
                   WHERE curation_id = ? AND article_parse_run_id = ?
                     AND article_post_ordinal = ?""",
                (curation_id, article_parse_run_id, article_post_ordinal),
            ).fetchone()
            if listing is None:
                raise CurationStoreSchemaError("curation listing was not found")
            manual_revision_clause = (
                "AND d2.batch_revision <= ? " if manual_revision is not None else ""
            )
            parameters: tuple[object, ...] = (
                (
                    manual_revision,
                    curation_id,
                    article_parse_run_id,
                    article_post_ordinal,
                )
                if manual_revision is not None
                else (curation_id, article_parse_run_id, article_post_ordinal)
            )
            rows = connection.execute(
                """SELECT c.candidate_ordinal, c.subject_key, c.mechanical_status,
                          d.decision
                   FROM curation_match_candidates AS c
                   LEFT JOIN manual_match_decisions AS d
                     ON d.curation_id = c.curation_id
                    AND d.article_parse_run_id = c.article_parse_run_id
                    AND d.article_post_ordinal = c.article_post_ordinal
                    AND d.candidate_ordinal = c.candidate_ordinal
                    AND d.revision = (
                        SELECT MAX(d2.revision) FROM manual_match_decisions AS d2
                        WHERE d2.curation_id = c.curation_id
                          AND d2.article_parse_run_id = c.article_parse_run_id
                          AND d2.article_post_ordinal = c.article_post_ordinal
                          AND d2.candidate_ordinal = c.candidate_ordinal
                          """
                + manual_revision_clause
                + """    )
                   WHERE c.curation_id = ? AND c.article_parse_run_id = ?
                     AND c.article_post_ordinal = ?
                   ORDER BY c.candidate_ordinal""",
                parameters,
            ).fetchall()
        if not rows:
            return ManualMatchResolution(
                curation_id,
                article_parse_run_id,
                article_post_ordinal,
                "unmatched",
                None,
                "listing_has_no_candidates",
                0,
                0,
            )
        if any(str(row["decision"] or "") == "hold" for row in rows):
            return ManualMatchResolution(
                curation_id,
                article_parse_run_id,
                article_post_ordinal,
                "held",
                None,
                "active_manual_hold",
                len(rows),
                sum(1 for row in rows if row["mechanical_status"] == "matched"),
            )
        matched = [
            row
            for row in rows
            if str(row["mechanical_status"]) == "matched"
            and str(row["decision"] or "") != "reject"
        ]
        adopted = {
            str(row["subject_key"])
            for row in rows
            if str(row["decision"] or "") == "adopt"
        }
        if len(matched) == 1:
            subject_key = str(matched[0]["subject_key"])
            if adopted and subject_key not in adopted:
                state = "held"
                selected = None
                reason = "adopted_candidate_is_not_the_unique_clean_match"
            else:
                state = "linked"
                selected = subject_key
                reason = "unique_clean_match_after_manual_decisions"
        elif len(matched) > 1:
            state = "held"
            selected = None
            reason = "multiple_clean_matches_remain"
        elif rows and all(str(row["decision"] or "") == "reject" for row in rows):
            state = "unmatched"
            selected = None
            reason = "all_candidates_rejected"
        else:
            state = "held"
            selected = None
            reason = "no_unique_clean_match"
        return ManualMatchResolution(
            curation_id,
            article_parse_run_id,
            article_post_ordinal,
            cast(ManualMatchState, state),
            selected,
            reason,
            len(rows),
            len(matched),
        )

    def list_manual_decisions(
        self,
        curation_id: str,
        article_parse_run_id: str,
        article_post_ordinal: int,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[ManualMatchDecisionRecord, ...]:
        validate_page(limit, offset)
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """SELECT * FROM manual_match_decisions
                   WHERE curation_id = ? AND article_parse_run_id = ?
                     AND article_post_ordinal = ?
                   ORDER BY candidate_ordinal, revision LIMIT ? OFFSET ?""",
                (
                    curation_id,
                    article_parse_run_id,
                    article_post_ordinal,
                    limit,
                    offset,
                ),
            ).fetchall()
        return tuple(
            ManualMatchDecisionRecord(
                str(row["curation_id"]),
                str(row["article_parse_run_id"]),
                int(row["article_post_ordinal"]),
                int(row["candidate_ordinal"]),
                str(row["subject_key"]),
                cast(ManualMatchDecisionValue, str(row["decision"])),
                int(row["revision"]),
                int(row["batch_revision"]),
                str(row["reason"]),
                _evidence_refs(str(row["evidence_json"])),
                str(row["actor_label"]),
                str(row["created_at"]),
            )
            for row in rows
        )

    def get_snapshot(
        self, snapshot_id: int, *, reused: bool = False
    ) -> CurationSnapshot:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM curation_snapshots WHERE snapshot_id = ?",
                (snapshot_id,),
            ).fetchone()
            if row is None:
                raise CurationRecordNotFoundError("curation snapshot was not found")
            items = connection.execute(
                """SELECT * FROM curation_snapshot_items
                   WHERE snapshot_id = ? ORDER BY ordinal""",
                (snapshot_id,),
            ).fetchall()
        counts_json = _json_object(str(row["counts_json"]))
        counts = CurationCounts(
            cast(int, counts_json["adopt"]),
            cast(int, counts_json["exclude"]),
            cast(int, counts_json["hold"]),
            cast(int, counts_json["undecided"]),
        )
        snapshot_items = tuple(
            CurationSnapshotItem(
                int(item["ordinal"]),
                str(item["subject_key"]),
                int(item["decision_revision"]),
                str(item["decision_reason"]),
                _evidence_refs(str(item["decision_evidence_json"])),
                _evidence_refs(str(item["observations_json"])),
                _optional_int(item["semantic_task_id"]),
                _optional_int(item["semantic_result_id"]),
                _optional_int(item["semantic_result_revision"]),
                None
                if item["semantic_result_fingerprint"] is None
                else str(item["semantic_result_fingerprint"]),
            )
            for item in items
        )
        run = self.get_receipt(str(row["curation_id"]))
        return CurationSnapshot(
            int(row["snapshot_id"]),
            str(row["curation_id"]),
            run.classification_run_id,
            run.classification_status,
            run.article_coverage,
            int(row["curation_revision"]),
            str(row["fingerprint"]),
            bool(row["complete"]),
            counts,
            snapshot_items,
            str(row["created_at"]),
            reused,
        )


def _candidate_row(
    connection: sqlite3.Connection, curation_id: str, subject_key: str
) -> sqlite3.Row | None:
    row = connection.execute(
        """SELECT c.*, d.revision AS decision_revision, d.decision,
                  d.reason AS decision_reason,
                  d.evidence_json AS decision_evidence_json,
                  d.actor_label AS decision_actor
           FROM curation_candidates AS c
           LEFT JOIN curation_decisions AS d
             ON d.curation_id = c.curation_id AND d.subject_key = c.subject_key
            AND d.revision = (
                SELECT MAX(d2.revision) FROM curation_decisions AS d2
                WHERE d2.curation_id = c.curation_id AND d2.subject_key = c.subject_key
            )
           WHERE c.curation_id = ? AND c.subject_key = ?""",
        (curation_id, subject_key),
    ).fetchone()
    return cast(sqlite3.Row | None, row)


def _candidate_from_row(row: sqlite3.Row) -> CurationCandidate:
    decision = (
        "undecided"
        if row["decision"] is None
        else cast(CurationDecision, str(row["decision"]))
    )
    return CurationCandidate(
        str(row["curation_id"]),
        str(row["subject_key"]),
        str(row["actor_status"]),
        str(row["actor_reason"]),
        str(row["listing_status"]),
        str(row["listing_reason"]),
        cast(CurationProposal, str(row["proposal"])),
        str(row["proposal_reason"]),
        None
        if row["semantic_work_belonging"] is None
        else str(row["semantic_work_belonging"]),
        None if row["semantic_post_kind"] is None else str(row["semantic_post_kind"]),
        _optional_int(row["semantic_task_id"]),
        _optional_int(row["semantic_result_id"]),
        _optional_int(row["semantic_result_revision"]),
        None
        if row["semantic_result_fingerprint"] is None
        else str(row["semantic_result_fingerprint"]),
        None
        if row["semantic_work_reason"] is None
        else str(row["semantic_work_reason"]),
        None
        if row["semantic_kind_reason"] is None
        else str(row["semantic_kind_reason"]),
        None
        if row["semantic_hold_reason"] is None
        else str(row["semantic_hold_reason"]),
        _evidence_refs(str(row["semantic_evidence_json"])),
        _evidence_refs(str(row["observations_json"])),
        decision,
        _optional_int(row["decision_revision"]),
        None if row["decision_reason"] is None else str(row["decision_reason"]),
        _evidence_refs(str(row["decision_evidence_json"]))
        if row["decision_evidence_json"] is not None
        else (),
        None if row["decision_actor"] is None else str(row["decision_actor"]),
    )


def _current_counts(connection: sqlite3.Connection, curation_id: str) -> CurationCounts:
    counts = {"adopt": 0, "exclude": 0, "hold": 0, "undecided": 0}
    rows = connection.execute(
        """SELECT c.subject_key, d.decision
           FROM curation_candidates AS c
           LEFT JOIN curation_decisions AS d
             ON d.curation_id = c.curation_id AND d.subject_key = c.subject_key
            AND d.revision = (
                SELECT MAX(d2.revision) FROM curation_decisions AS d2
                WHERE d2.curation_id = c.curation_id AND d2.subject_key = c.subject_key
            )
           WHERE c.curation_id = ?""",
        (curation_id,),
    ).fetchall()
    for row in rows:
        decision = str(row["decision"] or "undecided")
        counts[decision] += 1
    return CurationCounts(**counts)


def _max_revision(connection: sqlite3.Connection, table: str, curation_id: str) -> int:
    if table not in {"curation_revisions", "manual_match_revisions"}:
        raise ValueError("unsupported revision table")
    row = connection.execute(
        f"SELECT COALESCE(MAX(revision), 0) FROM {table} WHERE curation_id = ?",
        (curation_id,),
    ).fetchone()
    return 0 if row is None else int(row[0])


def _evidence_refs(value: str) -> tuple[CurationEvidenceRef, ...]:
    decoded = _json_value(value)
    if not isinstance(decoded, list):
        raise CurationStoreSchemaError("stored evidence references are invalid")
    refs: list[CurationEvidenceRef] = []
    for item in decoded:
        if not isinstance(item, dict):
            raise CurationStoreSchemaError("stored evidence reference is invalid")
        refs.append(
            CurationEvidenceRef(str(item["parse_run_id"]), int(item["post_ordinal"]))
        )
    return tuple(refs)


def _json_value(value: str) -> object:
    try:
        return json.loads(value)
    except json.JSONDecodeError as error:
        raise CurationStoreSchemaError("stored curation JSON is invalid") from error


def _json_object(value: str) -> dict[str, object]:
    decoded = _json_value(value)
    if not isinstance(decoded, dict):
        raise CurationStoreSchemaError("stored curation JSON object is invalid")
    return cast(dict[str, object], decoded)


def _optional_int(value: object) -> int | None:
    return None if value is None else cast(int, value)
