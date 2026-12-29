"""Novel-owned immutable source capture and explicit draft adoption tests."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest
from _internal_archive_classification_support import PROJECT_B
from _internal_archive_source_snapshot_support import (
    NOVEL_SLUG,
    changed_restore_revision,
    create_source_snapshot_fixture,
)

from novel_core._internal_archive_source_snapshot_models import (
    SourceSnapshotScopeError,
)
from novel_core.errors import VersionConflictError


def _capture(fixture, *, episode_id: int = 1):
    return fixture.service.capture(
        fixture.reader,
        integrated_project_id=fixture.integrated_project_id,
        novel_slug=NOVEL_SLUG,
        restore_id=fixture.restore_id,
        restore_revision=fixture.restore_revision,
        episode_id=episode_id,
    )


def test_snapshot_copies_complete_episode_content_hashes_and_provenance(
    tmp_path: Path,
) -> None:
    fixture = create_source_snapshot_fixture(tmp_path)
    try:
        before = _archive_database_hashes(fixture.archive_root)
        snapshot = _capture(fixture)
        after = _archive_database_hashes(fixture.archive_root)
        body = snapshot.content["main_items"][0]["body"]["effective_text"]  # type: ignore[index]

        assert body == "  archived body\t\n原文  "
        assert (
            snapshot.workspace_id
            == fixture.registry.find_by_novel(NOVEL_SLUG).archive_workspace_id
        )  # type: ignore[union-attr]
        assert snapshot.restore_id == fixture.restore_id
        assert snapshot.restore_revision == fixture.restore_revision
        assert snapshot.curation_snapshot_id >= 1
        assert len(snapshot.curation_snapshot_fingerprint) == 64
        assert snapshot.manual_match_revision == 0
        assert snapshot.locators["items"]
        assert len(snapshot.source_hash) == 64
        assert len(snapshot.effective_hash) == 64
        assert snapshot.completeness["complete"] is False
        assert before == after
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            fixture.connection.execute(
                "UPDATE archive_source_snapshots SET content_json = ? "
                "WHERE snapshot_id = ?",
                ("{}", snapshot.snapshot_id),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            fixture.connection.execute(
                "DELETE FROM archive_source_snapshots WHERE snapshot_id = ?",
                (snapshot.snapshot_id,),
            )
    finally:
        fixture.close()


def test_capture_is_idempotent_and_archive_can_be_missing_for_snapshot_reads(
    tmp_path: Path,
) -> None:
    fixture = create_source_snapshot_fixture(tmp_path)
    try:
        first = _capture(fixture)
        second = _capture(fixture)
        assert second.snapshot_id == first.snapshot_id
        assert second.fingerprint == first.fingerprint

        shutil.rmtree(fixture.archive_database.parent)
        restored = fixture.service.get_snapshot(
            first.snapshot_id,
            integrated_project_id=fixture.integrated_project_id,
        )
        assert restored.content == first.content
        assert restored.created_at == first.created_at
    finally:
        fixture.close()


def test_capture_rejects_registry_scope_mismatch_and_preserves_partial_state(
    tmp_path: Path,
) -> None:
    fixture = create_source_snapshot_fixture(tmp_path)
    try:
        with pytest.raises(SourceSnapshotScopeError, match="Novel project"):
            fixture.service.capture(
                fixture.reader,
                integrated_project_id=fixture.integrated_project_id,
                novel_slug="another-novel",
                restore_id=fixture.restore_id,
                restore_revision=fixture.restore_revision,
                episode_id=1,
            )
        original = fixture.reader.get_revision(
            fixture.restore_id, fixture.restore_revision
        )
        wrong_project = replace(original, project_uuid=PROJECT_B)
        fixture.reader.record_override = wrong_project
        with pytest.raises(SourceSnapshotScopeError, match="Archive project"):
            _capture(fixture)

        fixture.reader.record_override = replace(
            original,
            restore_id="partial-restore",
            input_fingerprint=hashlib.sha256(b"partial").hexdigest(),
            documents_json=_with_partial_completeness(original.documents_json),
        )
        partial = fixture.service.capture(
            fixture.reader,
            integrated_project_id=fixture.integrated_project_id,
            novel_slug=NOVEL_SLUG,
            restore_id="partial-restore",
            restore_revision=original.revision,
            episode_id=1,
        )
        assert partial.completeness["complete"] is False
        assert partial.content["completeness"]["complete"] is False  # type: ignore[index]
    finally:
        fixture.close()


def test_new_source_snapshot_does_not_change_existing_snapshot_or_draft(
    tmp_path: Path,
) -> None:
    fixture = create_source_snapshot_fixture(tmp_path)
    try:
        first = _capture(fixture)
        original_draft = fixture.draft_service.get_draft(fixture.episode_id)
        assert original_draft is not None
        original_html = original_draft.document.blocks[0].html

        fixture.reader.record_override = changed_restore_revision(
            fixture.reader.get_revision(fixture.restore_id, fixture.restore_revision)
        )
        second = fixture.service.capture(
            fixture.reader,
            integrated_project_id=fixture.integrated_project_id,
            novel_slug=NOVEL_SLUG,
            restore_id="restore-v2",
            restore_revision=1,
            episode_id=1,
        )
        adoption = fixture.service.adopt(
            second.snapshot_id,
            integrated_project_id=fixture.integrated_project_id,
            novel_slug=NOVEL_SLUG,
            episode_id=fixture.episode_id,
            expected_draft_id=fixture.initial_draft_id,
            expected_revision=1,
            reason="Explicitly select the updated source snapshot",
        )
        after_update = fixture.service.get_snapshot(
            first.snapshot_id,
            integrated_project_id=fixture.integrated_project_id,
        )
        current_draft = fixture.draft_service.get_draft(fixture.episode_id)

        assert second.snapshot_id != first.snapshot_id
        assert second.fingerprint != first.fingerprint
        assert adoption.snapshot_id == second.snapshot_id
        assert (
            second.content["main_items"][0]["body"]["effective_text"]
            == "updated source body"
        )  # type: ignore[index]
        assert after_update.content == first.content
        assert current_draft is not None
        assert current_draft.document.blocks[0].html == original_html
        assert current_draft.revision == original_draft.revision
    finally:
        fixture.close()


def test_adoption_preserves_draft_until_explicit_html_and_checks_revision(
    tmp_path: Path,
) -> None:
    fixture = create_source_snapshot_fixture(tmp_path)
    try:
        snapshot = _capture(fixture)
        original = fixture.draft_service.get_draft(fixture.episode_id)
        assert original is not None
        adoption = fixture.service.adopt(
            snapshot.snapshot_id,
            integrated_project_id=fixture.integrated_project_id,
            novel_slug=NOVEL_SLUG,
            episode_id=fixture.episode_id,
            expected_draft_id=original.id,
            expected_revision=original.revision,
            reason="Keep this source with the current draft",
        )
        unchanged = fixture.draft_service.get_draft(fixture.episode_id)
        assert unchanged is not None
        assert unchanged.id == original.id
        assert unchanged.revision == original.revision
        assert unchanged.document == original.document
        assert adoption.draft_id == original.id
        assert adoption.text_changed is False

        with pytest.raises(VersionConflictError, match="VERSION_CONFLICT"):
            fixture.service.adopt(
                snapshot.snapshot_id,
                integrated_project_id=fixture.integrated_project_id,
                novel_slug=NOVEL_SLUG,
                episode_id=fixture.episode_id,
                expected_draft_id=original.id + 1,
                expected_revision=original.revision,
                reason="stale adoption",
            )
        with pytest.raises(VersionConflictError, match="VERSION_CONFLICT"):
            fixture.service.adopt(
                snapshot.snapshot_id,
                integrated_project_id=fixture.integrated_project_id,
                novel_slug=NOVEL_SLUG,
                episode_id=fixture.episode_id,
                expected_draft_id=original.id,
                expected_revision=original.revision + 1,
                reason="stale revision",
            )

        edited = fixture.service.adopt(
            snapshot.snapshot_id,
            integrated_project_id=fixture.integrated_project_id,
            novel_slug=NOVEL_SLUG,
            episode_id=fixture.episode_id,
            expected_draft_id=original.id,
            expected_revision=original.revision,
            reason="Explicitly edit the draft from the selected source",
            html="<p>explicit replacement</p>",
        )
        latest = fixture.draft_service.get_draft(fixture.episode_id)
        history = fixture.draft_service.history(fixture.episode_id)

        assert edited.draft_revision == original.revision + 1
        assert edited.text_changed is True
        assert latest is not None
        assert "explicit replacement" in latest.document.blocks[0].html
        assert fixture.draft_service.get_draft(fixture.episode_id, 1) == original
        assert len(history) == 2
    finally:
        fixture.close()


def test_adoption_and_explicit_draft_revision_roll_back_together(
    tmp_path: Path,
) -> None:
    fixture = create_source_snapshot_fixture(tmp_path)
    try:
        snapshot = _capture(fixture)
        original = fixture.draft_service.get_draft(fixture.episode_id)
        assert original is not None
        fixture.connection.execute(
            """CREATE TRIGGER fail_source_adoption
               BEFORE INSERT ON archive_source_adoptions
               BEGIN SELECT RAISE(ABORT, 'adoption insert failed'); END"""
        )
        with pytest.raises(sqlite3.IntegrityError, match="adoption insert failed"):
            fixture.service.adopt(
                snapshot.snapshot_id,
                integrated_project_id=fixture.integrated_project_id,
                novel_slug=NOVEL_SLUG,
                episode_id=fixture.episode_id,
                expected_draft_id=original.id,
                expected_revision=original.revision,
                reason="Atomic explicit edit",
                html="<p>must roll back</p>",
            )

        latest = fixture.draft_service.get_draft(fixture.episode_id)
        adoption_count = fixture.connection.execute(
            "SELECT COUNT(*) FROM archive_source_adoptions"
        ).fetchone()[0]
        assert latest == original
        assert adoption_count == 0
    finally:
        fixture.close()


def _with_partial_completeness(documents_json: str) -> str:
    documents = json.loads(documents_json)
    documents[0]["completeness"]["complete"] = False
    documents[0]["completeness"]["snapshot_complete"] = False
    return json.dumps(documents, ensure_ascii=False)


def _archive_database_hashes(archive_root: Path) -> dict[str, str]:
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(archive_root.glob("*.sqlite3"))
    }
