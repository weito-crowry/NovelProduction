from __future__ import annotations

import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest

from novel_core.integrated_project_registry import (
    ArchiveWorkspaceNotFoundError,
    IntegratedProjectRegistry,
    RegistryConflictError,
    RegistryNotFoundError,
    RegistryNotInitializedError,
    RegistrySchemaError,
    UnsupportedRegistrySchemaVersionError,
)


def _registry(tmp_path: Path) -> IntegratedProjectRegistry:
    registry = IntegratedProjectRegistry(tmp_path / "data-root")
    registry.initialize()
    return registry


def _archive_uuid() -> str:
    return str(uuid4())


def test_initialize_is_explicit_atomic_and_idempotent(tmp_path: Path) -> None:
    data_root = tmp_path / "uncreated-data-root"
    registry = IntegratedProjectRegistry(data_root)

    assert not data_root.exists()
    with pytest.raises(RegistryNotInitializedError):
        registry.list()
    assert not data_root.exists()

    registry.initialize()
    first_schema = sqlite3.connect(registry.database_path)
    try:
        assert first_schema.execute("PRAGMA user_version").fetchone() == (1,)
        assert {
            row[0]
            for row in first_schema.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%'"
            )
        } == {
            "integrated_projects",
            "archive_workspaces",
            "archive_project_links",
            "novel_project_links",
        }
    finally:
        first_schema.close()

    first_schema_bytes = registry.database_path.read_bytes()
    registry.initialize()
    assert registry.database_path.read_bytes() == first_schema_bytes


def test_initialize_rejects_unknown_or_unversioned_schema(tmp_path: Path) -> None:
    registry = IntegratedProjectRegistry(tmp_path / "data-root")
    registry.database_path.parent.mkdir(parents=True)
    connection = sqlite3.connect(registry.database_path)
    connection.execute("PRAGMA user_version = 42")
    connection.commit()
    connection.close()

    with pytest.raises(UnsupportedRegistrySchemaVersionError):
        registry.initialize()
    check = sqlite3.connect(registry.database_path)
    try:
        assert check.execute("PRAGMA user_version").fetchone() == (42,)
    finally:
        check.close()

    unversioned = IntegratedProjectRegistry(tmp_path / "unversioned")
    unversioned.database_path.parent.mkdir(parents=True)
    connection = sqlite3.connect(unversioned.database_path)
    connection.execute("CREATE TABLE foreign_schema (id INTEGER PRIMARY KEY)")
    connection.commit()
    connection.close()
    with pytest.raises(RegistrySchemaError):
        unversioned.initialize()


def test_registers_archive_novel_and_combined_projects(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    workspace = registry.register_workspace(tmp_path / "archive")

    archive_only = registry.register_project(
        archive_workspace_id=workspace.workspace_id,
        archive_project_uuid=_archive_uuid(),
    )
    novel_only = registry.register_project(novel_slug="winter-tokyo")
    combined = registry.register_project(
        archive_workspace_id=workspace.workspace_id,
        archive_project_uuid=_archive_uuid(),
        novel_slug="moonlit-road",
    )

    assert archive_only.archive_workspace_id == workspace.workspace_id
    assert archive_only.archive_project_uuid is not None
    assert archive_only.novel_slug is None
    assert novel_only.archive_workspace_id is None
    assert novel_only.archive_project_uuid is None
    assert novel_only.novel_slug == "winter-tokyo"
    assert combined.archive_workspace_id == workspace.workspace_id
    assert combined.archive_project_uuid is not None
    assert combined.novel_slug == "moonlit-road"
    assert (
        registry.register_project(
            archive_workspace_id=workspace.workspace_id,
            archive_project_uuid=combined.archive_project_uuid,
            novel_slug="moonlit-road",
        )
        == combined
    )
    assert len(registry.list()) == 3
    assert registry.list() == tuple(
        sorted(registry.list(), key=lambda item: item.integrated_project_id)
    )

    with pytest.raises(ValueError):
        registry.register_project()


def test_validates_canonical_uuids_and_existing_novel_slug_rule(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    workspace = registry.register_workspace(tmp_path / "archive")

    for invalid_uuid in (
        "not-a-uuid",
        str(uuid4()).upper(),
        "00000000-0000-0000-0000-00000000000",
    ):
        with pytest.raises(ValueError):
            registry.register_project(
                archive_workspace_id=workspace.workspace_id,
                archive_project_uuid=invalid_uuid,
            )
        with pytest.raises(ValueError):
            registry.get(invalid_uuid)

    for invalid_slug in ("", "Upper", "with space", "-start", "end-", "x" * 65):
        with pytest.raises(ValueError):
            registry.register_project(novel_slug=invalid_slug)

    with pytest.raises(ValueError):
        registry.register_project(archive_workspace_id=workspace.workspace_id)


def test_archive_uuid_is_unique_per_workspace_and_novel_slug_is_unique(
    tmp_path: Path,
) -> None:
    registry = _registry(tmp_path)
    first_workspace = registry.register_workspace(tmp_path / "archive-one")
    second_workspace = registry.register_workspace(tmp_path / "archive-two")
    archive_uuid = _archive_uuid()

    first = registry.register_project(
        archive_workspace_id=first_workspace.workspace_id,
        archive_project_uuid=archive_uuid,
    )
    second = registry.register_project(
        archive_workspace_id=second_workspace.workspace_id,
        archive_project_uuid=archive_uuid,
    )
    assert first.integrated_project_id != second.integrated_project_id

    novel = registry.register_project(novel_slug="unique-story")
    other = registry.register_project(novel_slug="other-story")
    with pytest.raises(RegistryConflictError):
        registry.register_project(
            archive_workspace_id=first_workspace.workspace_id,
            archive_project_uuid=archive_uuid,
            novel_slug="unique-story",
        )
    with pytest.raises(RegistryConflictError):
        registry.attach_novel(other.integrated_project_id, "unique-story")
    with pytest.raises(RegistryConflictError):
        registry.attach_archive(
            second.integrated_project_id,
            first_workspace.workspace_id,
            archive_uuid,
        )
    assert registry.get(novel.integrated_project_id).novel_slug == "unique-story"


def test_repeated_registration_is_idempotent_but_attach_is_explicit(
    tmp_path: Path,
) -> None:
    registry = _registry(tmp_path)
    workspace = registry.register_workspace(tmp_path / "archive")
    archive_uuid = _archive_uuid()
    archive_only = registry.register_project(
        archive_workspace_id=workspace.workspace_id,
        archive_project_uuid=archive_uuid,
    )

    repeated = registry.register_project(
        archive_workspace_id=workspace.workspace_id,
        archive_project_uuid=archive_uuid,
    )
    assert repeated == archive_only
    with pytest.raises(RegistryConflictError):
        registry.register_project(
            archive_workspace_id=workspace.workspace_id,
            archive_project_uuid=archive_uuid,
            novel_slug="must-attach-explicitly",
        )
    assert registry.get(archive_only.integrated_project_id).novel_slug is None

    attached = registry.attach_novel(
        archive_only.integrated_project_id, "attached-story"
    )
    repeated_attach = registry.attach_novel(
        archive_only.integrated_project_id, "attached-story"
    )
    assert attached.novel_slug == "attached-story"
    assert repeated_attach == attached
    assert attached.updated_at != archive_only.updated_at

    unchanged_archive_repeat = registry.attach_archive(
        archive_only.integrated_project_id, workspace.workspace_id, archive_uuid
    )
    assert unchanged_archive_repeat == attached
    with pytest.raises(RegistryConflictError):
        registry.attach_novel(archive_only.integrated_project_id, "different-story")


def test_workspace_paths_are_normalized_and_explicit_move_keeps_identity(
    tmp_path: Path,
) -> None:
    registry = _registry(tmp_path)
    original_path = tmp_path / "archive" / ".." / "archive"
    workspace = registry.register_workspace(original_path)
    repeated = registry.register_workspace(tmp_path / "archive")
    assert repeated == workspace
    assert Path(workspace.root_path).is_absolute()

    if os.name == "nt":
        assert registry.register_workspace(str(tmp_path / "ARCHIVE")) == workspace

    destination = registry.register_workspace(tmp_path / "other-archive")
    with pytest.raises(RegistryConflictError):
        registry.move_workspace(workspace.workspace_id, destination.root_path)
    assert registry.register_workspace(tmp_path / "archive") == workspace

    moved_path = tmp_path / "moved-archive" / ".." / "moved-archive"
    moved = registry.move_workspace(workspace.workspace_id, moved_path)
    assert moved.workspace_id == workspace.workspace_id
    assert moved.root_path == os.path.normcase(
        os.path.abspath(tmp_path / "moved-archive")
    )
    assert registry.register_workspace(tmp_path / "moved-archive") == moved


def test_reopen_and_lookup_by_archive_composite_or_novel_slug(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    workspace = registry.register_workspace(tmp_path / "archive")
    archive_uuid = _archive_uuid()
    project = registry.register_project(
        archive_workspace_id=workspace.workspace_id,
        archive_project_uuid=archive_uuid,
        novel_slug="lookup-story",
    )

    reopened = IntegratedProjectRegistry(registry.database_path.parents[1])
    assert reopened.get(project.integrated_project_id) == project
    assert reopened.find_by_archive(workspace.workspace_id, archive_uuid) == project
    assert reopened.find_by_novel("lookup-story") == project
    assert reopened.find_by_archive(workspace.workspace_id, _archive_uuid()) is None
    assert reopened.find_by_novel("missing-story") is None


def test_attach_failure_rolls_back_link_and_updated_at(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    workspace = registry.register_workspace(tmp_path / "archive")
    project = registry.register_project(novel_slug="rollback-story")
    archive_uuid = _archive_uuid()
    connection = sqlite3.connect(registry.database_path)
    try:
        connection.execute(
            """CREATE TRIGGER reject_archive_touch
               BEFORE UPDATE OF updated_at ON integrated_projects
               BEGIN SELECT RAISE(ABORT, 'forced test rollback'); END"""
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(sqlite3.IntegrityError, match="forced test rollback"):
        registry.attach_archive(
            project.integrated_project_id,
            workspace.workspace_id,
            archive_uuid,
        )

    unchanged = registry.get(project.integrated_project_id)
    assert unchanged == project
    assert registry.find_by_archive(workspace.workspace_id, archive_uuid) is None


def test_concurrent_identical_registration_returns_one_identity(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    workspace = registry.register_workspace(tmp_path / "archive")
    archive_uuid = _archive_uuid()

    def register() -> str:
        return registry.register_project(
            archive_workspace_id=workspace.workspace_id,
            archive_project_uuid=archive_uuid,
            novel_slug="concurrent-story",
        ).integrated_project_id

    with ThreadPoolExecutor(max_workers=8) as executor:
        identifiers = tuple(executor.map(lambda _: register(), range(16)))

    assert len(set(identifiers)) == 1
    assert len(registry.list()) == 1


def test_foreign_keys_are_enabled_for_every_registry_connection(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    with registry._read_connection() as connection:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    with registry._write_connection() as connection:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1

    with pytest.raises(ArchiveWorkspaceNotFoundError):
        registry.register_project(
            archive_workspace_id=str(uuid4()),
            archive_project_uuid=_archive_uuid(),
        )
    assert registry.list() == ()

    with pytest.raises(sqlite3.IntegrityError):
        with registry._write_connection() as connection:
            connection.execute(
                "INSERT INTO archive_project_links "
                "(integrated_project_id, workspace_id, archive_project_uuid) "
                "VALUES (?, ?, ?)",
                (str(uuid4()), str(uuid4()), _archive_uuid()),
            )


def test_registry_only_opens_its_fixed_database_and_leaves_project_files_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "data-root"
    data_root.mkdir()
    story_db = data_root / "novel-story" / "story.db"
    story_db.parent.mkdir()
    story_db.write_bytes(b"story sentinel")
    archive_db = tmp_path / "archive" / "archive.sqlite3"
    archive_db.parent.mkdir()
    archive_db.write_bytes(b"archive sentinel")

    registry = IntegratedProjectRegistry(data_root)
    original_connect = sqlite3.connect
    opened_paths: list[Path] = []

    def recording_connect(
        database: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        *args: Any,
        **kwargs: Any,
    ) -> sqlite3.Connection:
        opened_paths.append(Path(os.fsdecode(os.fspath(database))))
        return cast(sqlite3.Connection, original_connect(database, *args, **kwargs))

    monkeypatch.setattr(sqlite3, "connect", recording_connect)
    registry.initialize()
    workspace = registry.register_workspace(archive_db.parent)
    registry.register_project(
        archive_workspace_id=workspace.workspace_id,
        archive_project_uuid=_archive_uuid(),
        novel_slug="novel-story",
    )

    assert opened_paths
    assert set(opened_paths) == {registry.database_path}
    assert story_db.read_bytes() == b"story sentinel"
    assert archive_db.read_bytes() == b"archive sentinel"


def test_missing_integrated_project_is_not_found(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    with pytest.raises(RegistryNotFoundError):
        registry.get(str(uuid4()))
