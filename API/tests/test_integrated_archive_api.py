from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from novel_core.integrated_project_registry import IntegratedProjectRegistry
from novel_core.internal_archive_site_acquisition import (
    acquire_site_sources as core_acquire_site_sources,
)
from novel_core.internal_archive_source_store import internal_archive_workspace_path

from novel_api.app import create_app
from novel_api.config import ApiSettings
from novel_api.project_registry import ProjectRegistry
from novel_api.routes import integrated_archive_sources

_THREAD_URL = "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/99/12345/"
_ARTICLE_URL = "https://yarucha.blog.fc2.com/blog-entry-9.html"
_POST_BODY = "distinctive fixture body long enough for deterministic matching"
_THREAD_HTML = f"""<html><head><meta charset="utf-8"></head><body><dl>
<dt>10 名前：作者 ◆target ：2024/01/02(火) 03:04:05 ID:sample</dt>
<dd>{_POST_BODY}</dd></dl></body></html>"""
_ARTICLE_HTML = f"""<html><head><meta charset="utf-8"></head><body>
<div class="aa"><dl>
<dt>10 名前：作者 ◆target ：2024/01/02(火) 03:04:05 ID:sample</dt>
<dd>{_POST_BODY}</dd></dl></div></body></html>"""


def _archive_workspace(root: Path, project_ids: tuple[str, ...]) -> Path:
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
            connection.executemany(
                "INSERT INTO projects (id, name, created_at) VALUES (?, ?, ?)",
                (
                    (item, f"fixture {index}", "2026-12-29T00:00:00+00:00")
                    for index, item in enumerate(project_ids)
                ),
            )
            connection.execute("PRAGMA user_version = 7")
    return root


def _project_id(
    client: TestClient, novel_slug: str, root: Path, archive_id: str
) -> str:
    response = client.post(
        "/api/v1/integrated-projects",
        json={
            "novel_slug": novel_slug,
            "archive_root_path": str(root),
            "archive_project_uuid": archive_id,
        },
    )
    assert response.status_code == 201, response.text
    return str(response.json()["integrated_project_id"])


def _archive_path(project_id: str) -> str:
    return f"/api/v1/integrated-projects/{project_id}/archive"


def _result(response: httpx.Response, status_code: int = 200) -> Any:
    assert response.status_code == status_code, response.text
    return response.json()["result"]


def test_integrated_archive_api_fixture_chain_and_project_scope(
    tmp_path: Path,
    data_root: Path,
    project_factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_factory("novel-a")
    project_factory("novel-b")
    for novel_slug in ("novel-a", "novel-b"):
        with closing(
            sqlite3.connect(data_root / novel_slug / "story.db")
        ) as connection:
            connection.execute("UPDATE works SET slug = ?", (novel_slug,))
            connection.commit()
    allowed_root = tmp_path / "archive-allowed"
    allowed_root.mkdir()
    archive_a = str(uuid4())
    archive_b = str(uuid4())
    workspace = _archive_workspace(allowed_root / "workspace", (archive_a, archive_b))
    source_root = tmp_path / "allowed-inputs"
    source_root.mkdir()
    (source_root / "fixture.html").write_text(_THREAD_HTML, encoding="utf-8")

    registry = IntegratedProjectRegistry(data_root)
    registry.initialize()
    app = create_app(
        ApiSettings(
            data_root=data_root,
            archive_workspace_roots=(allowed_root,),
            archive_source_file_roots=(source_root,),
        )
    )
    assert (
        app.state.integrated_project_archive_gateway.resolve_project(
            workspace, archive_a
        ).archive_project_uuid
        == archive_a
    )
    assert ProjectRegistry(data_root).get("novel-a").health == "ok"

    def transport(request: httpx.Request) -> httpx.Response:
        content = (
            _THREAD_HTML if request.url.host == "jbbs.shitaraba.net" else _ARTICLE_HTML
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

    with TestClient(app) as client:
        project_a = _project_id(client, "novel-a", workspace, archive_a)
        project_b = _project_id(client, "novel-b", workspace, archive_b)
        path_a = _archive_path(project_a)
        path_b = _archive_path(project_b)
        internal_root = internal_archive_workspace_path(
            data_root, str(registry.get(project_a).archive_workspace_id)
        )

        before_initialize = client.get(f"{path_a}/sources")
        assert before_initialize.status_code == 409
        assert (
            before_initialize.json()["error"]["code"]
            == "ARCHIVE_INITIALIZATION_REQUIRED"
        )
        assert not internal_root.exists()

        initialized_response = client.post(f"{path_a}/initialize")
        assert initialized_response.status_code == 200, initialized_response.text
        initialized = initialized_response.json()
        assert initialized["initialized_stores"] == [
            "source-store",
            "post-parse",
            "classification",
            "semantic-tasks",
            "curation",
            "episode-restore",
        ]
        second_initialize = client.post(f"{path_b}/initialize")
        assert second_initialize.status_code == 200, second_initialize.text
        assert second_initialize.json()["project_uuid"] == archive_b

        invalid_path = client.post(
            f"{path_a}/sources/acquire-local",
            json={"source_root_index": 0, "relative_path": "../outside.html"},
        )
        assert invalid_path.status_code == 400
        assert invalid_path.json()["error"]["code"] == "VALIDATION_ERROR"
        arbitrary_path = client.post(
            f"{path_a}/sources/acquire-local",
            json={
                "source_root_index": 0,
                "relative_path": "fixture.html",
                "path": "C:/private.db",
            },
        )
        assert arbitrary_path.status_code == 422
        bounded = client.get(f"{path_a}/sources", params={"limit": 101})
        assert bounded.status_code == 422
        body_limit = client.get(
            f"{path_a}/parse-runs/{'0' * 64}", params={"body_chars": 1001}
        )
        assert body_limit.status_code == 422

        private_url = client.post(
            f"{path_a}/sources/acquire-http",
            json={"url": "http://127.0.0.1/private"},
        )
        assert private_url.status_code == 400
        assert private_url.json()["error"]["code"] == "VALIDATION_ERROR"

        acquired = _result(
            client.post(
                f"{path_a}/sources/discover",
                json={"seed_urls": [_THREAD_URL, _ARTICLE_URL], "max_targets": 0},
            )
        )
        assert acquired["status"] == "succeeded"
        captures = [
            item["stored"]["capture"]["capture_id"] for item in acquired["items"]
        ]
        assert len(captures) == 2
        parse_records = [
            _result(client.post(f"{path_a}/captures/{capture_id}/parse", json={}))
            for capture_id in captures
        ]
        thread_run = next(
            item["run_id"] for item in parse_records if item["page_kind"] == "thread"
        )
        article_run = next(
            item["run_id"]
            for item in parse_records
            if item["page_kind"] == "aggregator_article"
        )
        all_parse_runs = _result(
            client.get(f"{path_a}/parse-runs", params={"limit": 100})
        )
        assert all_parse_runs[0] == 2
        page_one = _result(
            client.get(f"{path_a}/parse-runs", params={"limit": 1, "offset": 0})
        )
        page_two = _result(
            client.get(f"{path_a}/parse-runs", params={"limit": 1, "offset": 1})
        )
        page_after_end = _result(
            client.get(f"{path_a}/parse-runs", params={"limit": 1, "offset": 2})
        )
        assert page_one == [2, all_parse_runs[1][:1]]
        assert page_two == [2, all_parse_runs[1][1:]]
        assert page_after_end == [2, []]
        assert _result(client.get(f"{path_b}/parse-runs")) == [0, []]
        assert client.get(f"{path_a}/parse-runs/{thread_run}").status_code == 200
        assert client.get(f"{path_b}/parse-runs/{thread_run}").status_code == 404

        project_b_sources = _result(client.get(f"{path_b}/sources"))
        assert project_b_sources == [0, []]
        foreign_capture = client.get(f"{path_b}/captures/{captures[0]}")
        assert foreign_capture.status_code == 404
        foreign_run = client.post(
            f"{path_b}/matching-runs",
            json={
                "thread_parse_run_ids": [thread_run],
                "article_parse_run_ids": [article_run],
            },
        )
        assert foreign_run.status_code == 400
        assert foreign_run.json()["error"]["code"] == "VALIDATION_ERROR"

        author = _result(
            client.post(
                f"{path_a}/author-identities",
                json={
                    "label": "fixture author",
                    "configured_by": "user",
                    "evidence": "matched fixture trip",
                    "trip_aliases": ["◆target"],
                    "cap_aliases": [],
                },
            )
        )
        matching = _result(
            client.post(
                f"{path_a}/matching-runs",
                json={
                    "thread_parse_run_ids": [thread_run],
                    "article_parse_run_ids": [article_run],
                },
            )
        )
        classification = _result(
            client.post(
                f"{path_a}/classification-runs",
                json={
                    "author_identity_id": author["identity_id"],
                    "matching_run_id": matching["run_id"],
                    "article_coverage": "complete",
                },
            )
        )
        subject = classification["posts"][0]["subject_key"]
        task = _result(
            client.post(
                f"{path_a}/semantic-tasks",
                json={
                    "classification_run_id": classification["run_id"],
                    "subject_keys": [subject],
                    "context_window": 0,
                },
            )
        )[0]
        task_detail = _result(
            client.get(
                f"{path_a}/semantic-tasks/{task['task_id']}",
                params={"classification_run_id": classification["run_id"]},
            )
        )
        target_context = next(
            item for item in task_detail["context"] if item["relation"] == "target"
        )
        result_receipt = _result(
            client.post(
                f"{path_a}/semantic-results",
                json={
                    "classification_run_id": classification["run_id"],
                    "results": [
                        {
                            "task_id": task["task_id"],
                            "task_fingerprint": task["task_fingerprint"],
                            "work_belonging": "target",
                            "work_reason": "fixture evidence matches the target work",
                            "post_kind": "main",
                            "kind_reason": "fixture post is a main story post",
                            "evidence_refs": [
                                {
                                    "parse_run_id": target_context["parse_run_id"],
                                    "post_ordinal": target_context["post_ordinal"],
                                }
                            ],
                            "actor_label": "fixture-agent",
                            "agent_profile": task["agent_profile"],
                        }
                    ],
                },
            )
        )[0]

        curation = _result(
            client.post(
                f"{path_a}/curations",
                json={
                    "classification_run_id": classification["run_id"],
                    "semantic_results": [
                        {
                            "task_id": task["task_id"],
                            "result_id": result_receipt["result_id"],
                            "revision": result_receipt["revision"],
                        }
                    ],
                },
            )
        )
        assert _result(client.get(f"{path_a}/curations"))[0] == 1
        assert _result(client.get(f"{path_b}/curations"))[0] == 0
        candidate = _result(
            client.get(f"{path_a}/curations/{curation['curation_id']}/candidates")
        )["items"][0]
        listing = matching["items"][0]
        match_candidate = listing["candidates"][0]
        manual_body = {
            "expected_revision": 0,
            "actor_label": "human",
            "operations": [
                {
                    "article_parse_run_id": article_run,
                    "article_post_ordinal": listing["article_post_ordinal"],
                    "candidate_ordinal": match_candidate["candidate_ordinal"],
                    "subject_key": match_candidate["subject_key"],
                    "decision": "adopt",
                    "reason": "fixture article and thread match",
                    "evidence_refs": [
                        {
                            "parse_run_id": article_run,
                            "post_ordinal": listing["article_post_ordinal"],
                        }
                    ],
                }
            ],
        }
        manual = _result(
            client.post(
                f"{path_a}/curations/{curation['curation_id']}/manual-match-decisions",
                json=manual_body,
            )
        )
        manual_history = _result(
            client.get(
                f"{path_a}/curations/{curation['curation_id']}/manual-matches/{article_run}/{listing['article_post_ordinal']}/history"
            )
        )
        assert manual_history["items"][0]["revision"] == manual["revision"]

        decision_body = {
            "expected_revision": 0,
            "actor_label": "human",
            "operations": [
                {
                    "subject_key": candidate["subject_key"],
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
        }
        decision = _result(
            client.post(
                f"{path_a}/curations/{curation['curation_id']}/decisions",
                json=decision_body,
            )
        )
        replay = _result(
            client.post(
                f"{path_a}/curations/{curation['curation_id']}/decisions",
                json=decision_body,
            )
        )
        assert decision["revision"] == replay["revision"] == 1
        stale = client.post(
            f"{path_a}/curations/{curation['curation_id']}/decisions",
            json={
                **decision_body,
                "operations": [{**decision_body["operations"][0], "decision": "hold"}],
            },
        )
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "VERSION_CONFLICT"

        curation_snapshot = _result(
            client.post(
                f"{path_a}/curations/{curation['curation_id']}/snapshots",
                json={
                    "expected_revision": 1,
                    "ordered_subject_keys": [candidate["subject_key"]],
                },
            )
        )
        restored = _result(
            client.post(
                f"{path_a}/episode-restores",
                json={
                    "curation_id": curation["curation_id"],
                    "snapshot_id": curation_snapshot["snapshot_id"],
                    "manual_match_revision": manual["revision"],
                    "episodes": [
                        {
                            "episode_key": "fixture-episode-1",
                            "episode_order": 1,
                            "order_state": "confirmed",
                            "title": "fixture episode",
                            "title_state": "specified",
                            "subject_keys": [candidate["subject_key"]],
                            "article_refs": [
                                {
                                    "parse_run_id": article_run,
                                    "post_ordinal": listing["article_post_ordinal"],
                                    "order_state": "confirmed",
                                    "order_evidence": "fixture listing order",
                                }
                            ],
                        }
                    ],
                    "items": [
                        {
                            "subject_key": candidate["subject_key"],
                            "parse_run_id": candidate["observations"][0][
                                "parse_run_id"
                            ],
                            "post_ordinal": candidate["observations"][0][
                                "post_ordinal"
                            ],
                            "role": "main",
                            "section": "main",
                            "body_inclusion": "included",
                            "reason": "fixture source body included",
                        }
                    ],
                },
            )
        )
        page = _result(
            client.get(
                f"{path_a}/episode-restores/{restored['restore_id']}/episodes/1/page",
                params={
                    "revision": restored["revision"],
                    "item_limit": 1,
                    "byte_budget": 48000,
                },
            )
        )
        assert page["items"]

        source_snapshot = _result(
            client.post(
                f"{path_a}/source-snapshots",
                json={
                    "restore_id": restored["restore_id"],
                    "restore_revision": restored["revision"],
                    "episode_id": 1,
                },
            )
        )
        content_page = _result(
            client.get(
                f"{path_a}/source-snapshots/{source_snapshot['snapshot_id']}/content",
                params={"item_limit": 1, "byte_budget": 48000},
            )
        )
        assert content_page["items"]
        chapter = client.post(
            "/api/v1/projects/novel-a/chapters", json={"title": "fixture chapter"}
        )
        assert chapter.status_code == 201, chapter.text
        episode = client.post(
            f"/api/v1/projects/novel-a/chapters/{chapter.json()['data']['id']}/episodes",
            json={"title": "fixture target"},
        )
        assert episode.status_code == 201, episode.text
        draft = client.post(
            f"/api/v1/projects/novel-a/episodes/{episode.json()['data']['id']}/drafts",
            json={"html": "<p>existing draft</p>"},
        )
        assert draft.status_code == 201, draft.text
        stale_adoption = client.post(
            f"{path_a}/source-snapshots/{source_snapshot['snapshot_id']}/adopt",
            json={
                "episode_id": episode.json()["data"]["id"],
                "expected_draft_id": draft.json()["data"]["id"],
                "expected_revision": 2,
                "reason": "fixture adoption",
            },
        )
        assert stale_adoption.status_code == 409
        assert stale_adoption.json()["error"]["code"] == "VERSION_CONFLICT"
        adoption = _result(
            client.post(
                f"{path_a}/source-snapshots/{source_snapshot['snapshot_id']}/adopt",
                json={
                    "episode_id": episode.json()["data"]["id"],
                    "expected_draft_id": draft.json()["data"]["id"],
                    "expected_revision": 1,
                    "reason": "fixture adoption",
                },
            )
        )
        assert adoption["snapshot_id"] == source_snapshot["snapshot_id"]
        assert _result(client.get(f"{path_a}/source-adoptions"))[0] == 1


def test_read_only_get_does_not_upgrade_existing_internal_store(
    tmp_path: Path,
    data_root: Path,
    project_factory,
) -> None:
    project_factory("novel-v2")
    allowed_root = tmp_path / "archive-allowed"
    allowed_root.mkdir()
    archive_id = str(uuid4())
    workspace = _archive_workspace(allowed_root / "workspace", (archive_id,))
    registry = IntegratedProjectRegistry(data_root)
    registry.initialize()
    app = create_app(
        ApiSettings(data_root=data_root, archive_workspace_roots=(allowed_root,))
    )
    with TestClient(app) as client:
        project_id = _project_id(client, "novel-v2", workspace, archive_id)
        workspace_id = registry.get(project_id).archive_workspace_id
        assert workspace_id is not None
        internal_root = internal_archive_workspace_path(data_root, workspace_id)
        internal_root.mkdir(parents=True)
        (internal_root / "raw").mkdir()
        database = internal_root / "source-store.sqlite3"
        with closing(sqlite3.connect(database)) as connection:
            with connection:
                connection.execute(
                    """CREATE TABLE workspace_metadata (
                           singleton INTEGER PRIMARY KEY, workspace_id TEXT NOT NULL,
                           created_at TEXT NOT NULL
                       )"""
                )
                connection.execute(
                    "INSERT INTO workspace_metadata VALUES (1, ?, ?)",
                    (workspace_id, "2026-12-29T00:00:00+00:00"),
                )
                connection.execute("PRAGMA user_version = 2")
        before = database.read_bytes()

        response = client.get(f"{_archive_path(project_id)}/sources")

        assert response.status_code == 409
        assert response.json()["error"]["code"] == "ARCHIVE_INITIALIZATION_REQUIRED"
        assert database.read_bytes() == before


def test_v3_internal_source_store_is_migrated_when_writable_store_opens(
    tmp_path: Path,
    data_root: Path,
    project_factory,
) -> None:
    project_factory("novel-v3-source-store")
    allowed_root = tmp_path / "archive-allowed"
    allowed_root.mkdir()
    archive_id = str(uuid4())
    workspace = _archive_workspace(allowed_root / "workspace", (archive_id,))
    registry = IntegratedProjectRegistry(data_root)
    registry.initialize()
    app = create_app(
        ApiSettings(data_root=data_root, archive_workspace_roots=(allowed_root,))
    )

    with TestClient(app) as client:
        project_id = _project_id(client, "novel-v3-source-store", workspace, archive_id)
        initialized = client.post(f"{_archive_path(project_id)}/initialize")
        assert initialized.status_code == 200, initialized.text
        workspace_id = registry.get(project_id).archive_workspace_id
        assert workspace_id is not None
        database = (
            internal_archive_workspace_path(data_root, workspace_id)
            / "source-store.sqlite3"
        )
        with closing(sqlite3.connect(database)) as connection:
            trigger_names = tuple(
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'trigger'"
                )
            )
            for trigger_name in trigger_names:
                connection.execute(f'DROP TRIGGER "{trigger_name}"')
            connection.execute("DROP TABLE legacy_fetch_records")
            connection.execute("DROP TABLE legacy_source_seeds")
            connection.execute("DROP TABLE legacy_source_history_batches")
            connection.execute("PRAGMA user_version = 3")

        response = client.get(f"{_archive_path(project_id)}/sources")

        assert response.status_code == 200, response.text
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute("PRAGMA user_version").fetchone()[0] == 4
            table_names = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        assert "legacy_source_history_batches" in table_names


def test_story_database_slug_mismatch_is_rejected_without_read_migration(
    tmp_path: Path,
    data_root: Path,
    project_factory,
) -> None:
    project_dir = project_factory("novel-mismatch")
    allowed_root = tmp_path / "archive-allowed"
    allowed_root.mkdir()
    archive_id = str(uuid4())
    workspace = _archive_workspace(allowed_root / "workspace", (archive_id,))
    registry = IntegratedProjectRegistry(data_root)
    registry.initialize()
    app = create_app(
        ApiSettings(data_root=data_root, archive_workspace_roots=(allowed_root,))
    )
    with TestClient(app) as client:
        project_id = _project_id(client, "novel-mismatch", workspace, archive_id)
        story_db = project_dir / "story.db"
        with closing(sqlite3.connect(story_db)) as connection:
            with connection:
                connection.execute("UPDATE works SET slug = ?", ("different-novel",))
        before = story_db.read_bytes()

        response = client.get(f"{_archive_path(project_id)}/source-snapshots")

        assert response.status_code == 409
        assert response.json()["error"]["code"] == "DEPENDENCY_CONFLICT"
        assert story_db.read_bytes() == before
