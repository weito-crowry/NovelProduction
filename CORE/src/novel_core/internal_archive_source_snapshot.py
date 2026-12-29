"""Capture immutable Archive source and explicitly adopt it into Novel drafts."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

from novel_core._internal_archive_episode_restore_export import page_document
from novel_core._internal_archive_episode_restore_models import (
    EpisodeRestoreRevisionRecord,
)
from novel_core._internal_archive_source_snapshot_models import (
    EpisodeRestoreReader,
    SourceAdoption,
    SourceSnapshot,
    SourceSnapshotScopeError,
    SourceSnapshotValidationError,
)
from novel_core.errors import ValidationError, VersionConflictError
from novel_core.integrated_project_registry import (
    IntegratedProject,
    IntegratedProjectRegistry,
)
from novel_core.internal_archive_source_snapshot_store import (
    InternalArchiveSourceSnapshotStore,
)
from novel_core.repositories.draft_repository import DraftRepository
from novel_core.repositories.work_repository import WorkRepository
from novel_core.services.draft_service import DraftService


class InternalArchiveSourceSnapshotService:
    """Copy pinned source content into one Novel DB and record explicit adoption."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        registry: IntegratedProjectRegistry,
    ) -> None:
        self._connection = connection
        self._registry = registry
        self._store = InternalArchiveSourceSnapshotStore(connection)

    def capture(
        self,
        reader: EpisodeRestoreReader,
        *,
        integrated_project_id: str,
        novel_slug: str,
        restore_id: str,
        restore_revision: int,
        episode_id: int,
    ) -> SourceSnapshot:
        _positive_int(restore_revision, "restore_revision")
        _positive_int(episode_id, "episode_id")
        project = self._registry.get(integrated_project_id)
        self._validate_registry_scope(
            project,
            novel_slug=novel_slug,
            workspace_id=reader.workspace_id,
            archive_project_uuid=None,
        )
        record = reader.get_revision(restore_id, restore_revision)
        if record.restore_id != restore_id or record.revision != restore_revision:
            raise SourceSnapshotValidationError(
                "Archive reader returned a different restore revision"
            )
        self._validate_registry_scope(
            project,
            novel_slug=novel_slug,
            workspace_id=record.workspace_id,
            archive_project_uuid=record.project_uuid,
        )
        return self._store.save_snapshot(
            _build_snapshot(
                record,
                integrated_project_id=integrated_project_id,
                novel_slug=novel_slug,
                episode_id=episode_id,
            )
        )

    def get_snapshot(
        self, snapshot_id: str, *, integrated_project_id: str
    ) -> SourceSnapshot:
        """Read the Novel-owned copy without opening or resolving Archive."""
        return self._store.get_snapshot(snapshot_id, integrated_project_id)

    def content_page(
        self,
        snapshot_id: str,
        *,
        integrated_project_id: str,
        item_offset: int = 0,
        body_offset: int = 0,
        item_limit: int = 50,
        byte_budget: int = 48_000,
    ) -> dict[str, object]:
        snapshot = self._store.get_snapshot(snapshot_id, integrated_project_id)
        try:
            return page_document(
                snapshot.content,
                item_offset=item_offset,
                body_offset=body_offset,
                item_limit=item_limit,
                byte_budget=byte_budget,
            )
        except ValueError as error:
            raise SourceSnapshotValidationError(str(error)) from error

    def list_snapshots(
        self, *, integrated_project_id: str, limit: int = 100, offset: int = 0
    ) -> tuple[int, tuple[SourceSnapshot, ...]]:
        return self._store.list_snapshots(
            integrated_project_id, limit=limit, offset=offset
        )

    def list_adoptions(
        self, *, integrated_project_id: str, limit: int = 100, offset: int = 0
    ) -> tuple[int, tuple[SourceAdoption, ...]]:
        return self._store.list_adoptions(
            integrated_project_id, limit=limit, offset=offset
        )

    def adopt(
        self,
        snapshot_id: str,
        *,
        integrated_project_id: str,
        novel_slug: str,
        episode_id: int,
        expected_draft_id: int,
        expected_revision: int,
        reason: str,
        html: str | None = None,
        metadata_updates: Mapping[str, object] | None = None,
        source_agent: str | None = None,
    ) -> SourceAdoption:
        _positive_int(episode_id, "episode_id")
        _positive_int(expected_draft_id, "expected_draft_id")
        _positive_int(expected_revision, "expected_revision")
        if (
            not isinstance(reason, str)
            or not 1 <= len(reason) <= 1000
            or not reason.strip()
        ):
            raise ValidationError(
                "reason must contain 1 to 1000 characters", field="reason"
            )
        if html is not None and not isinstance(html, str):
            raise ValidationError("html must be a string", field="html")
        if metadata_updates is not None and not isinstance(metadata_updates, Mapping):
            raise ValidationError(
                "metadata_updates must be an object", field="metadata_updates"
            )

        project = self._registry.get(integrated_project_id)
        self._validate_registry_scope(
            project,
            novel_slug=novel_slug,
            workspace_id=project.archive_workspace_id,
            archive_project_uuid=project.archive_project_uuid,
        )
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            snapshot = self._store.get_snapshot(snapshot_id, integrated_project_id)
            self._validate_registry_scope(
                project,
                novel_slug=novel_slug,
                workspace_id=snapshot.workspace_id,
                archive_project_uuid=snapshot.archive_project_uuid,
            )
            work = WorkRepository(self._connection).get()
            if work is None:
                raise VersionConflictError("VERSION_CONFLICT")
            drafts = DraftRepository(self._connection)
            latest = drafts.latest(work_id=work.id, episode_id=episode_id)
            if (
                latest is None
                or latest.id != expected_draft_id
                or latest.revision != expected_revision
            ):
                raise VersionConflictError("VERSION_CONFLICT")

            draft_id = latest.id
            draft_revision = latest.revision
            text_changed = False
            if html is not None or metadata_updates is not None:
                saved = DraftService(self._connection).save_revision_in_transaction(
                    episode_id,
                    html=html,
                    metadata_updates=metadata_updates,
                    expected_parent_draft_id=expected_draft_id,
                    source_agent=source_agent,
                    change_summary=reason,
                )
                draft_id = saved.id
                draft_revision = saved.revision
                revised = drafts.get_by_id(draft_id)
                if revised is None:
                    raise sqlite3.IntegrityError("adopted draft revision was not found")
                text_changed = revised.document_json != latest.document_json

            adoption = SourceAdoption(
                adoption_id=str(uuid4()),
                integrated_project_id=integrated_project_id,
                snapshot_id=snapshot_id,
                episode_id=episode_id,
                expected_draft_id=expected_draft_id,
                expected_revision=expected_revision,
                draft_id=draft_id,
                draft_revision=draft_revision,
                reason=reason,
                text_changed=text_changed,
                created_at=_timestamp(),
            )
            self._store.insert_adoption(adoption, work_id=work.id)
            self._connection.commit()
            return adoption
        except Exception:
            if self._connection.in_transaction:
                self._connection.rollback()
            raise

    @staticmethod
    def _validate_registry_scope(
        project: IntegratedProject,
        *,
        novel_slug: str,
        workspace_id: str | None,
        archive_project_uuid: str | None,
    ) -> None:
        if not novel_slug or project.novel_slug != novel_slug:
            raise SourceSnapshotScopeError(
                "Registry Novel project does not match the requested project"
            )
        if workspace_id is not None and project.archive_workspace_id != workspace_id:
            raise SourceSnapshotScopeError(
                "Registry Archive workspace does not match the source"
            )
        if (
            archive_project_uuid is not None
            and project.archive_project_uuid != archive_project_uuid
        ):
            raise SourceSnapshotScopeError(
                "Registry Archive project does not match the source"
            )


def _build_snapshot(
    record: EpisodeRestoreRevisionRecord,
    *,
    integrated_project_id: str,
    novel_slug: str,
    episode_id: int,
) -> SourceSnapshot:
    _sha256(record.input_fingerprint, "restore input fingerprint")
    _sha256(record.snapshot_fingerprint, "curation snapshot fingerprint")
    try:
        documents = json.loads(record.documents_json)
    except json.JSONDecodeError as error:
        raise SourceSnapshotValidationError(
            "Archive restore revision JSON is invalid"
        ) from error
    if not isinstance(documents, list):
        raise SourceSnapshotValidationError("Archive restore documents are invalid")
    selected = [
        item
        for item in documents
        if isinstance(item, dict)
        and isinstance(item.get("episode"), dict)
        and item["episode"].get("id") == episode_id
    ]
    if len(selected) != 1:
        raise SourceSnapshotValidationError(
            "selected episode does not occur exactly once in the restore revision"
        )
    content = cast(dict[str, object], selected[0])
    if (
        content.get("format") != "aaarchive.novel-export"
        or content.get("schema_version") != 1
        or content.get("project_id") != record.project_uuid
        or content.get("curation_run_id") != record.curation_id
        or content.get("revision") != record.curation_revision
    ):
        raise SourceSnapshotValidationError(
            "episode document does not match its pinned restore provenance"
        )
    episode = _object(content.get("episode"), "episode")
    completeness = _object(content.get("completeness"), "completeness")
    article_locators = _list_of_objects(episode.get("articles"), "articles")
    locators: dict[str, object] = {
        "episode": {
            "episode_id": episode_id,
            "episode_order": episode.get("episode_order"),
            "order_state": episode.get("order_state"),
        },
        "articles": [
            {
                "parse_id": article.get("parse_id"),
                "ordinal": article.get("ordinal"),
                "manual_resolution": article.get("manual_resolution"),
            }
            for article in article_locators
        ],
    }
    item_locators: list[dict[str, object]] = []
    source_material: list[dict[str, object]] = []
    effective_material: list[dict[str, object]] = []
    for section in ("main_items", "supplement_items", "diagnostics"):
        items = _list_of_objects(content.get(section), section)
        for item in items:
            source = _object(item.get("source"), "item source")
            body = _object(
                item.get("body"), "item body", optional=section == "diagnostics"
            )
            source_sha = _first_hash(
                body.get("source_sha256") if body else None,
                source.get("source_sha256"),
            )
            effective_text = body.get("effective_text") if body else None
            effective_sha = body.get("effective_sha256") if body else None
            if section != "diagnostics" and source_sha is None:
                raise SourceSnapshotValidationError(
                    "included episode item is missing its source body hash"
                )
            if effective_text is not None:
                if not isinstance(effective_text, str):
                    raise SourceSnapshotValidationError(
                        "effective body text is not a string"
                    )
                expected_hash = hashlib.sha256(
                    effective_text.encode("utf-8")
                ).hexdigest()
                if effective_sha != expected_hash:
                    raise SourceSnapshotValidationError(
                        "effective body hash does not match the saved text"
                    )
            elif section != "diagnostics":
                raise SourceSnapshotValidationError(
                    "included episode item is missing its effective body text"
                )
            locator = {
                "section": section,
                "item_id": item.get("item_id"),
                "post_parse_id": source.get("post_parse_id") if source else None,
                "post_ordinal": source.get("post_ordinal") if source else None,
                "post_observation_id": (
                    source.get("post_observation_id") if source else None
                ),
                "original_post_number": (
                    source.get("original_post_number") if source else None
                ),
            }
            item_locators.append(locator)
            source_material.append({"locator": locator, "source_sha256": source_sha})
            effective_material.append(
                {
                    "locator": locator,
                    "effective_text": effective_text,
                    "effective_sha256": effective_sha,
                }
            )
    locators["items"] = item_locators
    source_hash = _hash_json(source_material)
    effective_hash = _hash_json(effective_material)
    fingerprint_payload = {
        "integrated_project_id": integrated_project_id,
        "novel_slug": novel_slug,
        "workspace_id": record.workspace_id,
        "archive_project_uuid": record.project_uuid,
        "restore_id": record.restore_id,
        "restore_revision": record.revision,
        "restore_input_fingerprint": record.input_fingerprint,
        "curation_id": record.curation_id,
        "curation_snapshot_id": record.snapshot_id,
        "curation_revision": record.curation_revision,
        "curation_snapshot_fingerprint": record.snapshot_fingerprint,
        "manual_match_revision": record.manual_match_revision,
        "episode_id": episode_id,
        "source_hash": source_hash,
        "effective_hash": effective_hash,
        "completeness": completeness,
        "locators": locators,
        "content": content,
    }
    return SourceSnapshot(
        snapshot_id=str(uuid4()),
        integrated_project_id=integrated_project_id,
        novel_slug=novel_slug,
        workspace_id=record.workspace_id,
        archive_project_uuid=record.project_uuid,
        restore_id=record.restore_id,
        restore_revision=record.revision,
        curation_id=record.curation_id,
        curation_snapshot_id=record.snapshot_id,
        curation_revision=record.curation_revision,
        curation_snapshot_fingerprint=record.snapshot_fingerprint,
        manual_match_revision=record.manual_match_revision,
        episode_id=episode_id,
        fingerprint=_hash_json(fingerprint_payload),
        source_hash=source_hash,
        effective_hash=effective_hash,
        completeness=completeness,
        locators=locators,
        content=content,
        created_at=_timestamp(),
    )


def _object(value: object, field: str, *, optional: bool = False) -> dict[str, object]:
    if optional and value is None:
        return {}
    if not isinstance(value, dict):
        raise SourceSnapshotValidationError(f"{field} must be an object")
    return cast(dict[str, object], value)


def _list_of_objects(value: object, field: str) -> list[dict[str, object]]:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise SourceSnapshotValidationError(f"{field} must be a list of objects")
    return cast(list[dict[str, object]], value)


def _first_hash(*values: object) -> str | None:
    for value in values:
        if value is not None:
            return _sha256(value, "source hash")
    return None


def _sha256(value: object, field: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise SourceSnapshotValidationError(f"{field} must be a lowercase SHA-256")
    return value


def _hash_json(value: object) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _canonical_json(value: object) -> str:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as error:
        raise SourceSnapshotValidationError(
            "source snapshot is not canonical JSON"
        ) from error


def _positive_int(value: object, field: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValidationError(f"{field} must be at least 1", field=field)


def _timestamp() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
