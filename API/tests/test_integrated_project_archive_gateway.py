from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from novel_core.integrated_project_registry import IntegratedProjectRegistry

from novel_api.app import create_app
from novel_api.config import ApiSettings
from novel_api.integrated_project_archive_gateway import (
    ArchiveDatabaseError,
    ArchiveGatewayConfigurationError,
    ArchiveProjectIdentityError,
    ArchiveReadOnlySQLiteGateway,
    ArchiveSchemaError,
    create_archive_read_only_gateway,
)
from novel_api.integrated_project_registry_service import (
    ArchiveProjectMissingError,
    ArchiveRootNotAllowedError,
    ArchiveWorkspaceMissingError,
)

_PROJECTS_DDL = """CREATE TABLE projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    created_at TEXT NOT NULL
)"""


def _create_workspace(
    path: Path,
    project_ids: tuple[str, ...],
    *,
    version: int = 7,
    projects_ddl: str = _PROJECTS_DDL,
) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    db_path = path / "archive.sqlite3"
    with closing(sqlite3.connect(db_path)) as connection:
        with connection:
            connection.execute(projects_ddl)
            connection.executemany(
                "INSERT INTO projects (id, name, created_at) VALUES (?, ?, ?)",
                (
                    (project_id, "same workspace name", "2026-12-27T00:00:00+00:00")
                    for project_id in project_ids
                ),
            )
            connection.execute(f"PRAGMA user_version = {version}")
    return path


def _filesystem_snapshot(root: Path) -> dict[str, tuple[int, str | None]]:
    items = (root, *root.rglob("*"))
    snapshot: dict[str, tuple[int, str | None]] = {}
    for item in items:
        relative = "." if item == root else item.relative_to(root).as_posix()
        stat = item.stat()
        digest = (
            hashlib.sha256(item.read_bytes()).hexdigest() if item.is_file() else None
        )
        snapshot[relative] = (stat.st_mtime_ns, digest)
    return snapshot


def test_resolves_canonical_path_and_uuid_across_same_named_workspaces(
    tmp_path: Path,
) -> None:
    first_root = tmp_path / "first-allowed"
    second_root = tmp_path / "second-allowed"
    first_root.mkdir()
    second_root.mkdir()
    first_uuid = str(uuid4())
    second_uuid = str(uuid4())
    first = _create_workspace(first_root / "shared", (first_uuid,))
    second = _create_workspace(second_root / "shared", (second_uuid,))
    gateway = create_archive_read_only_gateway((first_root, second_root))

    alias = second_root / "shared" / ".." / "shared"
    result = gateway.resolve_project(alias, second_uuid)

    assert result.root_path == second.resolve(strict=True)
    assert result.archive_project_uuid == second_uuid
    assert first.name == second.name


def test_allows_workspace_root_itself_and_reads_all_project_rows(
    tmp_path: Path,
) -> None:
    first_uuid = str(uuid4())
    second_uuid = str(uuid4())
    _create_workspace(tmp_path, (first_uuid, second_uuid))
    gateway = ArchiveReadOnlySQLiteGateway((tmp_path,))

    result = gateway.resolve_project(tmp_path, second_uuid)

    assert result.root_path == tmp_path.resolve(strict=True)
    assert result.archive_project_uuid == second_uuid


def test_missing_workspace_or_database_is_not_created(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    gateway = ArchiveReadOnlySQLiteGateway((allowed,))
    missing = allowed / "missing"
    empty_workspace = allowed / "without-database"
    empty_workspace.mkdir()

    with pytest.raises(ArchiveWorkspaceMissingError):
        gateway.resolve_project(missing, str(uuid4()))
    with pytest.raises(ArchiveWorkspaceMissingError):
        gateway.resolve_project(empty_workspace, str(uuid4()))

    assert not missing.exists()
    assert not (empty_workspace / "archive.sqlite3").exists()


def test_missing_project_uuid_fails_with_domain_error(tmp_path: Path) -> None:
    root = tmp_path / "allowed"
    workspace = _create_workspace(root / "workspace", (str(uuid4()),))
    gateway = ArchiveReadOnlySQLiteGateway((root,))

    with pytest.raises(ArchiveProjectMissingError):
        gateway.resolve_project(workspace, str(uuid4()))


@pytest.mark.parametrize(
    "value", ["not-a-uuid", "A0B1C2D3-E4F5-6789-ABCD-0123456789AB"]
)
def test_malformed_or_noncanonical_uuid_fails_closed(
    tmp_path: Path, value: str
) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    gateway = ArchiveReadOnlySQLiteGateway((allowed,))

    with pytest.raises(ArchiveProjectIdentityError):
        gateway.resolve_project(allowed, value)


def test_unknown_schema_version_fails_closed(tmp_path: Path) -> None:
    root = tmp_path / "allowed"
    project_uuid = str(uuid4())
    workspace = _create_workspace(root / "workspace", (project_uuid,), version=8)
    gateway = ArchiveReadOnlySQLiteGateway((root,))

    with pytest.raises(ArchiveSchemaError):
        gateway.resolve_project(workspace, project_uuid)


def test_malformed_projects_schema_fails_closed(tmp_path: Path) -> None:
    root = tmp_path / "allowed"
    workspace = _create_workspace(
        root / "workspace",
        (str(uuid4()),),
        projects_ddl="CREATE TABLE projects (id TEXT, name TEXT, created_at TEXT)",
    )
    gateway = ArchiveReadOnlySQLiteGateway((root,))

    with pytest.raises(ArchiveSchemaError):
        gateway.resolve_project(workspace, str(uuid4()))


def test_missing_projects_table_fails_closed(tmp_path: Path) -> None:
    root = tmp_path / "allowed"
    workspace = root / "workspace"
    workspace.mkdir(parents=True)
    with closing(sqlite3.connect(workspace / "archive.sqlite3")) as connection:
        connection.execute("CREATE TABLE unrelated (id TEXT PRIMARY KEY)")
        connection.execute("PRAGMA user_version = 7")
    gateway = ArchiveReadOnlySQLiteGateway((root,))

    with pytest.raises(ArchiveSchemaError):
        gateway.resolve_project(workspace, str(uuid4()))


def test_bad_sqlite_file_fails_with_domain_error(tmp_path: Path) -> None:
    root = tmp_path / "allowed"
    workspace = root / "workspace"
    workspace.mkdir(parents=True)
    (workspace / "archive.sqlite3").write_bytes(b"not a sqlite database")
    gateway = ArchiveReadOnlySQLiteGateway((root,))

    with pytest.raises(ArchiveDatabaseError):
        gateway.resolve_project(workspace, str(uuid4()))


def test_read_only_resolution_preserves_files_hashes_and_mtimes(tmp_path: Path) -> None:
    root = tmp_path / "allowed"
    project_uuid = str(uuid4())
    workspace = _create_workspace(root / "workspace", (project_uuid,))
    (workspace / "raw").mkdir()
    (workspace / "raw" / "source.bin").write_bytes(b"unchanged raw fixture")
    before = _filesystem_snapshot(root)
    gateway = ArchiveReadOnlySQLiteGateway((root,))

    gateway.resolve_project(workspace, project_uuid)

    assert _filesystem_snapshot(root) == before


def test_wal_database_is_read_only_and_resolves_committed_project(
    tmp_path: Path,
) -> None:
    root = tmp_path / "allowed"
    workspace = root / "workspace"
    workspace.mkdir(parents=True)
    db_path = workspace / "archive.sqlite3"
    project_uuid = str(uuid4())
    connection = sqlite3.connect(db_path)
    try:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute(_PROJECTS_DDL)
        connection.execute("PRAGMA user_version = 7")
        connection.execute(
            "INSERT INTO projects (id, name, created_at) VALUES (?, ?, ?)",
            (project_uuid, "wal fixture", "2026-12-27T00:00:00+00:00"),
        )
        connection.commit()
        assert Path(f"{db_path}-wal").is_file()
        before = _filesystem_snapshot(root)
        gateway = ArchiveReadOnlySQLiteGateway((root,))

        result = gateway.resolve_project(workspace, project_uuid)

        assert result.archive_project_uuid == project_uuid
        after = _filesystem_snapshot(root)
        assert set(after) == set(before)
        for relative in (
            "workspace/archive.sqlite3",
            "workspace/archive.sqlite3-wal",
        ):
            assert after[relative] == before[relative]
        # SQLite updates the WAL reader coordination marks in the existing -shm file.
        assert "workspace/archive.sqlite3-shm" in after
    finally:
        connection.close()


def test_parent_path_escape_is_rejected(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    outside = _create_workspace(tmp_path / "outside" / "workspace", (str(uuid4()),))
    allowed.mkdir()
    gateway = ArchiveReadOnlySQLiteGateway((allowed,))

    with pytest.raises(ArchiveRootNotAllowedError):
        gateway.resolve_project(outside, str(uuid4()))


def test_symlink_escape_is_rejected(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    outside = _create_workspace(tmp_path / "outside" / "workspace", (str(uuid4()),))
    allowed.mkdir()
    link = allowed / "linked-workspace"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"directory symlink is unavailable: {error}")
    gateway = ArchiveReadOnlySQLiteGateway((allowed,))

    with pytest.raises(ArchiveRootNotAllowedError):
        gateway.resolve_project(link, str(uuid4()))


def test_database_symlink_escape_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "allowed"
    workspace = root / "workspace"
    workspace.mkdir(parents=True)
    project_uuid = str(uuid4())
    outside = _create_workspace(tmp_path / "outside" / "workspace", (project_uuid,))
    db_path = workspace / "archive.sqlite3"
    try:
        db_path.symlink_to(outside / "archive.sqlite3")
    except OSError as error:
        pytest.skip(f"file symlink is unavailable: {error}")
    gateway = ArchiveReadOnlySQLiteGateway((root,))

    with pytest.raises(ArchiveRootNotAllowedError):
        gateway.resolve_project(workspace, project_uuid)


def test_empty_or_missing_allowed_roots_fail_closed(tmp_path: Path) -> None:
    with pytest.raises(ArchiveGatewayConfigurationError):
        ArchiveReadOnlySQLiteGateway()
    with pytest.raises(ArchiveGatewayConfigurationError):
        ArchiveReadOnlySQLiteGateway(())
    with pytest.raises(ArchiveGatewayConfigurationError):
        ArchiveReadOnlySQLiteGateway((tmp_path / "missing",))


def test_unconfigured_gateway_keeps_archive_api_at_503(tmp_path: Path) -> None:
    data_root = tmp_path / "novel-data"
    IntegratedProjectRegistry(data_root).initialize()
    app = create_app(ApiSettings(data_root=data_root))
    project_uuid = str(uuid4())

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/integrated-projects",
            json={
                "archive_root_path": str(tmp_path / "archive"),
                "archive_project_uuid": project_uuid,
            },
        )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "ARCHIVE_GATEWAY_UNAVAILABLE"


def test_explicit_gateway_configuration_and_existing_api_routes_work(
    tmp_path: Path,
) -> None:
    data_root = tmp_path / "novel-data"
    IntegratedProjectRegistry(data_root).initialize()
    allowed = tmp_path / "archive-allowed"
    project_uuid = str(uuid4())
    workspace = _create_workspace(allowed / "workspace", (project_uuid,))
    app = create_app(
        ApiSettings(data_root=data_root), archive_workspace_roots=(allowed,)
    )

    with TestClient(app) as client:
        integrated = client.post(
            "/api/v1/integrated-projects",
            json={
                "archive_root_path": str(workspace),
                "archive_project_uuid": project_uuid,
            },
        )
        legacy = client.get("/api/v1/projects")

    assert integrated.status_code == 201
    assert integrated.json()["archive_project_uuid"] == project_uuid
    assert legacy.status_code == 200


def test_api_rejects_explicit_empty_allowlist(tmp_path: Path) -> None:
    with pytest.raises(ArchiveGatewayConfigurationError):
        create_app(
            ApiSettings(data_root=tmp_path / "novel-data"), archive_workspace_roots=()
        )
