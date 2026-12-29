from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

from novel_mcp.api_client import ApiClient, project_failure
from novel_mcp.config import resolve_settings
from novel_mcp.integrated_archive_operations import (
    OPERATIONS,
    ApiOperation,
    OperationInputError,
    normalize_success,
    perform_operation,
)
from novel_mcp.tool_errors import validation_failure


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="novel-archive")
    parser.add_argument("--api-url", help="Use the configured NovelProduction API URL")
    commands = parser.add_subparsers(dest="operation", required=True)
    for operation in OPERATIONS.values():
        command = commands.add_parser(
            operation.name.replace("_", "-"),
            help=f"{operation.method} {operation.path}",
        )
        command.set_defaults(operation_name=operation.name)
        if operation.project_scoped:
            command.add_argument("--integrated-project-id", required=True)
        if operation.path_fields:
            command.add_argument("--path-params-json", required=True)
        if operation.query_fields:
            command.add_argument(
                "--query-json", required=bool(operation.required_query_fields)
            )
        if operation.body_required:
            body_input = command.add_mutually_exclusive_group(required=True)
            body_input.add_argument("--body-json")
            body_input.add_argument(
                "--body-file",
                help="Read the JSON object from a local file, or '-' for stdin.",
            )
    return parser


def _json_object(raw: str, label: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as exc:
        raise OperationInputError(f"{label} must be valid JSON") from exc
    if not isinstance(value, dict):
        raise OperationInputError(f"{label} must be a JSON object")
    return value


def _request_inputs(
    args: argparse.Namespace, operation: ApiOperation
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
    path_params = None
    if operation.path_fields:
        path_params = _json_object(args.path_params_json, "path params")
    query = None
    if getattr(args, "query_json", None) is not None:
        query = _json_object(args.query_json, "query")
    body = None
    if operation.body_required:
        raw = args.body_json
        if args.body_file is not None:
            if args.body_file == "-":
                raw = sys.stdin.read()
            else:
                try:
                    raw = Path(args.body_file).read_text(encoding="utf-8")
                except OSError as exc:
                    raise OperationInputError("body file could not be read") from exc
        body = _json_object(raw, "body")
    return path_params, query, body


async def run_command(
    args: argparse.Namespace, *, client: ApiClient | None = None
) -> tuple[dict[str, Any], int]:
    operation = OPERATIONS[args.operation_name]
    owned_client = client is None
    selected_client = client or ApiClient(resolve_settings(args.api_url))
    project_id: UUID | None = None
    try:
        if operation.project_scoped:
            try:
                project_id = UUID(args.integrated_project_id)
            except (ValueError, TypeError, AttributeError) as exc:
                raise OperationInputError(
                    "integrated project id must be a UUID"
                ) from exc
        path_params, query, body = _request_inputs(args, operation)
        payload = await perform_operation(
            selected_client,
            operation.name,
            integrated_project_id=project_id,
            path_params=path_params,
            query=query,
            body=body,
        )
        return normalize_success(operation.name, payload, project_id), 0
    except OperationInputError:
        requested_id = str(project_id) if project_id is not None else None
        return validation_failure(requested_id), 2
    except Exception as exc:
        requested_id = str(project_id) if project_id is not None else None
        return project_failure(exc, requested_id), 1
    finally:
        if owned_client:
            await selected_client.aclose()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result, exit_code = asyncio.run(run_command(args))
    sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
