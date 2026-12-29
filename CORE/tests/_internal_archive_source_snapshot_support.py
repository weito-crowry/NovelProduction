"""Fixture builders for the Phase 4 source snapshot tests."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path

from _internal_archive_classification_support import post
from _internal_archive_episode_restore_support import (
    create_restore_fixture,
    plan_for,
)

from novel_core._internal_archive_episode_restore_models import (
    EpisodeRestoreRevisionRecord,
)
from novel_core.config import DatabaseConfig
from novel_core.database import open_database
from novel_core.integrated_project_registry import IntegratedProjectRegistry
from novel_core.internal_archive_episode_restore import (
    InternalArchiveEpisodeRestoreService,
)
from novel_core.internal_archive_source_snapshot import (
    InternalArchiveSourceSnapshotService,
)
from novel_core.services.draft_service import DraftService
from novel_core.services.narrative_service import NarrativeService

MIGRATION_DIR = Path(__file__).resolve().parents[1] / "migrations"
NOVEL_SLUG = "novel-a"


class RegistryBoundRestoreReader:
    """Bind an Archive test restore to the stable Registry workspace identity."""

    def __init__(
        self, service: InternalArchiveEpisodeRestoreService, workspace_id: str
    ) -> None:
        self._service = service
        self.workspace_id = workspace_id
        self.record_override: EpisodeRestoreRevisionRecord | None = None

    def get_revision(
        self, restore_id: str, revision: int
    ) -> EpisodeRestoreRevisionRecord:
        if self.record_override is not None:
            return self.record_override
        return replace(
            self._service.get_revision(restore_id, revision),
            workspace_id=self.workspace_id,
        )


@dataclass(slots=True)
class SourceSnapshotFixture:
    connection: sqlite3.Connection
    service: InternalArchiveSourceSnapshotService
    registry: IntegratedProjectRegistry
    reader: RegistryBoundRestoreReader
    archive_service: InternalArchiveEpisodeRestoreService
    archive_root: Path
    archive_database: Path
    integrated_project_id: str
    episode_id: int
    draft_service: DraftService
    initial_draft_id: int
    restore_id: str
    restore_revision: int

    def close(self) -> None:
        self.connection.close()


def create_source_snapshot_fixture(tmp_path: Path) -> SourceSnapshotFixture:
    archive_fixture = create_restore_fixture(
        tmp_path / "archive",
        posts=(post(1, 101, "  archived body\t\n原文  ", trip="◆source"),),
    )
    archive_service = InternalArchiveEpisodeRestoreService.initialize(
        archive_fixture.root
    )
    restore_receipt = archive_service.restore(
        plan_for(archive_fixture, titles=("episode source",))
    )
    registry = IntegratedProjectRegistry(tmp_path / "registry-data")
    registry.initialize()
    archive_workspace = registry.register_workspace(archive_fixture.root)
    project = registry.register_project(
        archive_workspace_id=archive_workspace.workspace_id,
        archive_project_uuid=archive_fixture.project_uuid,
        novel_slug=NOVEL_SLUG,
    )
    reader = RegistryBoundRestoreReader(archive_service, archive_workspace.workspace_id)

    connection = open_database(
        DatabaseConfig(db_path=tmp_path / "story.db", migration_dir=MIGRATION_DIR)
    )
    connection.execute(
        "INSERT INTO works (slug, working_title) VALUES (?, ?)",
        ("main", "Snapshot fixture"),
    )
    connection.commit()
    narrative = NarrativeService(connection)
    chapter = narrative.create_chapter("Chapter")
    episode = narrative.create_episode(chapter.id, "Episode")
    draft_service = DraftService(connection)
    initial_draft = draft_service.save_draft(episode.id, plain_text="existing draft")
    service = InternalArchiveSourceSnapshotService(connection, registry)
    return SourceSnapshotFixture(
        connection,
        service,
        registry,
        reader,
        archive_service,
        archive_fixture.root,
        archive_fixture.root / "post-episode-restores.sqlite3",
        project.integrated_project_id,
        episode.id,
        draft_service,
        initial_draft.id,
        restore_receipt.restore_id,
        restore_receipt.revision,
    )


def changed_restore_revision(
    record: EpisodeRestoreRevisionRecord,
) -> EpisodeRestoreRevisionRecord:
    documents = json.loads(record.documents_json)
    body = "updated source body"
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    item = documents[0]["main_items"][0]
    item["body"].update(
        {
            "source_sha256": digest,
            "effective_text": body,
            "effective_sha256": digest,
        }
    )
    item["body"]["segments"][0].update(
        {
            "source_sha256": digest,
            "effective_text": body,
            "effective_sha256": digest,
            "end_cp": len(body),
            "effective_end_cp": len(body),
        }
    )
    return replace(
        record,
        restore_id="restore-v2",
        revision=1,
        input_fingerprint=hashlib.sha256(b"restore-v2").hexdigest(),
        snapshot_id=record.snapshot_id + 1,
        snapshot_fingerprint=hashlib.sha256(b"curation-v2").hexdigest(),
        curation_revision=record.curation_revision + 1,
        documents_json=_with_revision(documents, record.curation_revision + 1),
    )


def _with_revision(documents: list[dict[str, object]], revision: int) -> str:
    documents[0]["revision"] = revision
    return json.dumps(documents, ensure_ascii=False)
