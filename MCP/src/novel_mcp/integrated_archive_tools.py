from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, cast
from uuid import UUID

from novel_mcp.api_client import ApiClient, project_failure
from novel_mcp.integrated_archive_operations import (
    OPERATIONS,
    OperationInputError,
    normalize_success,
    perform_operation,
)
from novel_mcp.tool_errors import validation_failure
from novel_mcp.tool_support import Handler

Registrar = Callable[..., None]
MCP_RESPONSE_MAX_BYTES = 60 * 1024
_MCP_RESPONSE_ENVELOPE_BYTES = 512


def register_integrated_archive_tools(client: ApiClient, register: Registrar) -> None:
    for operation in OPERATIONS.values():
        handler = _make_handler(client, operation.name)
        register(
            operation.name,
            handler,
            read_only=operation.method == "GET",
            destructive=False,
        )


def _make_handler(client: ApiClient, operation_name: str) -> Handler:
    operation = OPERATIONS[operation_name]
    handler: Handler

    if operation.project_scoped and operation.body_required and operation.path_fields:

        async def handler_id_path_body(
            integrated_project_id: UUID,
            path_params: dict[str, Any],
            body: dict[str, Any],
        ) -> dict[str, Any]:
            return await _call(
                client,
                operation_name,
                integrated_project_id=integrated_project_id,
                path_params=path_params,
                body=body,
            )

        handler = cast(Handler, handler_id_path_body)

    elif operation.project_scoped and operation.body_required:

        async def handler_id_body(
            integrated_project_id: UUID, body: dict[str, Any]
        ) -> dict[str, Any]:
            return await _call(
                client,
                operation_name,
                integrated_project_id=integrated_project_id,
                body=body,
            )

        handler = cast(Handler, handler_id_body)

    elif (
        operation.project_scoped
        and operation.required_query_fields
        and operation.path_fields
    ):

        async def handler_id_path_query(
            integrated_project_id: UUID,
            path_params: dict[str, Any],
            query: dict[str, Any],
        ) -> dict[str, Any]:
            return await _call(
                client,
                operation_name,
                integrated_project_id=integrated_project_id,
                path_params=path_params,
                query=query,
            )

        handler = cast(Handler, handler_id_path_query)

    elif operation.project_scoped and operation.required_query_fields:

        async def handler_id_query_required(
            integrated_project_id: UUID, query: dict[str, Any]
        ) -> dict[str, Any]:
            return await _call(
                client,
                operation_name,
                integrated_project_id=integrated_project_id,
                query=query,
            )

        handler = cast(Handler, handler_id_query_required)

    elif operation.project_scoped and operation.path_fields and operation.query_fields:

        async def handler_id_path_optional_query(
            integrated_project_id: UUID,
            path_params: dict[str, Any],
            query: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            return await _call(
                client,
                operation_name,
                integrated_project_id=integrated_project_id,
                path_params=path_params,
                query=query,
            )

        handler = cast(Handler, handler_id_path_optional_query)

    elif operation.project_scoped and operation.path_fields:

        async def handler_id_path(
            integrated_project_id: UUID, path_params: dict[str, Any]
        ) -> dict[str, Any]:
            return await _call(
                client,
                operation_name,
                integrated_project_id=integrated_project_id,
                path_params=path_params,
            )

        handler = cast(Handler, handler_id_path)

    elif operation.project_scoped and operation.query_fields:

        async def handler_id_optional_query(
            integrated_project_id: UUID, query: dict[str, Any] | None = None
        ) -> dict[str, Any]:
            return await _call(
                client,
                operation_name,
                integrated_project_id=integrated_project_id,
                query=query,
            )

        handler = cast(Handler, handler_id_optional_query)

    elif operation.project_scoped:

        async def handler_id(integrated_project_id: UUID) -> dict[str, Any]:
            return await _call(
                client,
                operation_name,
                integrated_project_id=integrated_project_id,
            )

        handler = cast(Handler, handler_id)

    elif operation.body_required:

        async def handler_body(body: dict[str, Any]) -> dict[str, Any]:
            return await _call(client, operation_name, body=body)

        handler = cast(Handler, handler_body)

    else:

        async def handler_empty() -> dict[str, Any]:
            return await _call(client, operation_name)

        handler = cast(Handler, handler_empty)

    handler.__name__ = operation_name
    return handler


async def _call(
    client: ApiClient,
    operation_name: str,
    *,
    integrated_project_id: UUID | None = None,
    path_params: dict[str, Any] | None = None,
    query: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    try:
        response = await perform_operation(
            client,
            operation_name,
            integrated_project_id=integrated_project_id,
            path_params=path_params,
            query=query,
            body=body,
        )
        result = normalize_success(operation_name, response, integrated_project_id)
    except OperationInputError:
        requested_id = (
            str(integrated_project_id) if integrated_project_id is not None else None
        )
        result = validation_failure(requested_id)
    except Exception as exc:
        requested_id = (
            str(integrated_project_id) if integrated_project_id is not None else None
        )
        result = project_failure(exc, requested_id)
    return _bounded_result(
        result, raw_capture=OPERATIONS[operation_name].binary_response
    )


def _bounded_result(
    result: dict[str, Any], *, raw_capture: bool = False
) -> dict[str, Any]:
    try:
        encoded = json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode(
            "utf-8"
        )
    except TypeError, ValueError:
        return {
            "ok": False,
            "error": {
                "code": "INTERNAL_ERROR",
                "message": "The API returned a response that cannot be encoded.",
                "project_id": None,
                "details": {},
            },
        }
    predicted_wire_bytes = len(encoded) * 2 + _MCP_RESPONSE_ENVELOPE_BYTES
    if predicted_wire_bytes <= MCP_RESPONSE_MAX_BYTES:
        return result
    suggestion = (
        "Use the novel-archive CLI to retrieve the complete raw capture."
        if raw_capture
        else (
            "Request a smaller REST page by reducing limit, item_limit, "
            "byte_budget, or body_chars."
        )
    )
    error = {
        "ok": False,
        "error": {
            "code": "RESPONSE_TOO_LARGE",
            "message": (
                "The complete MCP response exceeds the 60 KiB boundary. " + suggestion
            ),
            "project_id": result.get("project_id"),
            "details": {
                "max_response_bytes": MCP_RESPONSE_MAX_BYTES,
            },
        },
    }
    return error
