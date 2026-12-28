"""Versioned, workspace-scoped storage for matching and classification snapshots."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from novel_core._internal_archive_classification_models import (
    ArticleCoverage,
    AuthorIdentityRecord,
    ClassificationPlan,
    ClassificationRunRecord,
    ClassificationStoreNotInitializedError,
    ClassificationStoreOwnershipError,
    ClassificationStoreSchemaError,
    MatchItemSnapshot,
    MatchPlan,
    MatchRunRecord,
)
from novel_core._internal_archive_classification_schema import (
    create_schema,
    validate_schema,
)
from novel_core._internal_archive_classification_store_read import (
    _ClassificationStoreReader,
)
from novel_core.internal_archive_post_parse_store import InternalArchivePostParseStore
from novel_core.internal_archive_source_store import InternalArchiveSourceStore

_DATABASE_NAME = "post-classification.sqlite3"


class InternalArchiveClassificationStore(_ClassificationStoreReader):
    """Store immutable matching and classification outputs beside C1 parse data."""

    def __init__(self, workspace_root: Path, workspace_id: str) -> None:
        self.root = workspace_root
        self.database_path = workspace_root / _DATABASE_NAME
        self.workspace_id = workspace_id

    @classmethod
    def initialize(cls, workspace_root: Path) -> InternalArchiveClassificationStore:
        """Explicitly initialize schema v1 in an existing C1 workspace."""
        source_store = InternalArchiveSourceStore.open(workspace_root)
        InternalArchivePostParseStore.open(workspace_root)
        root = source_store.root
        database_path = root / _DATABASE_NAME
        if database_path.exists() or database_path.is_symlink():
            return cls.open(root)

        created = False
        try:
            with database_path.open("xb"):
                created = True
            store = cls(root, source_store.workspace_id)
            with closing(store._connect()) as connection:
                connection.execute("BEGIN EXCLUSIVE")
                create_schema(connection, source_store.workspace_id)
                connection.commit()
        except BaseException:
            if created:
                database_path.unlink(missing_ok=True)
            raise
        return cls.open(root)

    @classmethod
    def open(cls, workspace_root: Path) -> InternalArchiveClassificationStore:
        """Open an initialized classification store without creating it."""
        source_store = InternalArchiveSourceStore.open(workspace_root)
        InternalArchivePostParseStore.open(workspace_root)
        root = source_store.root
        database_path = root / _DATABASE_NAME
        if not database_path.is_file() or database_path.is_symlink():
            raise ClassificationStoreNotInitializedError(
                "the internal Archive classification store was not initialized"
            )
        store = cls(root, source_store.workspace_id)
        try:
            with closing(store._connect()) as connection:
                row = connection.execute(
                    "SELECT workspace_id FROM classification_workspace_metadata "
                    "WHERE singleton = 1"
                ).fetchone()
                if row is None or str(row["workspace_id"]) != store.workspace_id:
                    raise ClassificationStoreOwnershipError(
                        "the classification store belongs to another workspace"
                    )
                validate_schema(connection)
        except ClassificationStoreOwnershipError, ClassificationStoreSchemaError:
            raise
        except sqlite3.DatabaseError as error:
            raise ClassificationStoreSchemaError(
                "the internal Archive classification database could not be opened"
            ) from error
        return store

    def save_author_identity(
        self, identity: AuthorIdentityRecord
    ) -> AuthorIdentityRecord:
        config_json = _json(
            {
                "label": identity.label,
                "configured_by": identity.configured_by,
                "evidence": identity.evidence,
                "trip_aliases": identity.trip_aliases,
                "cap_aliases": [
                    (
                        item.provider,
                        item.board_key,
                        item.exact_name,
                        item.evidence,
                    )
                    for item in identity.cap_aliases
                ],
            }
        )
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM author_identities WHERE identity_id = ?",
                (identity.identity_id,),
            ).fetchone()
            if row is not None:
                if (
                    str(row["project_uuid"]) != identity.project_uuid
                    or str(row["config_fingerprint"]) != identity.config_fingerprint
                    or str(row["config_json"]) != config_json
                ):
                    connection.rollback()
                    raise ClassificationStoreSchemaError(
                        "author identity fingerprint collided with "
                        "another configuration"
                    )
            else:
                connection.execute(
                    """INSERT INTO author_identities (
                           identity_id, project_uuid, config_fingerprint,
                           config_json, created_at
                       ) VALUES (?, ?, ?, ?, ?)""",
                    (
                        identity.identity_id,
                        identity.project_uuid,
                        identity.config_fingerprint,
                        config_json,
                        identity.created_at,
                    ),
                )
            connection.commit()
        stored = self.get_author_identity(identity.identity_id, identity.project_uuid)
        if stored is None:
            raise ClassificationStoreSchemaError(
                "saved author identity could not be read back"
            )
        return stored

    def save_match_run(
        self,
        *,
        run_id: str,
        project_uuid: str,
        rules_version: str,
        thread_parse_run_ids: tuple[str, ...],
        article_parse_run_ids: tuple[str, ...],
        plan: MatchPlan,
    ) -> MatchRunRecord:
        now = _now()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT * FROM matching_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if existing is not None:
                _assert_run_identity(
                    existing,
                    workspace_id=self.workspace_id,
                    project_uuid=project_uuid,
                    input_fingerprint=run_id,
                    rules_version=rules_version,
                )
                connection.commit()
                existing_record = self._read_match_run(connection, run_id, True)
                return existing_record
            try:
                connection.execute(
                    """INSERT INTO matching_runs (
                           run_id, workspace_id, project_uuid, input_fingerprint,
                           rules_version, status, summary_json, created_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        run_id,
                        self.workspace_id,
                        project_uuid,
                        run_id,
                        rules_version,
                        plan.status,
                        _json(plan.summary),
                        now,
                    ),
                )
                connection.executemany(
                    "INSERT INTO matching_run_thread_inputs VALUES (?, ?)",
                    ((run_id, item) for item in thread_parse_run_ids),
                )
                connection.executemany(
                    "INSERT INTO matching_run_article_inputs VALUES (?, ?)",
                    ((run_id, item) for item in article_parse_run_ids),
                )
                self._insert_match_items(connection, run_id, plan.items)
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        stored = self.get_match_run(run_id, project_uuid)
        if stored is None:
            raise ClassificationStoreSchemaError(
                "saved matching run could not be read back"
            )
        return stored

    def _insert_match_items(
        self,
        connection: sqlite3.Connection,
        run_id: str,
        items: tuple[MatchItemSnapshot, ...],
    ) -> None:
        for item in items:
            connection.execute(
                """INSERT INTO matching_items (
                       run_id, article_parse_run_id, article_post_ordinal,
                       mechanical_status, reason, evidence_json, candidate_count
                   ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    run_id,
                    item.article_parse_run_id,
                    item.article_post_ordinal,
                    item.mechanical_status,
                    item.reason,
                    _json(item.evidence),
                    len(item.candidates),
                ),
            )
            for candidate in item.candidates:
                connection.execute(
                    """INSERT INTO matching_candidates (
                           run_id, article_parse_run_id, article_post_ordinal,
                           candidate_ordinal, subject_key, thread_parse_run_id,
                           thread_post_ordinal, mechanical_status, evidence_json,
                           observations_json
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        run_id,
                        item.article_parse_run_id,
                        item.article_post_ordinal,
                        candidate.candidate_ordinal,
                        candidate.subject_key,
                        candidate.thread_parse_run_id,
                        candidate.thread_post_ordinal,
                        candidate.mechanical_status,
                        _json(candidate.evidence),
                        _json(
                            [
                                {
                                    "parse_run_id": observation.parse_run_id,
                                    "post_ordinal": observation.post_ordinal,
                                    "evidence": observation.evidence,
                                }
                                for observation in candidate.observations
                            ]
                        ),
                    ),
                )

    def get_match_run(self, run_id: str, project_uuid: str) -> MatchRunRecord | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                """SELECT * FROM matching_runs
                   WHERE run_id = ? AND project_uuid = ?""",
                (run_id, project_uuid),
            ).fetchone()
            return (
                None if row is None else self._read_match_run(connection, run_id, False)
            )

    def save_classification_run(
        self,
        *,
        run_id: str,
        project_uuid: str,
        matching_run_id: str,
        author_identity_id: str,
        rules_version: str,
        article_coverage: ArticleCoverage,
        plan: ClassificationPlan,
    ) -> ClassificationRunRecord:
        now = _now()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT * FROM classification_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if existing is not None:
                _assert_run_identity(
                    existing,
                    workspace_id=self.workspace_id,
                    project_uuid=project_uuid,
                    input_fingerprint=run_id,
                    rules_version=rules_version,
                )
                connection.commit()
                return self._read_classification_run(connection, run_id, True)
            try:
                connection.execute(
                    """INSERT INTO classification_runs (
                           run_id, workspace_id, project_uuid, matching_run_id,
                           author_identity_id, input_fingerprint, rules_version,
                           article_coverage, status, summary_json, created_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        run_id,
                        self.workspace_id,
                        project_uuid,
                        matching_run_id,
                        author_identity_id,
                        run_id,
                        rules_version,
                        article_coverage,
                        plan.status,
                        _json(plan.summary),
                        now,
                    ),
                )
                self._insert_classification_items(
                    connection, run_id, matching_run_id, plan
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        stored = self.get_classification_run(run_id, project_uuid)
        if stored is None:
            raise ClassificationStoreSchemaError(
                "saved classification run could not be read back"
            )
        return stored

    def _insert_classification_items(
        self,
        connection: sqlite3.Connection,
        run_id: str,
        matching_run_id: str,
        plan: ClassificationPlan,
    ) -> None:
        for post in plan.posts:
            connection.execute(
                """INSERT INTO classification_posts (
                       run_id, matching_run_id, subject_key, thread_identity_json,
                       original_number, selected_parse_run_id, selected_post_ordinal,
                       actor_status, actor_reason, listing_status, listing_reason,
                       work_belonging, post_kind, acceptance, hold_reason
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    run_id,
                    matching_run_id,
                    post.subject_key,
                    None
                    if post.thread_identity is None
                    else _json(post.thread_identity),
                    post.original_number,
                    post.selected_parse_run_id,
                    post.selected_post_ordinal,
                    post.actor_status,
                    post.actor_reason,
                    post.listing_status,
                    post.listing_reason,
                    post.work_belonging,
                    post.post_kind,
                    post.acceptance,
                    post.hold_reason,
                ),
            )
            connection.executemany(
                """INSERT INTO classification_post_observations (
                       run_id, matching_run_id, subject_key, parse_run_id,
                       post_ordinal, role, reason
                   ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    (
                        run_id,
                        matching_run_id,
                        post.subject_key,
                        item.parse_run_id,
                        item.post_ordinal,
                        item.role,
                        item.reason,
                    )
                    for item in post.observations
                ),
            )
        for listing in plan.listings:
            connection.execute(
                """INSERT INTO classification_listings (
                       run_id, matching_run_id, article_parse_run_id,
                       article_post_ordinal, resolution, reason, subject_key,
                       selected_candidate_ordinal
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    run_id,
                    matching_run_id,
                    listing.article_parse_run_id,
                    listing.article_post_ordinal,
                    listing.resolution,
                    listing.reason,
                    listing.subject_key,
                    listing.selected_candidate_ordinal,
                ),
            )
            connection.executemany(
                """INSERT INTO classification_listing_candidates (
                       run_id, matching_run_id, article_parse_run_id,
                       article_post_ordinal, candidate_ordinal, subject_key,
                       mechanical_status
                   ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    (
                        run_id,
                        matching_run_id,
                        listing.article_parse_run_id,
                        listing.article_post_ordinal,
                        item.candidate_ordinal,
                        item.subject_key,
                        item.mechanical_status,
                    )
                    for item in listing.candidates
                ),
            )

    def get_classification_run(
        self, run_id: str, project_uuid: str
    ) -> ClassificationRunRecord | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                """SELECT * FROM classification_runs
                   WHERE run_id = ? AND project_uuid = ?""",
                (run_id, project_uuid),
            ).fetchone()
            return (
                None
                if row is None
                else self._read_classification_run(connection, run_id, False)
            )

    def count_runs(self, kind: str) -> int:
        tables = {
            "matching": "matching_runs",
            "classification": "classification_runs",
        }
        table = tables.get(kind)
        if table is None:
            raise ValueError("kind must be matching or classification")
        with closing(self._connect()) as connection:
            row = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        return 0 if row is None else int(row[0])

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            f"{self.database_path.as_uri()}?mode=rw", uri=True, timeout=5.0
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection


def _assert_run_identity(
    row: sqlite3.Row,
    *,
    workspace_id: str,
    project_uuid: str,
    input_fingerprint: str,
    rules_version: str,
) -> None:
    if (
        str(row["workspace_id"]) != workspace_id
        or str(row["project_uuid"]) != project_uuid
        or str(row["input_fingerprint"]) != input_fingerprint
        or str(row["rules_version"]) != rules_version
    ):
        raise ClassificationStoreSchemaError("snapshot identity collision")


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
