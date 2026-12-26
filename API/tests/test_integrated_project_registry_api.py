from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from novel_core.integrated_project_registry import IntegratedProjectRegistry

from novel_api.app import create_app
from novel_api.config import ApiSettings
from novel_api.integrated_project_registry_service import (
    ArchiveProjectMissingError,
    ArchiveProjectResolution,
    ArchiveRootNotAllowedError,
    ArchiveWorkspaceMissingError,
)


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


class MismatchedIdentityGateway(FakeArchiveGateway):
    def resolve_project(
        self, root_path: Path, archive_project_uuid: str
    ) -> ArchiveProjectResolution:
        resolved = super().resolve_project(root_path, archive_project_uuid)
        return ArchiveProjectResolution(resolved.root_path, str(uuid4()))


@pytest.fixture
def integrated_api(
    data_root: Path,
) -> Iterator[tuple[FastAPI, TestClient, IntegratedProjectRegistry]]:
    registry = IntegratedProjectRegistry(data_root)
    registry.initialize()
    app = create_app(ApiSettings(data_root=data_root))
    with TestClient(app) as client:
        yield app, client, registry


def _archive_fixture(
    tmp_path: Path,
) -> tuple[FakeArchiveGateway, Path, Path, str, str]:
    allowed_root = tmp_path / "archive-allowed"
    first_root = allowed_root / "workspace-first"
    second_root = allowed_root / "workspace-second"
    first_root.mkdir(parents=True)
    second_root.mkdir()
    first_uuid = str(uuid4())
    second_uuid = str(uuid4())
    gateway = FakeArchiveGateway(
        (allowed_root,),
        {
            first_root: {first_uuid, second_uuid},
            second_root: {first_uuid, second_uuid},
        },
    )
    return gateway, first_root, second_root, first_uuid, second_uuid


def _assert_error_envelope(response: Any, status_code: int, code: str) -> None:
    assert response.status_code == status_code
    body = response.json()
    assert set(body) == {"error"}
    assert body["error"]["code"] == code
    assert isinstance(body["error"]["message"], str)
    assert isinstance(body["error"]["details"], dict)


def test_novel_only_create_list_get_and_attach_novel(
    integrated_api: tuple[FastAPI, TestClient, IntegratedProjectRegistry],
    project_factory: Callable[..., Path],
) -> None:
    app, client, _registry = integrated_api
    project_factory("novel-alpha")
    project_factory("novel-beta")

    created = client.post(
        "/api/v1/integrated-projects", json={"novel_slug": "novel-alpha"}
    )
    second = client.post(
        "/api/v1/integrated-projects", json={"novel_slug": "novel-beta"}
    )
    assert created.status_code == 201
    assert second.status_code == 201
    project_id = created.json()["integrated_project_id"]
    second_id = second.json()["integrated_project_id"]
    assert UUID(project_id)
    assert set(created.json()) == {
        "integrated_project_id",
        "novel_slug",
        "archive_workspace_id",
        "archive_project_uuid",
        "created_at",
        "updated_at",
    }
    assert created.json()["novel_slug"] == "novel-alpha"
    assert created.json()["archive_workspace_id"] is None
    assert "root_path" not in created.json()
    assert "root_id" not in created.json()

    fetched = client.get(f"/api/v1/integrated-projects/{project_id}")
    listed = client.get("/api/v1/integrated-projects")
    attached = client.post(
        f"/api/v1/integrated-projects/{second_id}/attach-novel",
        json={"novel_slug": "novel-beta"},
    )
    assert fetched.status_code == 200
    assert fetched.json() == created.json()
    assert listed.status_code == 200
    assert {item["integrated_project_id"] for item in listed.json()["projects"]} == {
        project_id,
        second_id,
    }
    assert attached.status_code == 200
    assert attached.json()["integrated_project_id"] == second_id

    app.state.integrated_project_archive_gateway = None
    old_projects = client.get("/api/v1/projects")
    assert old_projects.status_code == 200
    assert {item["project_id"] for item in old_projects.json()["projects"]} == {
        "novel-alpha",
        "novel-beta",
    }


def test_archive_only_combined_create_attach_archive_and_move(
    integrated_api: tuple[FastAPI, TestClient, IntegratedProjectRegistry],
    tmp_path: Path,
    project_factory: Callable[..., Path],
) -> None:
    app, client, registry = integrated_api
    gateway, first_root, second_root, first_uuid, second_uuid = _archive_fixture(
        tmp_path
    )
    app.state.integrated_project_archive_gateway = gateway
    project_factory("novel-combined")
    project_factory("novel-attach")
    project_factory("novel-new-attach")

    archive_only = client.post(
        "/api/v1/integrated-projects",
        json={
            "archive_root_path": str(first_root),
            "archive_project_uuid": first_uuid,
        },
    )
    combined = client.post(
        "/api/v1/integrated-projects",
        json={
            "novel_slug": "novel-combined",
            "archive_root_path": str(first_root),
            "archive_project_uuid": second_uuid,
        },
    )
    novel_only = client.post(
        "/api/v1/integrated-projects", json={"novel_slug": "novel-attach"}
    )
    archive_id = archive_only.json()["integrated_project_id"]
    novel_id = novel_only.json()["integrated_project_id"]
    attach_novel_response = client.post(
        f"/api/v1/integrated-projects/{archive_id}/attach-novel",
        json={"novel_slug": "novel-new-attach"},
    )
    attach_archive_response = client.post(
        f"/api/v1/integrated-projects/{novel_id}/attach-archive",
        json={
            "archive_root_path": str(second_root),
            "archive_project_uuid": second_uuid,
        },
    )
    assert archive_only.status_code == 201
    assert archive_only.json()["archive_project_uuid"] == first_uuid
    assert archive_only.json()["archive_workspace_id"]
    assert combined.status_code == 201
    assert combined.json()["novel_slug"] == "novel-combined"
    assert combined.json()["archive_project_uuid"] == second_uuid
    assert "archive_root_path" not in combined.json()
    assert attach_novel_response.status_code == 200
    assert attach_novel_response.json()["novel_slug"] == "novel-new-attach"
    assert attach_archive_response.status_code == 200
    workspace_id = attach_archive_response.json()["archive_workspace_id"]
    assert attach_archive_response.json()["archive_project_uuid"] == second_uuid

    moved_root = tmp_path / "archive-allowed" / "workspace-moved"
    moved_root.mkdir()
    gateway.projects[moved_root.resolve()] = {first_uuid, second_uuid}
    moved = client.post(
        f"/api/v1/integrated-projects/archive-workspaces/{workspace_id}/move",
        json={"archive_root_path": str(moved_root)},
    )
    assert moved.status_code == 200
    assert moved.json() == {"archive_workspace_id": workspace_id}
    assert registry.get_workspace(workspace_id).root_path == os.path.normcase(
        str(moved_root.resolve())
    )
    assert (
        client.get(f"/api/v1/integrated-projects/{novel_id}").json()[
            "archive_workspace_id"
        ]
        == workspace_id
    )


def test_create_is_idempotent_and_duplicate_scope_is_conflict(
    integrated_api: tuple[FastAPI, TestClient, IntegratedProjectRegistry],
    tmp_path: Path,
    project_factory: Callable[..., Path],
) -> None:
    app, client, _registry = integrated_api
    gateway, first_root, _second_root, first_uuid, _second_uuid = _archive_fixture(
        tmp_path
    )
    app.state.integrated_project_archive_gateway = gateway
    project_factory("claimed-novel")

    request = {
        "archive_root_path": str(first_root),
        "archive_project_uuid": first_uuid,
    }
    first = client.post("/api/v1/integrated-projects", json=request)
    repeated = client.post("/api/v1/integrated-projects", json=request)
    assert first.status_code == 201
    assert repeated.status_code == 201
    assert (
        repeated.json()["integrated_project_id"]
        == first.json()["integrated_project_id"]
    )

    client.post("/api/v1/integrated-projects", json={"novel_slug": "claimed-novel"})
    duplicate_scope = client.post(
        "/api/v1/integrated-projects",
        json={
            "novel_slug": "claimed-novel",
            "archive_root_path": str(first_root),
            "archive_project_uuid": first_uuid,
        },
    )
    _assert_error_envelope(duplicate_scope, 409, "DEPENDENCY_CONFLICT")


def test_archive_errors_and_gateway_unconfigured_are_mapped(
    integrated_api: tuple[FastAPI, TestClient, IntegratedProjectRegistry],
    tmp_path: Path,
    project_factory: Callable[..., Path],
) -> None:
    app, client, registry = integrated_api
    project_factory("archive-target")
    novel = client.post(
        "/api/v1/integrated-projects", json={"novel_slug": "archive-target"}
    )
    attach = client.post(
        f"/api/v1/integrated-projects/{novel.json()['integrated_project_id']}/attach-archive",
        json={"archive_root_path": str(tmp_path), "archive_project_uuid": str(uuid4())},
    )
    create = client.post(
        "/api/v1/integrated-projects",
        json={"archive_root_path": str(tmp_path), "archive_project_uuid": str(uuid4())},
    )
    _assert_error_envelope(attach, 503, "ARCHIVE_GATEWAY_UNAVAILABLE")
    _assert_error_envelope(create, 503, "ARCHIVE_GATEWAY_UNAVAILABLE")

    seeded = registry.register_archive_project(tmp_path / "old-workspace", str(uuid4()))
    assert seeded.archive_workspace_id is not None
    moved = client.post(
        f"/api/v1/integrated-projects/archive-workspaces/{seeded.archive_workspace_id}/move",
        json={"archive_root_path": str(tmp_path)},
    )
    _assert_error_envelope(moved, 503, "ARCHIVE_GATEWAY_UNAVAILABLE")

    gateway, _first, _second, first_uuid, _second_uuid = _archive_fixture(tmp_path)
    app.state.integrated_project_archive_gateway = gateway
    outside = tmp_path / "outside"
    outside.mkdir()
    rejected_root = client.post(
        "/api/v1/integrated-projects",
        json={
            "archive_root_path": str(outside),
            "archive_project_uuid": first_uuid,
        },
    )
    missing_archive = client.post(
        "/api/v1/integrated-projects",
        json={"archive_root_path": str(_first), "archive_project_uuid": str(uuid4())},
    )
    _assert_error_envelope(rejected_root, 409, "DEPENDENCY_CONFLICT")
    _assert_error_envelope(missing_archive, 404, "NOT_FOUND")

    before = registry.list()
    app.state.integrated_project_archive_gateway = MismatchedIdentityGateway(
        gateway.allowed_roots, gateway.projects
    )
    mismatched_identity = client.post(
        "/api/v1/integrated-projects",
        json={
            "archive_root_path": str(_first),
            "archive_project_uuid": first_uuid,
        },
    )
    _assert_error_envelope(mismatched_identity, 409, "DEPENDENCY_CONFLICT")
    assert registry.list() == before


def test_missing_degraded_and_invalid_novel_references(
    integrated_api: tuple[FastAPI, TestClient, IntegratedProjectRegistry],
    project_factory: Callable[..., Path],
) -> None:
    _app, client, _registry = integrated_api
    project_factory("degraded-novel", story_db_bytes=b"not a sqlite database")

    missing_novel = client.post(
        "/api/v1/integrated-projects", json={"novel_slug": "missing-novel"}
    )
    missing_identity = client.get(f"/api/v1/integrated-projects/{uuid4()}")
    degraded_novel = client.post(
        "/api/v1/integrated-projects", json={"novel_slug": "degraded-novel"}
    )
    invalid_slug = client.post(
        "/api/v1/integrated-projects", json={"novel_slug": "Bad Slug"}
    )
    invalid_identity = client.get("/api/v1/integrated-projects/not-a-uuid")

    _assert_error_envelope(missing_novel, 404, "NOT_FOUND")
    _assert_error_envelope(missing_identity, 404, "NOT_FOUND")
    _assert_error_envelope(degraded_novel, 409, "DEPENDENCY_CONFLICT")
    _assert_error_envelope(invalid_slug, 400, "VALIDATION_ERROR")
    _assert_error_envelope(invalid_identity, 422, "VALIDATION_ERROR")


def test_invalid_payloads_return_422_error_envelope(
    integrated_api: tuple[FastAPI, TestClient, IntegratedProjectRegistry],
) -> None:
    _app, client, _registry = integrated_api
    empty = client.post("/api/v1/integrated-projects", json={})
    incomplete_archive = client.post(
        "/api/v1/integrated-projects",
        json={"archive_root_path": "C:/private/archive"},
    )
    bad_archive_uuid = client.post(
        "/api/v1/integrated-projects",
        json={
            "archive_root_path": "C:/private/archive",
            "archive_project_uuid": "invalid-uuid",
        },
    )
    extra_field = client.post(
        "/api/v1/integrated-projects",
        json={"novel_slug": "valid-slug", "root_path": "ignored"},
    )
    for response in (empty, incomplete_archive, bad_archive_uuid, extra_field):
        _assert_error_envelope(response, 422, "VALIDATION_ERROR")


def test_uninitialized_registry_fails_closed_without_creating_it(
    data_root: Path,
) -> None:
    app = create_app(ApiSettings(data_root=data_root))
    with TestClient(app) as client:
        response = client.get("/api/v1/integrated-projects")

    _assert_error_envelope(response, 503, "INTEGRATED_PROJECT_REGISTRY_UNAVAILABLE")
    assert not (data_root / ".registry" / "registry.sqlite3").exists()
    assert not (data_root / ".registry").exists()


def test_openapi_exposes_separate_routes_public_shape_and_error_envelope(
    integrated_api: tuple[FastAPI, TestClient, IntegratedProjectRegistry],
) -> None:
    _app, client, _registry = integrated_api
    schema = client.get("/openapi.json").json()
    paths = schema["paths"]
    assert "/api/v1/projects" in paths
    assert "/api/v1/integrated-projects" in paths
    assert "/api/v1/integrated-projects/{integrated_project_id}" in paths
    assert "/api/v1/integrated-projects/archive-workspaces/{workspace_id}/move" in paths
    create_schema = schema["components"]["schemas"]["IntegratedProjectCreateRequest"]
    assert set(create_schema["properties"]) == {
        "novel_slug",
        "archive_root_path",
        "archive_project_uuid",
    }
    response_schema = schema["components"]["schemas"]["IntegratedProjectResponse"]
    assert set(response_schema["properties"]) == {
        "integrated_project_id",
        "novel_slug",
        "archive_workspace_id",
        "archive_project_uuid",
        "created_at",
        "updated_at",
    }
    assert "root_path" not in response_schema["properties"]
    documented_error = paths["/api/v1/integrated-projects"]["post"]["responses"]["422"][
        "content"
    ]["application/json"]["schema"]
    assert documented_error["$ref"].endswith("/ErrorEnvelope")
