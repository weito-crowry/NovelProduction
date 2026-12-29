from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote
from uuid import UUID

from novel_mcp.api_client import ApiClient, BackendProtocolError

INTEGRATED_PROJECTS_PREFIX = "/api/v1/integrated-projects"
ARCHIVE_PREFIX = f"{INTEGRATED_PROJECTS_PREFIX}/{{integrated_project_id}}/archive"
NOVEL_ONLY_CREATE_OPERATION = "integrated_project_create_novel"


@dataclass(frozen=True, slots=True)
class ApiOperation:
    name: str
    method: str
    path: str
    path_fields: tuple[str, ...] = ()
    query_fields: tuple[str, ...] = ()
    required_query_fields: tuple[str, ...] = ()
    body_required: bool = False
    body_model: str | None = None
    project_scoped: bool = False
    binary_response: bool = False


def _archive(
    name: str,
    method: str,
    suffix: str,
    *,
    path_fields: tuple[str, ...] = (),
    query_fields: tuple[str, ...] = (),
    required_query_fields: tuple[str, ...] = (),
    body_model: str | None = None,
    binary_response: bool = False,
) -> ApiOperation:
    return ApiOperation(
        name=f"archive_{name}",
        method=method,
        path=f"{ARCHIVE_PREFIX}{suffix}",
        path_fields=path_fields,
        query_fields=query_fields,
        required_query_fields=required_query_fields,
        body_required=body_model is not None,
        body_model=body_model,
        project_scoped=True,
        binary_response=binary_response,
    )


_OPERATIONS = (
    ApiOperation("integrated_projects_list", "GET", INTEGRATED_PROJECTS_PREFIX),
    ApiOperation(
        "integrated_project_get",
        "GET",
        f"{INTEGRATED_PROJECTS_PREFIX}/{{integrated_project_id}}",
        project_scoped=True,
    ),
    ApiOperation(
        "integrated_project_create_novel",
        "POST",
        INTEGRATED_PROJECTS_PREFIX,
        body_required=True,
        body_model="IntegratedProjectCreateRequest (client allowlist: novel_slug only)",
    ),
    ApiOperation(
        "integrated_project_attach_novel",
        "POST",
        f"{INTEGRATED_PROJECTS_PREFIX}/{{integrated_project_id}}/attach-novel",
        body_required=True,
        body_model="IntegratedProjectAttachNovelRequest",
        project_scoped=True,
    ),
    _archive("initialize", "POST", "/initialize"),
    _archive("sources_list", "GET", "/sources", query_fields=("limit", "offset")),
    _archive("source_get", "GET", "/sources/{source_id}", path_fields=("source_id",)),
    _archive(
        "captures_list",
        "GET",
        "/captures",
        query_fields=("source_id", "limit", "offset"),
    ),
    _archive(
        "capture_get", "GET", "/captures/{capture_id}", path_fields=("capture_id",)
    ),
    _archive(
        "capture_raw",
        "GET",
        "/captures/{capture_id}/raw",
        path_fields=("capture_id",),
        binary_response=True,
    ),
    _archive(
        "source_acquire_http",
        "POST",
        "/sources/acquire-http",
        body_model="HttpAcquireRequest",
    ),
    _archive(
        "source_acquire_local",
        "POST",
        "/sources/acquire-local",
        body_model="LocalAcquireRequest",
    ),
    _archive(
        "sources_discover",
        "POST",
        "/sources/discover",
        body_model="SiteDiscoveryRequest",
    ),
    _archive(
        "capture_parse",
        "POST",
        "/captures/{capture_id}/parse",
        path_fields=("capture_id",),
        body_model="ParseCaptureRequest",
    ),
    _archive("parse_runs_list", "GET", "/parse-runs", query_fields=("limit", "offset")),
    _archive(
        "parse_run_get",
        "GET",
        "/parse-runs/{run_id}",
        path_fields=("run_id",),
        query_fields=("limit", "offset", "body_offset", "body_chars"),
    ),
    _archive(
        "author_identity_create",
        "POST",
        "/author-identities",
        body_model="AuthorIdentityCreateRequest",
    ),
    _archive(
        "author_identities_list",
        "GET",
        "/author-identities",
        query_fields=("limit", "offset"),
    ),
    _archive(
        "author_identity_get",
        "GET",
        "/author-identities/{identity_id}",
        path_fields=("identity_id",),
    ),
    _archive(
        "matching_run_create",
        "POST",
        "/matching-runs",
        body_model="MatchingRunCreateRequest",
    ),
    _archive(
        "matching_runs_list",
        "GET",
        "/matching-runs",
        query_fields=("limit", "offset"),
    ),
    _archive(
        "matching_run_get",
        "GET",
        "/matching-runs/{run_id}",
        path_fields=("run_id",),
    ),
    _archive(
        "classification_run_create",
        "POST",
        "/classification-runs",
        body_model="ClassificationRunCreateRequest",
    ),
    _archive(
        "classification_runs_list",
        "GET",
        "/classification-runs",
        query_fields=("limit", "offset"),
    ),
    _archive(
        "classification_run_get",
        "GET",
        "/classification-runs/{run_id}",
        path_fields=("run_id",),
    ),
    _archive(
        "semantic_tasks_create",
        "POST",
        "/semantic-tasks",
        body_model="SemanticTaskCreateRequest",
    ),
    _archive(
        "semantic_tasks_list",
        "GET",
        "/semantic-tasks",
        query_fields=("classification_run_id", "limit", "offset"),
        required_query_fields=("classification_run_id",),
    ),
    _archive(
        "semantic_task_get",
        "GET",
        "/semantic-tasks/{task_id}",
        path_fields=("task_id",),
        query_fields=("classification_run_id", "body_offset", "body_chars"),
        required_query_fields=("classification_run_id",),
    ),
    _archive(
        "semantic_results_submit",
        "POST",
        "/semantic-results",
        body_model="SemanticResultsSubmitRequest",
    ),
    _archive(
        "semantic_results_list",
        "GET",
        "/semantic-results",
        query_fields=("classification_run_id", "task_id", "limit", "offset"),
        required_query_fields=("classification_run_id",),
    ),
    _archive(
        "curation_create",
        "POST",
        "/curations",
        body_model="CurationCreateRequest",
    ),
    _archive("curations_list", "GET", "/curations", query_fields=("limit", "offset")),
    _archive(
        "curation_get",
        "GET",
        "/curations/{curation_id}",
        path_fields=("curation_id",),
    ),
    _archive(
        "curation_candidates_list",
        "GET",
        "/curations/{curation_id}/candidates",
        path_fields=("curation_id",),
        query_fields=("limit", "offset"),
    ),
    _archive(
        "curation_candidate_history",
        "GET",
        "/curations/{curation_id}/candidates/{subject_key}/history",
        path_fields=("curation_id", "subject_key"),
        query_fields=("limit", "offset"),
    ),
    _archive(
        "curation_decisions_apply",
        "POST",
        "/curations/{curation_id}/decisions",
        path_fields=("curation_id",),
        body_model="CurationDecisionsApplyRequest",
    ),
    _archive(
        "manual_match_decisions_apply",
        "POST",
        "/curations/{curation_id}/manual-match-decisions",
        path_fields=("curation_id",),
        body_model="ManualMatchDecisionsApplyRequest",
    ),
    _archive(
        "manual_match_resolution_get",
        "GET",
        "/curations/{curation_id}/manual-matches/{article_parse_run_id}/{article_post_ordinal}",
        path_fields=("curation_id", "article_parse_run_id", "article_post_ordinal"),
        query_fields=("manual_revision",),
    ),
    _archive(
        "manual_match_history",
        "GET",
        "/curations/{curation_id}/manual-matches/{article_parse_run_id}/{article_post_ordinal}/history",
        path_fields=("curation_id", "article_parse_run_id", "article_post_ordinal"),
        query_fields=("limit", "offset"),
    ),
    _archive(
        "curation_snapshot_create",
        "POST",
        "/curations/{curation_id}/snapshots",
        path_fields=("curation_id",),
        body_model="CurationSnapshotCreateRequest",
    ),
    _archive(
        "curation_snapshots_list",
        "GET",
        "/curations/{curation_id}/snapshots",
        path_fields=("curation_id",),
        query_fields=("limit", "offset"),
    ),
    _archive(
        "curation_snapshot_get",
        "GET",
        "/curation-snapshots/{snapshot_id}",
        path_fields=("snapshot_id",),
    ),
    _archive(
        "episode_restore_create",
        "POST",
        "/episode-restores",
        body_model="EpisodeRestoreCreateRequest",
    ),
    _archive(
        "episode_restore_get",
        "GET",
        "/episode-restores/{restore_id}",
        path_fields=("restore_id",),
        query_fields=("revision",),
        required_query_fields=("revision",),
    ),
    _archive(
        "episode_export_page",
        "GET",
        "/episode-restores/{restore_id}/episodes/{episode_id}/page",
        path_fields=("restore_id", "episode_id"),
        query_fields=(
            "revision",
            "item_offset",
            "body_offset",
            "item_limit",
            "byte_budget",
        ),
        required_query_fields=("revision",),
    ),
    _archive(
        "source_snapshot_capture",
        "POST",
        "/source-snapshots",
        body_model="SourceSnapshotCaptureRequest",
    ),
    _archive(
        "source_snapshots_list",
        "GET",
        "/source-snapshots",
        query_fields=("limit", "offset"),
    ),
    _archive(
        "source_snapshot_content_page",
        "GET",
        "/source-snapshots/{snapshot_id}/content",
        path_fields=("snapshot_id",),
        query_fields=("item_offset", "body_offset", "item_limit", "byte_budget"),
    ),
    _archive(
        "source_snapshot_get",
        "GET",
        "/source-snapshots/{snapshot_id}",
        path_fields=("snapshot_id",),
    ),
    _archive(
        "source_snapshot_adopt",
        "POST",
        "/source-snapshots/{snapshot_id}/adopt",
        path_fields=("snapshot_id",),
        body_model="SourceSnapshotAdoptRequest",
    ),
    _archive(
        "source_adoptions_list",
        "GET",
        "/source-adoptions",
        query_fields=("limit", "offset"),
    ),
)

OPERATIONS = {operation.name: operation for operation in _OPERATIONS}
PROJECT_SCOPED_OPERATION_NAMES = frozenset(
    name for name, operation in OPERATIONS.items() if operation.project_scoped
)


class OperationInputError(ValueError):
    pass


def _validate_operation_inputs(
    operation: ApiOperation,
    *,
    integrated_project_id: str | UUID | None,
    path_params: dict[str, Any] | None,
    query: dict[str, Any] | None,
    body: dict[str, Any] | None,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    if operation.project_scoped:
        if integrated_project_id is None:
            raise OperationInputError("integrated_project_id is required")
        try:
            project_id = str(UUID(str(integrated_project_id)))
        except (ValueError, TypeError, AttributeError) as exc:
            raise OperationInputError("integrated_project_id must be a UUID") from exc
    else:
        if integrated_project_id is not None:
            raise OperationInputError("this operation does not accept a project id")
        project_id = ""

    supplied_path: dict[str, Any] = {} if path_params is None else path_params
    if set(supplied_path) != set(operation.path_fields):
        raise OperationInputError(
            "path_params must contain exactly: " + ", ".join(operation.path_fields)
        )
    for value in supplied_path.values():
        if (
            isinstance(value, bool)
            or not isinstance(value, (str, int))
            or not str(value)
            or str(value) in {".", ".."}
            or any(character in str(value) for character in ("/", "\\", "\x00"))
        ):
            raise OperationInputError("path parameter is invalid")

    supplied_query: dict[str, Any] = {} if query is None else query
    if set(supplied_query) - set(operation.query_fields):
        raise OperationInputError("query contains unsupported fields")
    if set(operation.required_query_fields) - set(supplied_query):
        raise OperationInputError("query is missing required fields")
    if any(
        value is not None and not isinstance(value, (str, int, float, bool))
        for value in supplied_query.values()
    ):
        raise OperationInputError("query values must be JSON scalar values")

    if operation.body_required and body is None:
        raise OperationInputError("body is required")
    if not operation.body_required and body is not None:
        raise OperationInputError("this operation does not accept a body")
    if body is not None and not isinstance(body, dict):
        raise OperationInputError("body must be a JSON object")
    if operation.name == NOVEL_ONLY_CREATE_OPERATION:
        if body is None or set(body) != {"novel_slug"}:
            raise OperationInputError("body must contain only novel_slug")
        novel_slug = body["novel_slug"]
        if not isinstance(novel_slug, str) or not novel_slug.strip():
            raise OperationInputError("novel_slug must be a non-empty string")
    return project_id, supplied_path, supplied_query


async def perform_operation(
    client: ApiClient,
    operation_name: str,
    *,
    integrated_project_id: str | UUID | None = None,
    path_params: dict[str, Any] | None = None,
    query: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
) -> Any:
    operation = OPERATIONS.get(operation_name)
    if operation is None:
        raise OperationInputError("unknown operation")
    project_id, supplied_path, supplied_query = _validate_operation_inputs(
        operation,
        integrated_project_id=integrated_project_id,
        path_params=path_params,
        query=query,
        body=body,
    )
    values: dict[str, Any] = {"integrated_project_id": project_id}
    values.update(supplied_path)
    route = operation.path
    for name in ("integrated_project_id", *operation.path_fields):
        placeholder = "{" + name + "}"
        if placeholder in route:
            route = route.replace(placeholder, quote(str(values[name]), safe=""))
    if operation.binary_response:
        return await client.request_bytes(
            operation.method, route, params=supplied_query
        )
    return await client.request_json(
        operation.method,
        route,
        params=supplied_query,
        json_body=body,
    )


def normalize_success(
    operation_name: str,
    payload: Any,
    integrated_project_id: str | UUID | None,
) -> dict[str, Any]:
    operation = OPERATIONS[operation_name]
    if operation.project_scoped:
        if integrated_project_id is None:
            raise BackendProtocolError
        project_id = str(UUID(str(integrated_project_id)))
        if operation.binary_response:
            if not isinstance(payload, bytes):
                raise BackendProtocolError
            data: Any = {
                "integrated_project_id": project_id,
                "result": {
                    "byte_length": len(payload),
                    "base64": base64.b64encode(payload).decode("ascii"),
                },
            }
        else:
            if (
                not isinstance(payload, Mapping)
                or payload.get("integrated_project_id") != project_id
            ):
                raise BackendProtocolError
            data = dict(payload)
        return {"ok": True, "project_id": project_id, "data": data}
    return {"ok": True, "data": payload}
