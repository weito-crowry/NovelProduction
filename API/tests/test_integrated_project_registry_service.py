from __future__ import annotations

import os
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest
from novel_core.integrated_project_registry import IntegratedProjectRegistry

from novel_api.integrated_project_registry_service import (
    ArchiveGatewayUnavailableError,
    ArchiveProjectMissingError,
    ArchiveProjectResolution,
    ArchiveRootNotAllowedError,
    ArchiveWorkspaceMissingError,
    IntegratedProjectConflictError,
    IntegratedProjectRegistryService,
    IntegratedProjectScopeError,
    NovelProjectDegradedError,
    NovelProjectNotFoundError,
)
from novel_api.project_registry import ProjectRegistry


class FakeArchiveGateway:
    def __init__(
        self, allowed_roots: tuple[Path, ...], projects: dict[Path, set[str]]
    ) -> None:
        self.allowed_roots = tuple(path.resolve() for path in allowed_roots)
        self.projects = {
            path.resolve(): set(identities) for path, identities in projects.items()
        }

    def resolve_project(
        self, root_path: Path, archive_project_uuid: str
    ) -> ArchiveProjectResolution:
        try:
            resolved_root = root_path.resolve(strict=True)
        except OSError as error:
            raise ArchiveWorkspaceMissingError("workspace is missing") from error
        if not any(
            resolved_root == allowed_root or resolved_root.is_relative_to(allowed_root)
            for allowed_root in self.allowed_roots
        ):
            raise ArchiveRootNotAllowedError("path is outside allowed roots")
        if not resolved_root.is_dir() or resolved_root not in self.projects:
            raise ArchiveWorkspaceMissingError("workspace is missing")
        if archive_project_uuid not in self.projects[resolved_root]:
            raise ArchiveProjectMissingError("Archive UUID is missing")
        return ArchiveProjectResolution(resolved_root, archive_project_uuid)


def _service(
    data_root: Path, gateway: FakeArchiveGateway | None = None
) -> tuple[IntegratedProjectRegistry, IntegratedProjectRegistryService]:
    registry = IntegratedProjectRegistry(data_root)
    registry.initialize()
    service = IntegratedProjectRegistryService(
        registry, ProjectRegistry(data_root), archive_gateway=gateway
    )
    return registry, service


def _archive_fixture(
    tmp_path: Path, archive_uuid: str | None = None
) -> tuple[Path, FakeArchiveGateway, str]:
    allowed_root = tmp_path / "allowed"
    workspace_root = allowed_root / "workspace"
    workspace_root.mkdir(parents=True)
    selected_uuid = archive_uuid or str(uuid4())
    gateway = FakeArchiveGateway((allowed_root,), {workspace_root: {selected_uuid}})
    return workspace_root, gateway, selected_uuid


def _workspace_count(registry: IntegratedProjectRegistry) -> int:
    connection = sqlite3.connect(registry.database_path)
    try:
        return int(
            connection.execute("SELECT COUNT(*) FROM archive_workspaces").fetchone()[0]
        )
    finally:
        connection.close()


def test_novel_only_registration_accepts_archived_project_and_is_idempotent(
    data_root: Path, project_factory: Callable[..., Path]
) -> None:
    project_factory("archived-story")
    ProjectRegistry(data_root).set_status("archived-story", "archived")
    registry, service = _service(data_root)

    first = service.register_project(novel_slug="archived-story")
    repeated = service.register_project(novel_slug="archived-story")

    assert first.novel_slug == "archived-story"
    assert first.archive_workspace_id is None
    assert repeated == first
    with pytest.raises(NovelProjectNotFoundError):
        service.register_project(novel_slug="missing-story")
    assert registry.list() == (first,)


def test_degraded_novel_project_is_rejected_without_registry_changes(
    data_root: Path, project_factory: Callable[..., Path]
) -> None:
    project_factory("degraded-story", story_db_bytes=b"not a sqlite database")
    registry, service = _service(data_root)

    with pytest.raises(NovelProjectDegradedError):
        service.register_project(novel_slug="degraded-story")

    assert registry.list() == ()
    assert _workspace_count(registry) == 0


def test_archive_only_and_combined_registration_do_not_persist_root_id(
    tmp_path: Path, data_root: Path, project_factory: Callable[..., Path]
) -> None:
    project_factory("combined-story")
    root_path, gateway, archive_uuid = _archive_fixture(tmp_path)
    registry, service = _service(data_root, gateway)

    archive_only = service.register_project(
        archive_root_path=root_path, archive_project_uuid=archive_uuid
    )
    assert (
        service.register_project(
            archive_root_path=root_path, archive_project_uuid=archive_uuid
        )
        == archive_only
    )
    combined_uuid = str(uuid4())
    combined_root, combined_gateway, _ = _archive_fixture(
        tmp_path / "combined", combined_uuid
    )
    service_with_combined = IntegratedProjectRegistryService(
        registry,
        ProjectRegistry(data_root),
        FakeArchiveGateway(
            gateway.allowed_roots + combined_gateway.allowed_roots,
            gateway.projects | combined_gateway.projects,
        ),
    )
    combined = service_with_combined.register_project(
        archive_root_path=combined_root,
        archive_project_uuid=combined_uuid,
        novel_slug="combined-story",
    )

    assert archive_only.archive_project_uuid == archive_uuid
    assert combined.archive_project_uuid == combined_uuid
    assert combined.novel_slug == "combined-story"
    assert registry.list() == tuple(
        sorted((archive_only, combined), key=lambda p: p.integrated_project_id)
    )
    connection = sqlite3.connect(registry.database_path)
    try:
        columns = {
            str(row[1])
            for row in connection.execute("PRAGMA table_info(archive_workspaces)")
        }
        assert "root_id" not in columns
        assert connection.execute(
            "SELECT COUNT(*) FROM archive_workspaces "
            "WHERE root_path IN ('root-1', 'root-2')"
        ).fetchone() == (0,)
    finally:
        connection.close()


def test_both_explicit_attach_directions_are_idempotent(
    tmp_path: Path, data_root: Path, project_factory: Callable[..., Path]
) -> None:
    project_factory("attach-novel")
    project_factory("attach-archive")
    root_path, gateway, archive_uuid = _archive_fixture(tmp_path / "first")
    second_root, second_gateway, second_archive_uuid = _archive_fixture(
        tmp_path / "second"
    )
    combined_gateway = FakeArchiveGateway(
        gateway.allowed_roots + second_gateway.allowed_roots,
        gateway.projects | second_gateway.projects,
    )
    registry, service = _service(data_root, combined_gateway)

    archive_only = service.register_project(
        archive_root_path=root_path, archive_project_uuid=archive_uuid
    )
    attached_novel = service.attach_novel(
        archive_only.integrated_project_id, "attach-novel"
    )
    assert (
        service.attach_novel(archive_only.integrated_project_id, "attach-novel")
        == attached_novel
    )

    novel_only = service.register_project(novel_slug="attach-archive")
    attached_archive = service.attach_archive(
        novel_only.integrated_project_id, second_root, second_archive_uuid
    )
    assert (
        service.attach_archive(
            novel_only.integrated_project_id, second_root, second_archive_uuid
        )
        == attached_archive
    )
    assert attached_archive.archive_workspace_id is not None
    assert attached_archive.novel_slug == "attach-archive"
    assert service.get(archive_only.integrated_project_id).novel_slug == "attach-novel"
    assert len(registry.list()) == 2


def test_unconfigured_gateway_rejects_archive_register_and_attach(
    tmp_path: Path, data_root: Path, project_factory: Callable[..., Path]
) -> None:
    project_factory("novel-target")
    root_path, gateway, archive_uuid = _archive_fixture(tmp_path)
    registry, service = _service(data_root, gateway)
    unconfigured_service = IntegratedProjectRegistryService(
        registry, ProjectRegistry(data_root)
    )
    novel = service.register_project(novel_slug="novel-target")
    archive = service.register_project(
        archive_root_path=root_path, archive_project_uuid=archive_uuid
    )
    before = registry.list()

    with pytest.raises(ArchiveGatewayUnavailableError):
        unconfigured_service.register_project(
            archive_root_path=tmp_path / "workspace",
            archive_project_uuid=str(uuid4()),
        )
    with pytest.raises(ArchiveGatewayUnavailableError):
        unconfigured_service.attach_archive(
            novel.integrated_project_id, tmp_path / "workspace", str(uuid4())
        )
    assert archive.archive_workspace_id is not None
    with pytest.raises(ArchiveGatewayUnavailableError):
        unconfigured_service.move_archive_workspace(
            archive.archive_workspace_id, root_path
        )

    assert registry.list() == before
    assert _workspace_count(registry) == 1


def test_invalid_archive_scope_and_cross_identity_collision_are_domain_errors(
    tmp_path: Path, data_root: Path, project_factory: Callable[..., Path]
) -> None:
    project_factory("collision-story")
    project_factory("new-story")
    root_path, gateway, archive_uuid = _archive_fixture(tmp_path)
    registry, service = _service(data_root, gateway)
    archive_only = service.register_project(
        archive_root_path=root_path, archive_project_uuid=archive_uuid
    )
    novel_only = service.register_project(novel_slug="collision-story")
    before = registry.list()

    with pytest.raises(IntegratedProjectScopeError):
        service.register_project(archive_root_path=root_path)
    with pytest.raises(IntegratedProjectScopeError):
        service.register_project(
            archive_root_path=root_path,
            archive_project_uuid=archive_uuid,
            novel_slug="new-story",
        )
    with pytest.raises(IntegratedProjectConflictError):
        service.register_project(
            archive_root_path=root_path,
            archive_project_uuid=archive_uuid,
            novel_slug="collision-story",
        )

    new_root, new_gateway, new_archive_uuid = _archive_fixture(tmp_path / "new")
    expanded_service = IntegratedProjectRegistryService(
        registry,
        ProjectRegistry(data_root),
        FakeArchiveGateway(
            gateway.allowed_roots + new_gateway.allowed_roots,
            gateway.projects | new_gateway.projects,
        ),
    )
    workspace_count = _workspace_count(registry)
    with pytest.raises(IntegratedProjectScopeError):
        expanded_service.register_project(
            archive_root_path=new_root,
            archive_project_uuid=new_archive_uuid,
            novel_slug="collision-story",
        )

    assert registry.list() == before
    assert _workspace_count(registry) == workspace_count
    assert archive_only.novel_slug is None
    assert novel_only.archive_project_uuid is None


def test_missing_workspace_and_archive_uuid_are_rejected_before_registry_write(
    tmp_path: Path, data_root: Path
) -> None:
    allowed_root = tmp_path / "allowed"
    allowed_root.mkdir()
    workspace_root = allowed_root / "workspace"
    workspace_root.mkdir()
    gateway = FakeArchiveGateway((allowed_root,), {workspace_root: {str(uuid4())}})
    registry, service = _service(data_root, gateway)
    before = registry.list()

    with pytest.raises(ArchiveWorkspaceMissingError):
        service.register_project(
            archive_root_path=allowed_root / "missing",
            archive_project_uuid=str(uuid4()),
        )
    with pytest.raises(ArchiveProjectMissingError):
        service.register_project(
            archive_root_path=workspace_root, archive_project_uuid=str(uuid4())
        )

    assert registry.list() == before
    assert _workspace_count(registry) == 0


def test_disallowed_root_and_symlink_escape_are_rejected(
    tmp_path: Path, data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed_root = tmp_path / "allowed"
    outside_root = tmp_path / "outside"
    allowed_root.mkdir()
    outside_root.mkdir()
    outside_workspace = outside_root / "workspace"
    outside_workspace.mkdir()
    archive_uuid = str(uuid4())
    gateway = FakeArchiveGateway((allowed_root,), {outside_workspace: {archive_uuid}})
    registry, service = _service(data_root, gateway)
    with pytest.raises(ArchiveRootNotAllowedError):
        service.register_project(
            archive_root_path=outside_workspace, archive_project_uuid=archive_uuid
        )
    assert registry.list() == ()

    escaped_link = allowed_root / "escaped"
    try:
        escaped_link.symlink_to(outside_workspace, target_is_directory=True)
    except OSError:
        real_resolve = Path.resolve

        def resolve_symlink_escape(path: Path, strict: bool = False) -> Path:
            if path == escaped_link:
                return outside_workspace
            return real_resolve(path, strict=strict)

        monkeypatch.setattr(Path, "resolve", resolve_symlink_escape)
    with pytest.raises(ArchiveRootNotAllowedError):
        service.register_project(
            archive_root_path=escaped_link, archive_project_uuid=archive_uuid
        )
    assert registry.list() == ()


def test_real_symlink_escape_is_rejected(tmp_path: Path, data_root: Path) -> None:
    allowed_root = tmp_path / "allowed"
    outside_root = tmp_path / "outside"
    allowed_root.mkdir()
    outside_workspace = outside_root / "workspace"
    outside_workspace.mkdir(parents=True)
    escaped_link = allowed_root / "escaped-workspace"
    archive_uuid = str(uuid4())
    try:
        escaped_link.symlink_to(outside_workspace, target_is_directory=True)
    except OSError as error:
        permission_denied = getattr(error, "winerror", None) in {5, 1314}
        if sys.platform == "win32" and permission_denied:
            pytest.skip(
                "Windows does not grant permission to create directory symlinks"
            )
        raise

    gateway = FakeArchiveGateway((allowed_root,), {outside_workspace: {archive_uuid}})
    registry, service = _service(data_root, gateway)

    with pytest.raises(ArchiveRootNotAllowedError):
        service.register_project(
            archive_root_path=escaped_link, archive_project_uuid=archive_uuid
        )

    assert registry.list() == ()
    assert _workspace_count(registry) == 0


def test_move_requires_same_archive_identity_and_preserves_workspace_id(
    tmp_path: Path, data_root: Path
) -> None:
    old_root, initial_gateway, archive_uuid = _archive_fixture(tmp_path / "original")
    new_allowed_root = tmp_path / "new-allowed"
    new_root = new_allowed_root / "moved-workspace"
    new_root.mkdir(parents=True)
    other_uuid = str(uuid4())
    gateway = FakeArchiveGateway(
        initial_gateway.allowed_roots + (new_allowed_root,),
        initial_gateway.projects | {new_root: {archive_uuid, other_uuid}},
    )
    registry, service = _service(data_root, gateway)
    project = service.register_project(
        archive_root_path=old_root, archive_project_uuid=archive_uuid
    )
    workspace_id = project.archive_workspace_id
    assert workspace_id is not None

    service.move_archive_workspace(workspace_id, new_root)

    moved = registry.get_workspace(workspace_id)
    assert moved.workspace_id == workspace_id
    assert moved.root_path == os.path.normcase(str(new_root.resolve()))
    assert (
        service.get(project.integrated_project_id).archive_project_uuid == archive_uuid
    )


def test_move_rejects_missing_linked_uuid_without_mutating_registry(
    tmp_path: Path, data_root: Path
) -> None:
    old_root, initial_gateway, archive_uuid = _archive_fixture(tmp_path)
    new_allowed_root = tmp_path / "new-allowed"
    new_root = new_allowed_root / "wrong-workspace"
    new_root.mkdir(parents=True)
    gateway = FakeArchiveGateway(
        initial_gateway.allowed_roots + (new_allowed_root,),
        initial_gateway.projects | {new_root: {str(uuid4())}},
    )
    registry, service = _service(data_root, gateway)
    project = service.register_project(
        archive_root_path=old_root, archive_project_uuid=archive_uuid
    )
    assert project.archive_workspace_id is not None
    before = registry.list()
    before_path = registry.get_workspace(project.archive_workspace_id).root_path

    with pytest.raises(ArchiveProjectMissingError):
        service.move_archive_workspace(project.archive_workspace_id, new_root)

    assert registry.list() == before
    assert registry.get_workspace(project.archive_workspace_id).root_path == before_path
