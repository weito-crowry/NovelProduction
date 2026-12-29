"""Versioned SQLite persistence for immutable episode restore revisions."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from novel_core._internal_archive_episode_restore_models import (
    EpisodeRestoreReceipt,
    EpisodeRestoreRevisionRecord,
    EpisodeRestoreStoreNotInitializedError,
    EpisodeRestoreStoreOwnershipError,
    EpisodeRestoreStoreSchemaError,
)
from novel_core._internal_archive_episode_restore_schema import (
    create_schema,
    validate_schema,
)

_DATABASE_NAME = "post-episode-restores.sqlite3"


class InternalArchiveEpisodeRestoreStore:
    """Persist complete restore inputs and v1 documents in one immutable row."""

    def __init__(self, workspace_root: Path, workspace_id: str) -> None:
        self.root = workspace_root
        self.database_path = workspace_root / _DATABASE_NAME
        self.workspace_id = workspace_id

    @classmethod
    def initialize(
        cls, workspace_root: Path, workspace_id: str
    ) -> InternalArchiveEpisodeRestoreStore:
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
    ) -> InternalArchiveEpisodeRestoreStore:
        try:
            root = Path(workspace_root).expanduser().resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise EpisodeRestoreStoreNotInitializedError(
                "the internal Archive workspace was not found"
            ) from error
        database_path = root / _DATABASE_NAME
        if not database_path.is_file() or database_path.is_symlink():
            raise EpisodeRestoreStoreNotInitializedError(
                "the episode restore store was not explicitly initialized"
            )
        store = cls(root, workspace_id)
        try:
            with closing(store._connect(readonly=True)) as connection:
                row = connection.execute(
                    "SELECT workspace_id FROM episode_restore_workspace_metadata "
                    "WHERE singleton = 1"
                ).fetchone()
                if row is None or str(row["workspace_id"]) != workspace_id:
                    raise EpisodeRestoreStoreOwnershipError(
                        "the episode restore store belongs to another workspace"
                    )
                validate_schema(connection, workspace_id)
        except EpisodeRestoreStoreOwnershipError, EpisodeRestoreStoreSchemaError:
            raise
        except sqlite3.DatabaseError as error:
            raise EpisodeRestoreStoreSchemaError(
                "the episode restore database could not be opened"
            ) from error
        return store

    def save_revision(
        self,
        *,
        restore_id: str,
        input_fingerprint: str,
        project_uuid: str,
        curation_id: str,
        snapshot_id: int,
        snapshot_fingerprint: str,
        curation_revision: int,
        manual_match_revision: int,
        configuration_json: str,
        documents_json: str,
    ) -> EpisodeRestoreReceipt:
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """SELECT * FROM episode_restore_revisions
                   WHERE input_fingerprint = ?""",
                (input_fingerprint,),
            ).fetchone()
            if existing is not None:
                if (
                    str(existing["restore_id"]) != restore_id
                    or str(existing["workspace_id"]) != self.workspace_id
                    or str(existing["project_uuid"]) != project_uuid
                    or str(existing["curation_id"]) != curation_id
                    or int(existing["snapshot_id"]) != snapshot_id
                ):
                    connection.rollback()
                    raise EpisodeRestoreStoreSchemaError(
                        "restore fingerprint is already owned by another scope"
                    )
                revision = int(existing["revision"])
                connection.commit()
                return EpisodeRestoreReceipt(
                    restore_id,
                    revision,
                    input_fingerprint,
                    self.workspace_id,
                    project_uuid,
                    curation_id,
                    snapshot_id,
                    int(existing["curation_revision"]),
                    int(existing["manual_match_revision"]),
                    True,
                )

            row = connection.execute(
                """SELECT COALESCE(MAX(revision), 0) + 1
                   FROM episode_restore_revisions WHERE restore_id = ?""",
                (restore_id,),
            ).fetchone()
            revision = int(row[0])
            connection.execute(
                """INSERT INTO episode_restore_revisions (
                       restore_id, revision, input_fingerprint, workspace_id,
                       project_uuid, curation_id, snapshot_id,
                       snapshot_fingerprint, curation_revision,
                       manual_match_revision, configuration_json, documents_json,
                       created_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    restore_id,
                    revision,
                    input_fingerprint,
                    self.workspace_id,
                    project_uuid,
                    curation_id,
                    snapshot_id,
                    snapshot_fingerprint,
                    curation_revision,
                    manual_match_revision,
                    configuration_json,
                    documents_json,
                    datetime.now(UTC).isoformat(timespec="seconds"),
                ),
            )
            connection.commit()
        return EpisodeRestoreReceipt(
            restore_id,
            revision,
            input_fingerprint,
            self.workspace_id,
            project_uuid,
            curation_id,
            snapshot_id,
            curation_revision,
            manual_match_revision,
            False,
        )

    def get_revision(
        self, restore_id: str, revision: int
    ) -> EpisodeRestoreRevisionRecord:
        with closing(self._connect(readonly=True)) as connection:
            row = connection.execute(
                """SELECT * FROM episode_restore_revisions
                   WHERE restore_id = ? AND revision = ?""",
                (restore_id, revision),
            ).fetchone()
        if row is None:
            raise EpisodeRestoreStoreSchemaError(
                "episode restore revision was not found"
            )
        if str(row["workspace_id"]) != self.workspace_id:
            raise EpisodeRestoreStoreOwnershipError(
                "episode restore revision belongs to another workspace"
            )
        return EpisodeRestoreRevisionRecord(
            str(row["restore_id"]),
            int(row["revision"]),
            str(row["input_fingerprint"]),
            str(row["workspace_id"]),
            str(row["project_uuid"]),
            str(row["curation_id"]),
            int(row["snapshot_id"]),
            str(row["snapshot_fingerprint"]),
            int(row["curation_revision"]),
            int(row["manual_match_revision"]),
            str(row["configuration_json"]),
            str(row["documents_json"]),
            str(row["created_at"]),
        )

    def count_revisions(self, restore_id: str) -> int:
        with closing(self._connect(readonly=True)) as connection:
            row = connection.execute(
                "SELECT COUNT(*) FROM episode_restore_revisions WHERE restore_id = ?",
                (restore_id,),
            ).fetchone()
        return 0 if row is None else int(row[0])

    def _connect(self, *, readonly: bool = False) -> sqlite3.Connection:
        mode = "ro" if readonly else "rw"
        connection = sqlite3.connect(
            f"{self.database_path.as_uri()}?mode={mode}", uri=True, timeout=5.0
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        if readonly:
            connection.execute("PRAGMA query_only = ON")
        return connection
