from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from novel_mcp import archive_cli
from novel_mcp.api_client import ApiClient
from novel_mcp.config import McpSettings

PROJECT_ID = "00000000-0000-0000-0000-000000000001"


def _run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def test_cli_requires_explicit_project_and_operation_request_shape() -> None:
    parser = archive_cli.build_parser()
    commands = next(
        action
        for action in parser._actions
        if isinstance(action, __import__("argparse")._SubParsersAction)
    )
    assert set(commands.choices) == {
        operation.name.replace("_", "-")
        for operation in archive_cli.OPERATIONS.values()
    }
    for operation in archive_cli.OPERATIONS.values():
        command_options = {
            option
            for action in commands.choices[operation.name.replace("_", "-")]._actions
            for option in action.option_strings
        }
        assert (
            "--integrated-project-id" in command_options
        ) == operation.project_scoped
        assert ("--path-params-json" in command_options) == bool(operation.path_fields)
        assert ("--query-json" in command_options) == bool(operation.query_fields)
        assert ("--body-json" in command_options) == operation.body_required

    with pytest.raises(SystemExit):
        parser.parse_args(["archive-source-acquire-http", "--body-json", '{"url":"x"}'])

    args = parser.parse_args(
        [
            "archive-source-acquire-http",
            "--integrated-project-id",
            PROJECT_ID,
            "--body-json",
            '{"url":"https://example.invalid/thread/1"}',
        ]
    )
    assert args.operation_name == "archive_source_acquire_http"

    with pytest.raises(SystemExit):
        parser.parse_args(
            ["archive-episode-restore-get", "--integrated-project-id", PROJECT_ID]
        )


def test_cli_emits_json_and_forwards_fixed_route_and_json_body(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "integrated_project_id": PROJECT_ID,
                "workspace_id": "00000000-0000-0000-0000-000000000002",
                "project_uuid": "00000000-0000-0000-0000-000000000003",
                "result": {"status": "partial", "capture_id": 4},
            },
        )

    client = ApiClient(
        McpSettings("http://api.example"), transport=httpx.MockTransport(handler)
    )
    monkeypatch.setattr(archive_cli, "ApiClient", lambda _settings: client)
    exit_code = archive_cli.main(
        [
            "--api-url",
            "http://api.example",
            "archive-source-acquire-http",
            "--integrated-project-id",
            PROJECT_ID,
            "--body-json",
            '{"url":"https://example.invalid/thread/1"}',
        ]
    )
    assert exit_code == 0
    assert requests[0].method == "POST"
    assert requests[0].url.path == (
        f"/api/v1/integrated-projects/{PROJECT_ID}/archive/sources/acquire-http"
    )
    assert json.loads(requests[0].content) == {
        "url": "https://example.invalid/thread/1"
    }
    output = json.loads(capsys.readouterr().out)
    assert output["ok"] is True
    assert output["project_id"] == PROJECT_ID
    assert output["data"]["result"]["status"] == "partial"


def test_novel_only_create_cli_rejects_archive_fields_before_request(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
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

    monkeypatch.setattr(
        archive_cli,
        "ApiClient",
        lambda settings: ApiClient(settings, transport=httpx.MockTransport(handler)),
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
        {"novel_slug": ""},
        {"novel_slug": "   "},
    )
    command = "integrated-project-create-novel"
    with pytest.raises(SystemExit) as missing_body:
        archive_cli.build_parser().parse_args([command])
    assert missing_body.value.code == 2

    for body in invalid_bodies:
        exit_code = archive_cli.main([command, "--body-json", json.dumps(body)])
        output = json.loads(capsys.readouterr().out)
        assert exit_code == 2
        assert output["ok"] is False
        assert output["error"]["code"] == "VALIDATION_ERROR"
    assert requests == []

    exit_code = archive_cli.main([command, "--body-json", '{"novel_slug":"novel-a"}'])
    output = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert output["ok"] is True
    assert output["data"]["novel_slug"] == "novel-a"
    assert len(requests) == 1
    assert requests[0].method == "POST"
    assert requests[0].url.path == "/api/v1/integrated-projects"
    assert requests[0].read() == b'{"novel_slug":"novel-a"}'


def test_cli_preserves_api_error_code_and_exit_status() -> None:
    async def exercise() -> None:
        async def handler(_: httpx.Request) -> httpx.Response:
            return httpx.Response(
                409,
                json={
                    "error": {
                        "code": "VERSION_CONFLICT",
                        "message": "The requested revision is stale.",
                        "project_id": PROJECT_ID,
                        "details": {"expected_revision": 2, "current_revision": 3},
                    }
                },
            )

        client = ApiClient(
            McpSettings("http://api.example"), transport=httpx.MockTransport(handler)
        )
        try:
            args = archive_cli.build_parser().parse_args(
                [
                    "archive-curation-decisions-apply",
                    "--integrated-project-id",
                    PROJECT_ID,
                    "--path-params-json",
                    '{"curation_id":"curation-1"}',
                    "--body-json",
                    '{"expected_revision":2,"actor_label":"human","operations":[]}',
                ]
            )
            payload, exit_code = await archive_cli.run_command(args, client=client)
        finally:
            await client.aclose()

        assert exit_code == 1
        assert payload["ok"] is False
        assert payload["error"]["code"] == "VERSION_CONFLICT"
        assert payload["error"]["details"]["current_revision"] == 3

    _run(exercise())


def test_cli_reads_large_structured_body_from_file(tmp_path: Path) -> None:
    body_path = tmp_path / "restore-request.json"
    body_path.write_text(
        json.dumps(
            {"episodes": [{"episode_key": "e1"}], "items": [{"subject_key": "s1"}]}
        ),
        encoding="utf-8",
    )
    args = archive_cli.build_parser().parse_args(
        [
            "archive-episode-restore-create",
            "--integrated-project-id",
            PROJECT_ID,
            "--body-file",
            str(body_path),
        ]
    )
    path_params, query, body = archive_cli._request_inputs(
        args, archive_cli.OPERATIONS[args.operation_name]
    )
    assert path_params is None
    assert query is None
    assert body == {
        "episodes": [{"episode_key": "e1"}],
        "items": [{"subject_key": "s1"}],
    }
