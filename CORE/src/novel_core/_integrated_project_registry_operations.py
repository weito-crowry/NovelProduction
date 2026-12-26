from __future__ import annotations

import os
import sqlite3
from typing import TYPE_CHECKING
from uuid import uuid4

from novel_core.integrated_project_registry import (
    ArchiveWorkspace,
    ArchiveWorkspaceNotFoundError,
    IntegratedProject,
    RegistryConflictError,
    RegistryScopeViolationError,
    _normalize_root_path,
    _utc_timestamp,
    _validate_novel_slug,
    _validate_uuid,
)

if TYPE_CHECKING:
    from novel_core.integrated_project_registry import IntegratedProjectRegistry


def register_project(
    registry: IntegratedProjectRegistry,
    *,
    archive_workspace_id: str | None,
    archive_project_uuid: str | None,
    novel_slug: str | None,
) -> IntegratedProject:
    if (archive_workspace_id is None) != (archive_project_uuid is None):
        raise ValueError("archive_workspace_id and archive_project_uuid must be paired")
    if archive_workspace_id is None and novel_slug is None:
        raise ValueError("at least one Archive or Novel reference is required")
    selected_workspace_id = (
        None
        if archive_workspace_id is None
        else _validate_uuid(archive_workspace_id, "archive_workspace_id")
    )
    selected_archive_uuid = (
        None
        if archive_project_uuid is None
        else _validate_uuid(archive_project_uuid, "archive_project_uuid")
    )
    selected_novel_slug = (
        None if novel_slug is None else _validate_novel_slug(novel_slug)
    )
    with registry._write_connection() as connection:
        return _register_project(
            registry,
            connection,
            selected_workspace_id,
            selected_archive_uuid,
            selected_novel_slug,
        )


def register_archive_project(
    registry: IntegratedProjectRegistry,
    root_path: str | os.PathLike[str],
    archive_project_uuid: str,
    *,
    novel_slug: str | None,
) -> IntegratedProject:
    normalized_path = _normalize_root_path(root_path)
    selected_archive_uuid = _validate_uuid(archive_project_uuid, "archive_project_uuid")
    selected_novel_slug = (
        None if novel_slug is None else _validate_novel_slug(novel_slug)
    )
    with registry._write_connection() as connection:
        workspace = _get_or_create_workspace(connection, normalized_path)
        return _register_project(
            registry,
            connection,
            workspace.workspace_id,
            selected_archive_uuid,
            selected_novel_slug,
        )


def attach_archive(
    registry: IntegratedProjectRegistry,
    integrated_project_id: str,
    workspace_id: str,
    archive_project_uuid: str,
) -> IntegratedProject:
    selected_id = _validate_uuid(integrated_project_id, "integrated_project_id")
    selected_workspace_id = _validate_uuid(workspace_id, "workspace_id")
    selected_archive_uuid = _validate_uuid(archive_project_uuid, "archive_project_uuid")
    with registry._write_connection() as connection:
        return _attach_archive(
            registry,
            connection,
            selected_id,
            selected_workspace_id,
            selected_archive_uuid,
        )


def attach_archive_at_workspace(
    registry: IntegratedProjectRegistry,
    integrated_project_id: str,
    root_path: str | os.PathLike[str],
    archive_project_uuid: str,
) -> IntegratedProject:
    selected_id = _validate_uuid(integrated_project_id, "integrated_project_id")
    normalized_path = _normalize_root_path(root_path)
    selected_archive_uuid = _validate_uuid(archive_project_uuid, "archive_project_uuid")
    with registry._write_connection() as connection:
        workspace = _get_or_create_workspace(connection, normalized_path)
        return _attach_archive(
            registry,
            connection,
            selected_id,
            workspace.workspace_id,
            selected_archive_uuid,
        )


def _register_project(
    registry: IntegratedProjectRegistry,
    connection: sqlite3.Connection,
    workspace_id: str | None,
    archive_project_uuid: str | None,
    novel_slug: str | None,
) -> IntegratedProject:
    archive_match = _find_archive_match(connection, workspace_id, archive_project_uuid)
    novel_match = _find_novel_match(connection, novel_slug)
    found_ids = {item for item in (archive_match, novel_match) if item is not None}
    if found_ids:
        if len(found_ids) == 1:
            existing = registry._get_project(connection, next(iter(found_ids)))
            archive_matches = workspace_id is None or (
                existing.archive_workspace_id == workspace_id
                and existing.archive_project_uuid == archive_project_uuid
            )
            novel_matches = novel_slug is None or existing.novel_slug == novel_slug
            if archive_matches and novel_matches:
                return existing
            if (
                archive_match is not None
                and novel_slug is not None
                and existing.novel_slug is None
            ) or (
                novel_match is not None
                and workspace_id is not None
                and existing.archive_workspace_id is None
            ):
                raise RegistryScopeViolationError(
                    "attach the missing reference to the existing identity"
                )
        raise RegistryConflictError(
            "a requested reference is already linked to another identity"
        )

    if (
        workspace_id is not None
        and connection.execute(
            "SELECT 1 FROM archive_workspaces WHERE workspace_id = ?", (workspace_id,)
        ).fetchone()
        is None
    ):
        raise ArchiveWorkspaceNotFoundError("archive workspace not found")

    integrated_project_id = str(uuid4())
    timestamp = _utc_timestamp()
    connection.execute(
        "INSERT INTO integrated_projects "
        "(integrated_project_id, created_at, updated_at) VALUES (?, ?, ?)",
        (integrated_project_id, timestamp, timestamp),
    )
    if workspace_id is not None and archive_project_uuid is not None:
        connection.execute(
            "INSERT INTO archive_project_links "
            "(integrated_project_id, workspace_id, archive_project_uuid) "
            "VALUES (?, ?, ?)",
            (integrated_project_id, workspace_id, archive_project_uuid),
        )
    if novel_slug is not None:
        connection.execute(
            "INSERT INTO novel_project_links(integrated_project_id, novel_slug) "
            "VALUES (?, ?)",
            (integrated_project_id, novel_slug),
        )
    return registry._get_project(connection, integrated_project_id)


def _attach_archive(
    registry: IntegratedProjectRegistry,
    connection: sqlite3.Connection,
    integrated_project_id: str,
    workspace_id: str,
    archive_project_uuid: str,
) -> IntegratedProject:
    project = registry._get_project(connection, integrated_project_id)
    if project.archive_workspace_id is not None:
        if (
            project.archive_workspace_id == workspace_id
            and project.archive_project_uuid == archive_project_uuid
        ):
            return project
        raise RegistryConflictError(
            "integrated project already has a different Archive reference"
        )
    workspace = connection.execute(
        "SELECT 1 FROM archive_workspaces WHERE workspace_id = ?", (workspace_id,)
    ).fetchone()
    if workspace is None:
        raise ArchiveWorkspaceNotFoundError("archive workspace not found")
    collision = connection.execute(
        "SELECT integrated_project_id FROM archive_project_links "
        "WHERE workspace_id = ? AND archive_project_uuid = ?",
        (workspace_id, archive_project_uuid),
    ).fetchone()
    if collision is not None:
        raise RegistryConflictError("Archive reference is already linked")
    connection.execute(
        "INSERT INTO archive_project_links "
        "(integrated_project_id, workspace_id, archive_project_uuid) VALUES (?, ?, ?)",
        (integrated_project_id, workspace_id, archive_project_uuid),
    )
    registry._touch_project(connection, project)
    return registry._get_project(connection, integrated_project_id)


def _get_or_create_workspace(
    connection: sqlite3.Connection, normalized_path: str
) -> ArchiveWorkspace:
    row = connection.execute(
        "SELECT workspace_id, root_path FROM archive_workspaces WHERE root_path = ?",
        (normalized_path,),
    ).fetchone()
    if row is not None:
        return ArchiveWorkspace(str(row["workspace_id"]), str(row["root_path"]))
    workspace = ArchiveWorkspace(str(uuid4()), normalized_path)
    connection.execute(
        "INSERT INTO archive_workspaces(workspace_id, root_path) VALUES (?, ?)",
        (workspace.workspace_id, workspace.root_path),
    )
    return workspace


def _find_archive_match(
    connection: sqlite3.Connection,
    workspace_id: str | None,
    archive_project_uuid: str | None,
) -> str | None:
    if workspace_id is None or archive_project_uuid is None:
        return None
    row = connection.execute(
        "SELECT integrated_project_id FROM archive_project_links "
        "WHERE workspace_id = ? AND archive_project_uuid = ?",
        (workspace_id, archive_project_uuid),
    ).fetchone()
    return None if row is None else str(row["integrated_project_id"])


def _find_novel_match(
    connection: sqlite3.Connection, novel_slug: str | None
) -> str | None:
    if novel_slug is None:
        return None
    row = connection.execute(
        "SELECT integrated_project_id FROM novel_project_links WHERE novel_slug = ?",
        (novel_slug,),
    ).fetchone()
    return None if row is None else str(row["integrated_project_id"])
