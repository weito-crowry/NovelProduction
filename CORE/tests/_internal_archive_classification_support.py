"""Fixture builders for C2 deterministic matching and classification tests."""

from __future__ import annotations

import hashlib
from pathlib import Path

from novel_core._internal_archive_classification_models import CapAlias
from novel_core.internal_archive_classification import (
    InternalArchiveClassificationService,
)
from novel_core.internal_archive_parsing.models import (
    ArticleObservation,
    ParsePage,
    PostObservation,
    ThreadIdentity,
)
from novel_core.internal_archive_post_parse_store import InternalArchivePostParseStore
from novel_core.internal_archive_source_store import InternalArchiveSourceStore

PROJECT_A = "11111111-1111-4111-8111-111111111111"
PROJECT_B = "22222222-2222-4222-8222-222222222222"
ORIGIN_WORKSPACE = "33333333-3333-4333-8333-333333333333"


def create_service(
    workspace_root: Path,
) -> tuple[
    InternalArchiveClassificationService,
    InternalArchiveSourceStore,
    InternalArchivePostParseStore,
]:
    source_store = InternalArchiveSourceStore.initialize(workspace_root)
    parse_store = InternalArchivePostParseStore.initialize(workspace_root)
    service = InternalArchiveClassificationService.initialize(workspace_root)
    return service, source_store, parse_store


def post(
    ordinal: int,
    number: int | None,
    body: str | None,
    *,
    trip: str | None = None,
    uid: str | None = None,
    name: str | None = "名無し",
    datetime_raw: str | None = None,
    body_state: str | None = None,
) -> PostObservation:
    selected_state = body_state or (
        "unknown" if body is None else "empty" if body == "" else "present"
    )
    return PostObservation(
        ordinal=ordinal,
        original_number=number,
        number_raw=None if number is None else str(number),
        header_raw=f"header {ordinal}",
        name=name,
        trip=trip,
        email=None,
        datetime_raw=datetime_raw,
        datetime_iso=None,
        uid=uid,
        body=body,
        body_state=selected_state,  # type: ignore[arg-type]
    )


def save_thread(
    source_store: InternalArchiveSourceStore,
    parse_store: InternalArchivePostParseStore,
    tag: str,
    posts: tuple[PostObservation, ...],
    *,
    thread_key: str = "thread-a",
    project_uuid: str = PROJECT_A,
    status: str = "succeeded",
) -> str:
    identity = ThreadIdentity(
        "shitaraba",
        "board-a",
        thread_key,
        f"https://example.test/thread/{thread_key}",
    )
    page = ParsePage(
        page_kind="thread",
        status=status,  # type: ignore[arg-type]
        thread_identity=identity,
        posts=posts,
    )
    return save_page(
        source_store,
        parse_store,
        tag,
        "thread",
        f"https://example.test/thread/{tag}",
        page,
        project_uuid,
    )


def save_article(
    source_store: InternalArchiveSourceStore,
    parse_store: InternalArchivePostParseStore,
    tag: str,
    posts: tuple[PostObservation, ...],
    *,
    project_uuid: str = PROJECT_A,
    status: str = "succeeded",
) -> str:
    page = ParsePage(
        page_kind="aggregator_article",
        status=status,  # type: ignore[arg-type]
        article=ArticleObservation(
            "fixture", tag, f"https://example.test/article/{tag}", tag, None, None
        ),
        posts=posts,
    )
    return save_page(
        source_store,
        parse_store,
        tag,
        "aggregator_article",
        f"https://example.test/article/{tag}",
        page,
        project_uuid,
    )


def save_page(
    source_store: InternalArchiveSourceStore,
    parse_store: InternalArchivePostParseStore,
    tag: str,
    seed_kind: str,
    url: str,
    page: ParsePage,
    project_uuid: str,
) -> str:
    source_id = int(hashlib.sha256(tag.encode("utf-8")).hexdigest()[:8], 16) + 1
    capture = source_store.store_source_bytes(
        url,
        f"fixture:{tag}".encode(),
        seed_kind=seed_kind,
        source_kind="http",
        requested_url=url,
        final_url=url,
        http_status=200,
        content_type="text/html; charset=utf-8",
        archive_workspace_id=ORIGIN_WORKSPACE,
        archive_project_uuid=project_uuid,
        archive_source_id=source_id,
    )
    run_id = hashlib.sha256(f"c1:{tag}".encode()).hexdigest()
    parse_store.save_result(
        run_id=run_id,
        capture_id=capture.capture.capture_id,
        raw_sha256=capture.capture.artifact.sha256,
        seed_kind=seed_kind,
        source_url=url,
        requested_url=url,
        final_url=url,
        parser_id="c2-fixture",
        parser_version="1",
        settings_json="{}",
        encoding="utf-8",
        encoding_source="fixture",
        page=page,
    )
    return run_id


def create_identity(
    service: InternalArchiveClassificationService,
    *,
    trip_aliases: tuple[str, ...] = ("◆target",),
    cap_aliases: tuple[CapAlias, ...] = (),
    project_uuid: str = PROJECT_A,
):
    return service.create_author_identity(
        project_uuid=project_uuid,
        label="target author",
        configured_by="user",
        evidence="fixture identity",
        trip_aliases=trip_aliases,
        cap_aliases=cap_aliases,
    )
