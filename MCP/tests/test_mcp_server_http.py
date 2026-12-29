from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

import novel_mcp.mcp_server as mcp_server
from novel_mcp.config import McpSettings
from novel_mcp.integrated_archive_operations import OPERATIONS
from novel_mcp.mcp_server import (
    ALL_TOOL_NAMES,
    INTEGRATED_ARCHIVE_TOOL_NAMES,
    PHASE1_TOOL_NAMES,
    PHASE2_TOOL_NAMES,
    PHASE3_TOOL_NAMES,
    PROJECT_TOOL_NAMES,
    STYLE_ANALYSIS_TOOL_NAMES,
    create_server,
    parser,
)


def _run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def test_http_server_owns_no_database_and_registers_116_tools() -> None:
    async def transport(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"project_id": "p", "data": {}})

    server = create_server(
        McpSettings("http://api.example"),
        transport=httpx.MockTransport(transport),
    )
    try:
        assert len(ALL_TOOL_NAMES) == 116
        assert len(PROJECT_TOOL_NAMES) == 4
        assert len(PHASE1_TOOL_NAMES) == 23
        assert len(PHASE2_TOOL_NAMES) == 27
        assert len(PHASE3_TOOL_NAMES) == 5
        assert len(STYLE_ANALYSIS_TOOL_NAMES) == 6
        assert len(INTEGRATED_ARCHIVE_TOOL_NAMES) == 51
        assert "project_select" not in server.tool_names()
        tools = {tool.name: tool for tool in _run(server.list_tools())}
        assert set(tools) == ALL_TOOL_NAMES
        assert all(
            bool(
                {"project_id", "integrated_project_id"}
                & set(tools[name].input_schema.get("required", []))
            )
            for name in ALL_TOOL_NAMES
            - {
                "project_list",
                "project_create",
                "integrated_projects_list",
                "integrated_project_create_novel",
            }
        )
        assert "project_id" not in tools["project_create"].input_schema.get(
            "required", []
        )
        assert (
            "integrated_project_id"
            in tools["archive_capture_raw"].input_schema["required"]
        )
        assert (
            "integrated_project_id"
            in tools["integrated_project_get"].input_schema["required"]
        )
        assert "integrated_project_id" not in tools[
            "integrated_project_create_novel"
        ].input_schema.get("required", [])
        for name, operation in OPERATIONS.items():
            required = set(tools[name].input_schema.get("required", []))
            if operation.project_scoped:
                assert "integrated_project_id" in required
            if operation.path_fields:
                assert "path_params" in required
            if operation.body_required:
                assert "body" in required
            if operation.required_query_fields:
                assert "query" in required
    finally:
        _run(server.aclose())


def test_external_start_target_schema_describes_all_target_variants() -> None:
    async def transport(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"project_id": "p", "data": {}})

    server = create_server(
        McpSettings("http://api.example"),
        transport=httpx.MockTransport(transport),
    )
    try:
        tools = {tool.name: tool for tool in _run(server.list_tools())}
        schema = tools["style_analysis_external_start"].input_schema
        target = schema["properties"]["target"]
        variants = target.get("oneOf") or target.get("anyOf")
        assert variants is not None
        assert len(variants) == 3
        required_by_kind: dict[str, set[str]] = {}
        for variant in variants:
            if "$ref" in variant:
                ref_name = variant["$ref"].rsplit("/", 1)[-1]
                variant = schema["$defs"][ref_name]
            kind = variant["properties"]["kind"]["const"]
            required_by_kind[kind] = set(variant["required"])
            assert variant["additionalProperties"] is False
        assert required_by_kind == {
            "document": {"kind", "document_id", "text_revision_id"},
            "reference_work": {"kind", "reference_work_id"},
            "project_episode": {"kind", "episode_id", "draft_id"},
        }
        assert "target" in schema["properties"]
    finally:
        _run(server.aclose())


def test_server_cli_accepts_api_url_and_rejects_database_arguments() -> None:
    args = parser().parse_args(["--api-url", "http://cli:8765"])
    assert args.api_url == "http://cli:8765"

    with pytest.raises(SystemExit):
        parser().parse_args(["--db", "story.db"])


def test_main_preserves_registration_failure_and_closes_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed: list[bool] = []

    async def close(_: Any) -> None:
        closed.append(True)

    def fail_registration(*_: Any, **__: Any) -> None:
        raise ValueError("registration boom")

    monkeypatch.setattr(mcp_server.ApiClient, "aclose", close)
    monkeypatch.setattr(mcp_server, "register_phase1_tools", fail_registration)

    with pytest.raises(ValueError, match="registration boom"):
        mcp_server.main(["--api-url", "http://api.example"])

    assert closed == [True]
