from __future__ import annotations

import asyncio
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from novel_core.integrated_project_registry import IntegratedProjectRegistry
from novel_core.internal_archive_site_acquisition import (
    acquire_site_sources as core_acquire_site_sources,
)
from novel_core.internal_archive_source_store import internal_archive_workspace_path

from novel_api.app import create_app
from novel_api.config import ApiSettings
from novel_api.routes import integrated_archive_sources

PROJECT_BODY = "phase5b fixture story body for deterministic classification"
THREAD_URL = "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/99/12345/"
ARTICLE_URL = "https://yarucha.blog.fc2.com/blog-entry-9.html"
THREAD_HTML = f"""<html><head><meta charset="utf-8"></head><body><dl>
<dt>10 名前：作者 ◆phase5b ：2024/01/02(火) 03:04:05 ID:fixture</dt>
<dd>{PROJECT_BODY}</dd></dl></body></html>"""
ARTICLE_HTML = f"""<html><head><meta charset="utf-8"></head><body><div class="aa"><dl>
<dt>10 名前：作者 ◆phase5b ：2024/01/02(火) 03:04:05 ID:fixture</dt>
<dd>{PROJECT_BODY}</dd></dl></div></body></html>"""


def _archive_workspace(root: Path, archive_id: str) -> Path:
    root.mkdir(parents=True)
    with closing(sqlite3.connect(root / "archive.sqlite3")) as connection:
        with connection:
            connection.execute(
                """CREATE TABLE projects (
                       id TEXT PRIMARY KEY,
                       name TEXT NOT NULL CHECK (length(trim(name)) > 0),
                       created_at TEXT NOT NULL
                   )"""
            )
            connection.execute(
                "INSERT INTO projects VALUES (?, ?, ?)",
                (archive_id, "phase5b fixture", "2026-12-29T00:00:00+00:00"),
            )
            connection.execute("PRAGMA user_version = 7")
    return root


def _mcp_result(
    app: Any,
    operation_name: str,
    *,
    integrated_project_id: str,
    path_params: dict[str, Any] | None = None,
    query: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    expected_error_code: str | None = None,
) -> Any:
    async def call() -> Any:
        from novel_mcp.api_client import ApiClient, RemoteApiError
        from novel_mcp.config import McpSettings
        from novel_mcp.integrated_archive_operations import (
            normalize_success,
            perform_operation,
        )

        client = ApiClient(
            McpSettings("http://fixture-api"),
            transport=httpx.ASGITransport(app=app),
        )
        try:
            try:
                payload = await perform_operation(
                    client,
                    operation_name,
                    integrated_project_id=integrated_project_id,
                    path_params=path_params,
                    query=query,
                    body=body,
                )
            except RemoteApiError as exc:
                if exc.code == expected_error_code:
                    return exc.code
                raise AssertionError(
                    f"{operation_name}: {exc.code} {exc.details}"
                ) from exc
            data = normalize_success(operation_name, payload, integrated_project_id)[
                "data"
            ]
            return data.get("result", data)
        finally:
            await client.aclose()

    return asyncio.run(call())


def test_phase5b_mcp_client_uses_fixture_api_for_full_archive_chain(
    tmp_path: Path,
    data_root: Path,
    project_factory,
    monkeypatch,
) -> None:
    mcp_source = Path(__file__).resolve().parents[2] / "MCP" / "src"
    sys.path.insert(0, str(mcp_source))
    monkeypatch.setenv("NOVEL_LOG_ENABLED", "0")
    monkeypatch.setenv("NOVEL_LOG_DIR", str(tmp_path / "client-logs"))

    novel_slug = "phase5b-fixture"
    project_factory(novel_slug)
    with closing(sqlite3.connect(data_root / novel_slug / "story.db")) as connection:
        connection.execute("UPDATE works SET slug = ?", (novel_slug,))
        connection.commit()

    archive_root = tmp_path / "archive-root"
    archive_root.mkdir()
    archive_id = str(uuid4())
    workspace = _archive_workspace(archive_root / "workspace", archive_id)

    def transport(request: httpx.Request) -> httpx.Response:
        content = (
            THREAD_HTML if request.url.host == "jbbs.shitaraba.net" else ARTICLE_HTML
        )
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            stream=httpx.ByteStream(content.encode("utf-8")),
            request=request,
        )

    def mocked_site_acquisition(
        seed_urls,
        store,
        *,
        max_targets=100,
        owner_project_uuid=None,
    ):
        return core_acquire_site_sources(
            seed_urls,
            store,
            max_targets=max_targets,
            owner_project_uuid=owner_project_uuid,
            transport_factory=lambda: httpx.MockTransport(transport),
            address_resolver=lambda _host, _port: ("93.184.216.34",),
        )

    monkeypatch.setattr(
        integrated_archive_sources, "acquire_site_sources", mocked_site_acquisition
    )

    registry = IntegratedProjectRegistry(data_root)
    registry.initialize()
    app = create_app(
        ApiSettings(
            data_root=data_root,
            archive_workspace_roots=(archive_root,),
        )
    )
    from novel_mcp.integrated_archive_operations import OPERATIONS

    api_paths = app.openapi()["paths"]
    for operation in OPERATIONS.values():
        assert operation.path in api_paths, operation.name
        assert operation.method.lower() in api_paths[operation.path], operation.name

    with TestClient(app) as registry_client:
        registered = registry_client.post(
            "/api/v1/integrated-projects",
            json={
                "novel_slug": novel_slug,
                "archive_root_path": str(workspace),
                "archive_project_uuid": archive_id,
            },
        )
        assert registered.status_code == 201, registered.text
        project_id = registered.json()["integrated_project_id"]

    workspace_state_path = internal_archive_workspace_path(
        data_root, str(registry.get(project_id).archive_workspace_id)
    )
    assert not workspace_state_path.exists()
    read_before_initialize = _mcp_result(
        app,
        "archive_sources_list",
        integrated_project_id=project_id,
        expected_error_code="ARCHIVE_INITIALIZATION_REQUIRED",
    )
    assert read_before_initialize == "ARCHIVE_INITIALIZATION_REQUIRED"
    assert not workspace_state_path.exists()

    initialized = _mcp_result(
        app, "archive_initialize", integrated_project_id=project_id
    )
    assert "source-store" in initialized["initialized_stores"]

    acquired = _mcp_result(
        app,
        "archive_sources_discover",
        integrated_project_id=project_id,
        body={"seed_urls": [THREAD_URL, ARTICLE_URL], "max_targets": 0},
    )
    captures = [item["stored"]["capture"]["capture_id"] for item in acquired["items"]]
    parsed = [
        _mcp_result(
            app,
            "archive_capture_parse",
            integrated_project_id=project_id,
            path_params={"capture_id": capture_id},
            body={"encoding_override": None},
        )
        for capture_id in captures
    ]
    thread_run = next(
        item["run_id"] for item in parsed if item["page_kind"] == "thread"
    )
    article_run = next(
        item["run_id"] for item in parsed if item["page_kind"] == "aggregator_article"
    )

    author = _mcp_result(
        app,
        "archive_author_identity_create",
        integrated_project_id=project_id,
        body={
            "label": "fixture author",
            "configured_by": "user",
            "evidence": "fixture author trip",
            "trip_aliases": ["◆phase5b"],
            "cap_aliases": [],
        },
    )
    matching = _mcp_result(
        app,
        "archive_matching_run_create",
        integrated_project_id=project_id,
        body={
            "thread_parse_run_ids": [thread_run],
            "article_parse_run_ids": [article_run],
        },
    )
    classification = _mcp_result(
        app,
        "archive_classification_run_create",
        integrated_project_id=project_id,
        body={
            "author_identity_id": author["identity_id"],
            "matching_run_id": matching["run_id"],
            "article_coverage": "complete",
        },
    )
    subject_key = classification["posts"][0]["subject_key"]
    task = _mcp_result(
        app,
        "archive_semantic_tasks_create",
        integrated_project_id=project_id,
        body={
            "classification_run_id": classification["run_id"],
            "subject_keys": [subject_key],
            "context_window": 0,
        },
    )[0]
    task_detail = _mcp_result(
        app,
        "archive_semantic_task_get",
        integrated_project_id=project_id,
        path_params={"task_id": task["task_id"]},
        query={"classification_run_id": classification["run_id"]},
    )
    evidence = next(
        item for item in task_detail["context"] if item["relation"] == "target"
    )
    result = _mcp_result(
        app,
        "archive_semantic_results_submit",
        integrated_project_id=project_id,
        body={
            "classification_run_id": classification["run_id"],
            "results": [
                {
                    "task_id": task["task_id"],
                    "task_fingerprint": task["task_fingerprint"],
                    "work_belonging": "target",
                    "work_reason": "fixture body matches",
                    "post_kind": "main",
                    "kind_reason": "fixture body is a main post",
                    "evidence_refs": [
                        {
                            "parse_run_id": evidence["parse_run_id"],
                            "post_ordinal": evidence["post_ordinal"],
                        }
                    ],
                    "actor_label": "fixture-agent",
                    "agent_profile": task["agent_profile"],
                }
            ],
        },
    )[0]
    curation = _mcp_result(
        app,
        "archive_curation_create",
        integrated_project_id=project_id,
        body={
            "classification_run_id": classification["run_id"],
            "semantic_results": [
                {
                    "task_id": task["task_id"],
                    "result_id": result["result_id"],
                    "revision": result["revision"],
                }
            ],
        },
    )
    candidate = _mcp_result(
        app,
        "archive_curation_candidates_list",
        integrated_project_id=project_id,
        path_params={"curation_id": curation["curation_id"]},
    )["items"][0]
    _mcp_result(
        app,
        "archive_curation_decisions_apply",
        integrated_project_id=project_id,
        path_params={"curation_id": curation["curation_id"]},
        body={
            "expected_revision": 0,
            "actor_label": "human",
            "operations": [
                {
                    "subject_key": subject_key,
                    "decision": "adopt",
                    "reason": "fixture candidate accepted",
                    "evidence_refs": [
                        {
                            "parse_run_id": candidate["observations"][0][
                                "parse_run_id"
                            ],
                            "post_ordinal": candidate["observations"][0][
                                "post_ordinal"
                            ],
                        }
                    ],
                }
            ],
        },
    )
    snapshot = _mcp_result(
        app,
        "archive_curation_snapshot_create",
        integrated_project_id=project_id,
        path_params={"curation_id": curation["curation_id"]},
        body={"expected_revision": 1, "ordered_subject_keys": [subject_key]},
    )
    restored = _mcp_result(
        app,
        "archive_episode_restore_create",
        integrated_project_id=project_id,
        body={
            "curation_id": curation["curation_id"],
            "snapshot_id": snapshot["snapshot_id"],
            "manual_match_revision": 0,
            "episodes": [
                {
                    "episode_key": "fixture-episode",
                    "episode_order": 1,
                    "order_state": "confirmed",
                    "title": "fixture episode",
                    "title_state": "specified",
                    "subject_keys": [subject_key],
                    "article_refs": [],
                }
            ],
            "items": [
                {
                    "subject_key": subject_key,
                    "parse_run_id": candidate["observations"][0]["parse_run_id"],
                    "post_ordinal": candidate["observations"][0]["post_ordinal"],
                    "role": "main",
                    "section": "main",
                    "body_inclusion": "included",
                    "reason": "fixture body included",
                }
            ],
        },
    )
    page = _mcp_result(
        app,
        "archive_episode_export_page",
        integrated_project_id=project_id,
        path_params={"restore_id": restored["restore_id"], "episode_id": 1},
        query={"revision": restored["revision"], "item_limit": 1},
    )
    assert page["items"]
    source_snapshot = _mcp_result(
        app,
        "archive_source_snapshot_capture",
        integrated_project_id=project_id,
        body={
            "restore_id": restored["restore_id"],
            "restore_revision": restored["revision"],
            "episode_id": 1,
        },
    )
    content_page = _mcp_result(
        app,
        "archive_source_snapshot_content_page",
        integrated_project_id=project_id,
        path_params={"snapshot_id": source_snapshot["snapshot_id"]},
        query={"item_limit": 1},
    )
    assert content_page["items"]

    with TestClient(app) as novel_client:
        chapter = novel_client.post(
            f"/api/v1/projects/{novel_slug}/chapters", json={"title": "fixture chapter"}
        )
        assert chapter.status_code == 201, chapter.text
        episode = novel_client.post(
            f"/api/v1/projects/{novel_slug}/chapters/{chapter.json()['data']['id']}/episodes",
            json={"title": "fixture target"},
        )
        assert episode.status_code == 201, episode.text
        draft = novel_client.post(
            f"/api/v1/projects/{novel_slug}/episodes/{episode.json()['data']['id']}/drafts",
            json={"html": "<p>existing draft</p>"},
        )
        assert draft.status_code == 201, draft.text

    adoption = _mcp_result(
        app,
        "archive_source_snapshot_adopt",
        integrated_project_id=project_id,
        path_params={"snapshot_id": source_snapshot["snapshot_id"]},
        body={
            "episode_id": episode.json()["data"]["id"],
            "expected_draft_id": draft.json()["data"]["id"],
            "expected_revision": 1,
            "reason": "fixture adoption",
        },
    )
    assert adoption["snapshot_id"] == source_snapshot["snapshot_id"]
    adoptions = _mcp_result(
        app, "archive_source_adoptions_list", integrated_project_id=project_id
    )
    assert adoptions[0] == 1
