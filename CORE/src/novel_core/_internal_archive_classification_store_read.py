"""Readback helpers for immutable internal Archive classification snapshots."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from typing import Literal, cast

from novel_core._internal_archive_classification_models import (
    ActorStatus,
    ArticleCoverage,
    AuthorIdentityRecord,
    CandidateObservation,
    CapAlias,
    ClassificationObservationRef,
    ClassificationPostSnapshot,
    ClassificationRunRecord,
    ClassificationRunStatus,
    ClassificationStoreSchemaError,
    ListingCandidateRef,
    ListingOccurrenceSnapshot,
    ListingStatus,
    MatchCandidateSnapshot,
    MatchItemSnapshot,
    MatchRunRecord,
    MatchRunStatus,
    MatchStatus,
)


class _ClassificationStoreReader:
    def _connect(self) -> sqlite3.Connection:
        raise NotImplementedError

    def get_author_identity(
        self, identity_id: str, project_uuid: str
    ) -> AuthorIdentityRecord | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                """SELECT * FROM author_identities
                   WHERE identity_id = ? AND project_uuid = ?""",
                (identity_id, project_uuid),
            ).fetchone()
        if row is None:
            return None
        value = _read_json_object(str(row["config_json"]))
        cap_aliases = tuple(
            _cap_alias(item) for item in cast(list[object], value["cap_aliases"])
        )
        return AuthorIdentityRecord(
            str(row["identity_id"]),
            str(row["project_uuid"]),
            str(value["label"]),
            cast(Literal["user", "agent"], str(value["configured_by"])),
            str(value["evidence"]),
            tuple(cast(list[str], value["trip_aliases"])),
            cap_aliases,
            str(row["config_fingerprint"]),
            str(row["created_at"]),
        )

    def list_author_identities(
        self, project_uuid: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[int, tuple[AuthorIdentityRecord, ...]]:
        _validate_page(limit, offset)
        with closing(self._connect()) as connection:
            total_row = connection.execute(
                "SELECT COUNT(*) FROM author_identities WHERE project_uuid = ?",
                (project_uuid,),
            ).fetchone()
            rows = connection.execute(
                """SELECT identity_id FROM author_identities
                   WHERE project_uuid = ? ORDER BY created_at, identity_id
                   LIMIT ? OFFSET ?""",
                (project_uuid, limit, offset),
            ).fetchall()
        items = tuple(
            item
            for row in rows
            if (item := self.get_author_identity(str(row["identity_id"]), project_uuid))
            is not None
        )
        return (0 if total_row is None else int(total_row[0]), items)

    def list_match_runs(
        self, project_uuid: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[int, tuple[MatchRunRecord, ...]]:
        _validate_page(limit, offset)
        with closing(self._connect()) as connection:
            total_row = connection.execute(
                "SELECT COUNT(*) FROM matching_runs WHERE project_uuid = ?",
                (project_uuid,),
            ).fetchone()
            rows = connection.execute(
                """SELECT run_id FROM matching_runs WHERE project_uuid = ?
                   ORDER BY created_at DESC, run_id LIMIT ? OFFSET ?""",
                (project_uuid, limit, offset),
            ).fetchall()
            items = tuple(
                self._read_match_run(connection, str(row["run_id"]), False)
                for row in rows
            )
        return (0 if total_row is None else int(total_row[0]), items)

    def list_classification_runs(
        self, project_uuid: str, *, limit: int = 100, offset: int = 0
    ) -> tuple[int, tuple[ClassificationRunRecord, ...]]:
        _validate_page(limit, offset)
        with closing(self._connect()) as connection:
            total_row = connection.execute(
                "SELECT COUNT(*) FROM classification_runs WHERE project_uuid = ?",
                (project_uuid,),
            ).fetchone()
            rows = connection.execute(
                """SELECT run_id FROM classification_runs WHERE project_uuid = ?
                   ORDER BY created_at DESC, run_id LIMIT ? OFFSET ?""",
                (project_uuid, limit, offset),
            ).fetchall()
            items = tuple(
                self._read_classification_run(connection, str(row["run_id"]), False)
                for row in rows
            )
        return (0 if total_row is None else int(total_row[0]), items)

    def _read_match_run(
        self, connection: sqlite3.Connection, run_id: str, reused: bool
    ) -> MatchRunRecord:
        row = connection.execute(
            "SELECT * FROM matching_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if row is None:
            raise ClassificationStoreSchemaError("matching run disappeared")
        thread_ids = tuple(
            str(item[0])
            for item in connection.execute(
                """SELECT parse_run_id FROM matching_run_thread_inputs
                   WHERE run_id = ? ORDER BY parse_run_id""",
                (run_id,),
            ).fetchall()
        )
        article_ids = tuple(
            str(item[0])
            for item in connection.execute(
                """SELECT parse_run_id FROM matching_run_article_inputs
                   WHERE run_id = ? ORDER BY parse_run_id""",
                (run_id,),
            ).fetchall()
        )
        items: list[MatchItemSnapshot] = []
        rows = connection.execute(
            """SELECT * FROM matching_items WHERE run_id = ?
               ORDER BY article_parse_run_id, article_post_ordinal""",
            (run_id,),
        ).fetchall()
        for item in rows:
            candidates = connection.execute(
                """SELECT * FROM matching_candidates
                   WHERE run_id = ? AND article_parse_run_id = ?
                     AND article_post_ordinal = ?
                   ORDER BY candidate_ordinal""",
                (run_id, item["article_parse_run_id"], item["article_post_ordinal"]),
            ).fetchall()
            items.append(
                MatchItemSnapshot(
                    str(item["article_parse_run_id"]),
                    int(item["article_post_ordinal"]),
                    cast(MatchStatus, str(item["mechanical_status"])),
                    str(item["reason"]),
                    _read_json_object(str(item["evidence_json"])),
                    tuple(_match_candidate(candidate) for candidate in candidates),
                )
            )
        return MatchRunRecord(
            str(row["run_id"]),
            str(row["workspace_id"]),
            str(row["project_uuid"]),
            str(row["input_fingerprint"]),
            str(row["rules_version"]),
            cast(MatchRunStatus, str(row["status"])),
            _read_json_object(str(row["summary_json"])),
            thread_ids,
            article_ids,
            tuple(items),
            str(row["created_at"]),
            reused,
        )

    def _read_classification_run(
        self, connection: sqlite3.Connection, run_id: str, reused: bool
    ) -> ClassificationRunRecord:
        row = connection.execute(
            "SELECT * FROM classification_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if row is None:
            raise ClassificationStoreSchemaError("classification run disappeared")
        post_rows = connection.execute(
            """SELECT * FROM classification_posts WHERE run_id = ?
               ORDER BY subject_key""",
            (run_id,),
        ).fetchall()
        posts: list[ClassificationPostSnapshot] = []
        for item in post_rows:
            observations = connection.execute(
                """SELECT * FROM classification_post_observations
                   WHERE run_id = ? AND subject_key = ?
                   ORDER BY parse_run_id, post_ordinal""",
                (run_id, item["subject_key"]),
            ).fetchall()
            thread_identity = _read_thread_identity(item["thread_identity_json"])
            posts.append(
                ClassificationPostSnapshot(
                    str(item["subject_key"]),
                    thread_identity,
                    None
                    if item["original_number"] is None
                    else int(item["original_number"]),
                    str(item["selected_parse_run_id"]),
                    int(item["selected_post_ordinal"]),
                    cast(ActorStatus, str(item["actor_status"])),
                    str(item["actor_reason"]),
                    cast(ListingStatus, str(item["listing_status"])),
                    str(item["listing_reason"]),
                    cast(Literal["unknown"], str(item["work_belonging"])),
                    cast(Literal["unknown"], str(item["post_kind"])),
                    cast(Literal["pending"], str(item["acceptance"])),
                    None if item["hold_reason"] is None else str(item["hold_reason"]),
                    tuple(
                        ClassificationObservationRef(
                            str(observation["parse_run_id"]),
                            int(observation["post_ordinal"]),
                            cast(
                                Literal["selected", "alternate", "conflicting"],
                                str(observation["role"]),
                            ),
                            str(observation["reason"]),
                        )
                        for observation in observations
                    ),
                )
            )
        listing_rows = connection.execute(
            """SELECT * FROM classification_listings WHERE run_id = ?
               ORDER BY article_parse_run_id, article_post_ordinal""",
            (run_id,),
        ).fetchall()
        listings: list[ListingOccurrenceSnapshot] = []
        for item in listing_rows:
            candidates = connection.execute(
                """SELECT * FROM classification_listing_candidates
                   WHERE run_id = ? AND article_parse_run_id = ?
                     AND article_post_ordinal = ?
                   ORDER BY candidate_ordinal""",
                (run_id, item["article_parse_run_id"], item["article_post_ordinal"]),
            ).fetchall()
            listings.append(
                ListingOccurrenceSnapshot(
                    str(item["article_parse_run_id"]),
                    int(item["article_post_ordinal"]),
                    cast(Literal["linked", "held"], str(item["resolution"])),
                    str(item["reason"]),
                    None if item["subject_key"] is None else str(item["subject_key"]),
                    None
                    if item["selected_candidate_ordinal"] is None
                    else int(item["selected_candidate_ordinal"]),
                    tuple(
                        ListingCandidateRef(
                            int(candidate["candidate_ordinal"]),
                            str(candidate["subject_key"]),
                            cast(MatchStatus, str(candidate["mechanical_status"])),
                        )
                        for candidate in candidates
                    ),
                )
            )
        return ClassificationRunRecord(
            str(row["run_id"]),
            str(row["workspace_id"]),
            str(row["project_uuid"]),
            str(row["matching_run_id"]),
            str(row["author_identity_id"]),
            str(row["input_fingerprint"]),
            str(row["rules_version"]),
            cast(ArticleCoverage, str(row["article_coverage"])),
            cast(ClassificationRunStatus, str(row["status"])),
            _read_json_object(str(row["summary_json"])),
            tuple(posts),
            tuple(listings),
            str(row["created_at"]),
            reused,
        )


def _match_candidate(row: sqlite3.Row) -> MatchCandidateSnapshot:
    observations = tuple(
        CandidateObservation(
            str(item["parse_run_id"]),
            int(cast(int, item["post_ordinal"])),
            cast(dict[str, object], item["evidence"]),
        )
        for item in _read_json_object_array(str(row["observations_json"]))
    )
    return MatchCandidateSnapshot(
        int(row["candidate_ordinal"]),
        str(row["subject_key"]),
        str(row["thread_parse_run_id"]),
        int(row["thread_post_ordinal"]),
        cast(MatchStatus, str(row["mechanical_status"])),
        _read_json_object(str(row["evidence_json"])),
        observations,
    )


def _cap_alias(value: object) -> CapAlias:
    if not isinstance(value, list) or len(value) != 4:
        raise ClassificationStoreSchemaError("stored cap alias is invalid")
    return CapAlias(str(value[0]), str(value[1]), str(value[2]), str(value[3]))


def _validate_page(limit: int, offset: int) -> None:
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    if (
        not isinstance(offset, int)
        or isinstance(offset, bool)
        or not 0 <= offset <= 1_000_000
    ):
        raise ValueError("offset must be between 0 and 1000000")


def _read_json(value: str) -> object:
    try:
        return json.loads(value)
    except json.JSONDecodeError as error:
        raise ClassificationStoreSchemaError(
            "stored classification JSON is invalid"
        ) from error


def _read_json_object(value: str) -> dict[str, object]:
    result = _read_json(value)
    if not isinstance(result, dict):
        raise ClassificationStoreSchemaError("stored classification object is invalid")
    return cast(dict[str, object], result)


def _read_json_object_array(value: str) -> list[dict[str, object]]:
    result = _read_json(value)
    if not isinstance(result, list) or any(
        not isinstance(item, dict) for item in result
    ):
        raise ClassificationStoreSchemaError("stored classification array is invalid")
    return cast(list[dict[str, object]], result)


def _read_thread_identity(value: object) -> tuple[str, str, str] | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ClassificationStoreSchemaError("stored thread identity is invalid")
    decoded = _read_json(value)
    if (
        not isinstance(decoded, list)
        or len(decoded) != 3
        or any(not isinstance(item, str) for item in decoded)
    ):
        raise ClassificationStoreSchemaError("stored thread identity is invalid")
    return cast(tuple[str, str, str], tuple(decoded))
