from __future__ import annotations

import asyncio
import base64
import re
from typing import Any

import httpx
import pytest

from novel_mcp.api_client import ApiClient, BackendProtocolError, RemoteApiError
from novel_mcp.config import McpSettings
from novel_mcp.integrated_archive_operations import (
    OPERATIONS,
    OperationInputError,
    normalize_success,
    perform_operation,
)
from novel_mcp.integrated_archive_tool_descriptions import (
    INTEGRATED_ARCHIVE_TOOL_DESCRIPTIONS,
)
from novel_mcp.mcp_server import create_server

PROJECT_ID = "00000000-0000-0000-0000-000000000001"
WORKSPACE_ID = "00000000-0000-0000-0000-000000000002"
ARCHIVE_ID = "00000000-0000-0000-0000-000000000003"


def _run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def _archive_response(result: Any) -> dict[str, Any]:
    return {
        "integrated_project_id": PROJECT_ID,
        "workspace_id": WORKSPACE_ID,
        "project_uuid": ARCHIVE_ID,
        "result": result,
    }


def _structured(result: Any) -> dict[str, Any]:
    value = getattr(result, "structured_content", None)
    if isinstance(value, dict):
        return value
    raise AssertionError("MCP result did not contain structured content")


def test_operation_manifest_matches_tools_and_has_fixed_route_templates() -> None:
    assert len(OPERATIONS) == 51
    assert set(OPERATIONS) == set(INTEGRATED_ARCHIVE_TOOL_DESCRIPTIONS)
    for operation in OPERATIONS.values():
        placeholders = set(re.findall(r"\{([^{}]+)\}", operation.path))
        if operation.project_scoped:
            placeholders.discard("integrated_project_id")
        assert placeholders == set(operation.path_fields)
        assert operation.path.startswith("/api/v1/integrated-projects")
        assert "archive_root_path" not in operation.path
        assert (
            operation.body_model is None
            or "archive_root_path" not in operation.body_model
        )
    assert "archive_capture_raw" in OPERATIONS
    assert OPERATIONS["archive_capture_raw"].binary_response is True
    assert "integrated_project_create_archive" not in OPERATIONS
    assert "integrated_project_attach_archive" not in OPERATIONS
    assert "integrated_project_archive_workspace_move" not in OPERATIONS


def test_perform_operation_preserves_cas_method_path_and_body() -> None:
    async def exercise() -> None:
        requests: list[httpx.Request] = []
        request_body = {
            "expected_revision": 7,
            "actor_label": "human",
            "operations": [],
        }

        async def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(
                409,
                json={
                    "error": {
                        "code": "VERSION_CONFLICT",
                        "message": "The curation revision changed.",
                        "project_id": PROJECT_ID,
                        "details": {"expected_revision": 7, "current_revision": 8},
                    }
                },
            )

        client = ApiClient(
            McpSettings("http://api.example"),
            transport=httpx.MockTransport(handler),
        )
        try:
            with pytest.raises(RemoteApiError) as raised:
                await perform_operation(
                    client,
                    "archive_curation_decisions_apply",
                    integrated_project_id=PROJECT_ID,
                    path_params={"curation_id": "curation-8"},
                    body=request_body,
                )
        finally:
            await client.aclose()

        assert raised.value.code == "VERSION_CONFLICT"
        assert raised.value.details == {"expected_revision": 7, "current_revision": 8}
        request = requests[0]
        assert request.method == "POST"
        assert request.url.path == (
            f"/api/v1/integrated-projects/{PROJECT_ID}/archive/curations/curation-8/decisions"
        )
        assert request.read().decode("utf-8") == (
            '{"expected_revision":7,"actor_label":"human","operations":[]}'
        )

    _run(exercise())


def test_operation_rejects_missing_scope_query_and_route_path_inputs() -> None:
    async def exercise() -> None:
        async def handler(_: httpx.Request) -> httpx.Response:
            raise AssertionError("invalid client input must not reach the API")

        client = ApiClient(
            McpSettings("http://api.example"),
            transport=httpx.MockTransport(handler),
        )
        try:
            with pytest.raises(OperationInputError, match="integrated_project_id"):
                await perform_operation(client, "archive_sources_list")
            with pytest.raises(OperationInputError, match="required fields"):
                await perform_operation(
                    client,
                    "archive_semantic_tasks_list",
                    integrated_project_id=PROJECT_ID,
                )
            with pytest.raises(OperationInputError, match="exactly"):
                await perform_operation(
                    client,
                    "archive_capture_get",
                    integrated_project_id=PROJECT_ID,
                    path_params={"capture_id": 7, "path": "C:/private"},
                )
        finally:
            await client.aclose()

    _run(exercise())


def test_novel_only_create_validates_before_sending_to_the_api() -> None:
    async def exercise() -> None:
        requests: list[httpx.Request] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(
                201,
                json={
                    "integrated_project_id": PROJECT_ID,
                    "novel_slug": "novel-a",
                },
            )

        client = ApiClient(
            McpSettings("http://api.example"),
            transport=httpx.MockTransport(handler),
        )
        invalid_bodies = (
            None,
            {},
            {"novel_slug": "novel-a", "extra": True},
            {"novel_slug": "novel-a", "archive_root_path": "C:/private"},
            {
                "novel_slug": "novel-a",
                "archive_project_uuid": "00000000-0000-0000-0000-000000000003",
            },
            {"novel_slug": 17},
            {"novel_slug": None},
            {"novel_slug": ""},
            {"novel_slug": "   "},
        )
        try:
            for body in invalid_bodies:
                with pytest.raises(OperationInputError):
                    await perform_operation(
                        client,
                        "integrated_project_create_novel",
                        body=body,
                    )
            assert requests == []

            payload = await perform_operation(
                client,
                "integrated_project_create_novel",
                body={"novel_slug": "novel-a"},
            )
        finally:
            await client.aclose()

        assert payload["novel_slug"] == "novel-a"
        assert len(requests) == 1
        assert requests[0].method == "POST"
        assert requests[0].url.path == "/api/v1/integrated-projects"
        assert requests[0].read() == b'{"novel_slug":"novel-a"}'

    _run(exercise())


def test_mcp_novel_only_create_rejects_archive_fields_and_accepts_slug() -> None:
    async def exercise() -> None:
        requests: list[httpx.Request] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(
                201,
                json={
                    "integrated_project_id": PROJECT_ID,
                    "novel_slug": "novel-a",
                },
            )

        server = create_server(
            McpSettings("http://api.example"),
            transport=httpx.MockTransport(handler),
        )
        invalid_bodies = (
            {},
            {"novel_slug": "novel-a", "extra": True},
            {"novel_slug": "novel-a", "archive_root_path": "C:/private"},
            {
                "novel_slug": "novel-a",
                "archive_project_uuid": "00000000-0000-0000-0000-000000000003",
            },
            {"novel_slug": 17},
            {"novel_slug": None},
            {"novel_slug": "   "},
        )
        try:
            for body in invalid_bodies:
                result = _structured(
                    await server.call_tool(
                        "integrated_project_create_novel", {"body": body}
                    )
                )
                assert result["ok"] is False
                assert result["error"]["code"] == "VALIDATION_ERROR"
            assert requests == []

            result = _structured(
                await server.call_tool(
                    "integrated_project_create_novel",
                    {"body": {"novel_slug": "novel-a"}},
                )
            )
        finally:
            await server.aclose()

        assert result["ok"] is True
        assert result["data"]["novel_slug"] == "novel-a"
        assert len(requests) == 1
        assert requests[0].method == "POST"
        assert requests[0].url.path == "/api/v1/integrated-projects"
        assert requests[0].read() == b'{"novel_slug":"novel-a"}'


def test_mcp_propagates_foreign_project_not_found_and_backend_unavailable() -> None:
    async def exercise() -> None:
        async def foreign_handler(_: httpx.Request) -> httpx.Response:
            return httpx.Response(
                404,
                json={
                    "error": {
                        "code": "NOT_FOUND",
                        "message": "Resource not found.",
                        "project_id": None,
                        "details": {"resource": "capture"},
                    }
                },
            )

        server = create_server(
            McpSettings("http://api.example"),
            transport=httpx.MockTransport(foreign_handler),
        )
        try:
            result = _structured(
                await server.call_tool(
                    "archive_capture_get",
                    {
                        "integrated_project_id": PROJECT_ID,
                        "path_params": {"capture_id": 99},
                    },
                )
            )
        finally:
            await server.aclose()

        assert result["ok"] is False
        assert result["error"]["code"] == "NOT_FOUND"
        assert result["error"]["project_id"] == PROJECT_ID
        assert result["error"]["details"] == {"resource": "capture"}

        async def unavailable_handler(_: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("private socket detail")

        server = create_server(
            McpSettings("http://api.example"),
            transport=httpx.MockTransport(unavailable_handler),
        )
        try:
            unavailable = _structured(
                await server.call_tool(
                    "archive_source_get",
                    {
                        "integrated_project_id": PROJECT_ID,
                        "path_params": {"source_id": ARCHIVE_ID},
                    },
                )
            )
        finally:
            await server.aclose()
        assert unavailable["error"]["code"] == "BACKEND_UNAVAILABLE"
        assert "private" not in str(unavailable)

    _run(exercise())


def test_mcp_maps_json_route_timeout_to_backend_unavailable() -> None:
    async def exercise() -> None:
        async def handler(_: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("private timeout detail")

        server = create_server(
            McpSettings("http://api.example"),
            transport=httpx.MockTransport(handler),
        )
        try:
            payload = _structured(
                await server.call_tool(
                    "archive_sources_list",
                    {"integrated_project_id": PROJECT_ID},
                )
            )
        finally:
            await server.aclose()

        assert payload["ok"] is False
        assert payload["error"]["code"] == "BACKEND_UNAVAILABLE"
        assert "private timeout detail" not in str(payload)

    _run(exercise())


def test_mcp_preserves_partial_result_and_does_not_join_pages() -> None:
    async def exercise() -> None:
        requests: list[httpx.Request] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(
                200,
                json=_archive_response(
                    {
                        "status": "partial",
                        "items": [{"subject_key": "subject-1"}],
                        "next_item_offset": 1,
                    }
                ),
            )

        server = create_server(
            McpSettings("http://api.example"), transport=httpx.MockTransport(handler)
        )
        try:
            payload = _structured(
                await server.call_tool(
                    "archive_source_snapshot_content_page",
                    {
                        "integrated_project_id": PROJECT_ID,
                        "path_params": {
                            "snapshot_id": "00000000-0000-0000-0000-000000000004"
                        },
                        "query": {
                            "item_offset": 0,
                            "item_limit": 1,
                            "byte_budget": 1024,
                        },
                    },
                )
            )
        finally:
            await server.aclose()

        assert len(requests) == 1
        assert requests[0].url.params["item_offset"] == "0"
        assert payload["ok"] is True
        assert payload["data"]["result"]["status"] == "partial"
        assert payload["data"]["result"]["next_item_offset"] == 1

    _run(exercise())


def test_mcp_enforces_response_budget_without_truncation() -> None:
    async def exercise() -> None:
        async def handler(_: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json=_archive_response({"body": "x" * 60_000, "next_offset": 3}),
            )

        server = create_server(
            McpSettings("http://api.example"), transport=httpx.MockTransport(handler)
        )
        try:
            payload = _structured(
                await server.call_tool(
                    "archive_parse_run_get",
                    {
                        "integrated_project_id": PROJECT_ID,
                        "path_params": {"run_id": "a" * 64},
                        "query": {
                            "limit": 1,
                            "offset": 0,
                            "body_offset": 0,
                            "body_chars": 1000,
                        },
                    },
                )
            )
        finally:
            await server.aclose()

        assert payload["ok"] is False
        assert payload["error"]["code"] == "RESPONSE_TOO_LARGE"
        assert "body" not in payload
        assert "x" * 100 not in str(payload)

    _run(exercise())


def test_mcp_counts_structured_and_text_payloads_toward_total_limit() -> None:
    async def exercise() -> None:
        async def handler(_: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json=_archive_response({"body": "x" * 28_000}),
            )

        server = create_server(
            McpSettings("http://api.example"), transport=httpx.MockTransport(handler)
        )
        try:
            result = await server.call_tool(
                "archive_parse_run_get",
                {
                    "integrated_project_id": PROJECT_ID,
                    "path_params": {"run_id": "a" * 64},
                    "query": {
                        "limit": 1,
                        "offset": 0,
                        "body_offset": 0,
                        "body_chars": 1000,
                    },
                },
            )
        finally:
            await server.aclose()
        assert len(result.model_dump_json().encode("utf-8")) <= 60 * 1024

    _run(exercise())


def test_raw_capture_is_base64_encoded_without_losing_bytes() -> None:
    raw_bytes = b"capture\x00bytes\xff"
    response = normalize_success("archive_capture_raw", raw_bytes, PROJECT_ID)

    assert response["project_id"] == PROJECT_ID
    assert response["data"]["result"]["byte_length"] == len(raw_bytes)
    assert base64.b64decode(response["data"]["result"]["base64"]) == raw_bytes


def test_scoped_mcp_rejects_response_for_different_integrated_project() -> None:
    response = _archive_response({"id": 1})
    response["integrated_project_id"] = "00000000-0000-0000-0000-000000000099"

    with pytest.raises(BackendProtocolError):
        normalize_success("archive_capture_get", response, PROJECT_ID)
