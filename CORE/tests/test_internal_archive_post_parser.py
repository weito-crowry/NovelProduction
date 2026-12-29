"""Input identity, decoding, persistence, and failure-boundary tests."""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from _internal_archive_post_parse_support import create_capture, create_parser

from novel_core._internal_archive_post_parse_models import (
    PostParseFailedError,
    PostParseStoreNotInitializedError,
    PostParseStoreOwnershipError,
    UnsupportedPostFormatError,
)
from novel_core.internal_archive_parsing.adapters.shitaraba import ShitarabaAdapter
from novel_core.internal_archive_parsing.models import (
    AdapterContext,
    PageKind,
    ParsePage,
    PostObservation,
)
from novel_core.internal_archive_post_parse_store import InternalArchivePostParseStore
from novel_core.internal_archive_post_parser import InternalArchivePostParser
from novel_core.internal_archive_source_store import (
    InternalArchiveSourceStore,
    InternalArchiveStoreNotInitializedError,
    InternalArchiveStoreSchemaError,
    RawArtifactIntegrityError,
)

_THREAD_URL = "https://jbbs.shitaraba.net/bbs/read_archive.cgi/otaku/12368/1405436444/"
_THREAD_HTML = (
    "<html><title>Test thread</title><dl>"
    "<dt>1 名前：普通の名無しさん ：2024/01/02(火) 03:04:05 ID:abc123</dt>"
    "<dd> 　AA &amp; text<br>　　　　◆quoted "
    '<a href="/bbs/read.cgi/otaku/12368/1405436444/2">&gt;&gt;2</a>&nbsp; </dd>'
    "</dl></html>"
)


def test_run_is_idempotent_and_raw_is_verified_before_reuse(tmp_path: Path) -> None:
    source_store, parse_store, parser = create_parser(tmp_path / "workspace")
    capture = create_capture(
        source_store,
        url=_THREAD_URL,
        seed_kind="thread",
        content=_THREAD_HTML.encode("utf-8"),
    )

    first = parser.parse_capture(capture.capture.capture_id)
    second = parser.parse_capture(capture.capture.capture_id)

    assert first.reused is False
    assert second.reused is True
    assert second.record.run_id == first.record.run_id
    assert second.page == first.page
    assert parse_store.count_runs() == 1
    assert parse_store.count_posts(first.record.run_id) == 1
    assert first.record.capture_id == capture.capture.capture_id
    assert first.record.raw_sha256 == capture.capture.artifact.sha256
    assert first.record.source_url == _THREAD_URL
    assert first.page.posts[0].references[0].target_number == 2

    raw_path = source_store.raw_root / f"{capture.capture.artifact.sha256}.bin"
    raw_path.write_bytes(b"changed after capture")
    with pytest.raises(RawArtifactIntegrityError):
        parser.parse_capture(capture.capture.capture_id)
    assert parse_store.count_runs() == 1


def test_capture_hash_parser_version_and_settings_make_new_immutable_runs(
    tmp_path: Path,
) -> None:
    source_store, parse_store, parser = create_parser(tmp_path / "workspace")
    first_capture = create_capture(
        source_store,
        url=_THREAD_URL,
        seed_kind="thread",
        content=_THREAD_HTML.encode("utf-8"),
    )
    original = parser.parse_capture(first_capture.capture.capture_id)

    changed_content = _THREAD_HTML.replace("AA &amp; text", "changed body").encode(
        "utf-8"
    )
    second_capture = create_capture(
        source_store,
        url=_THREAD_URL,
        seed_kind="thread",
        content=changed_content,
    )
    changed_input = parser.parse_capture(second_capture.capture.capture_id)

    class VersionedShitarabaAdapter(ShitarabaAdapter):
        revision = "task953-test-v2"

        def parse(self, context: AdapterContext, page_kind: PageKind) -> ParsePage:
            page = super().parse(context, page_kind)
            return replace(
                page,
                posts=tuple(
                    replace(post, body=(post.body or "") + " v2") for post in page.posts
                ),
            )

    versioned = VersionedShitarabaAdapter()
    version_parser = InternalArchivePostParser(
        source_store, parse_store, adapters=(versioned,)
    )
    changed_version = version_parser.parse_capture(first_capture.capture.capture_id)
    changed_settings = parser.parse_capture(
        first_capture.capture.capture_id, encoding_override="utf-8"
    )

    assert changed_input.record.run_id != original.record.run_id
    assert changed_input.record.raw_sha256 != original.record.raw_sha256
    assert changed_version.record.run_id != original.record.run_id
    assert changed_version.record.parser_version == "task953-test-v2"
    assert changed_version.page.posts[0].body.endswith(" v2")
    assert changed_settings.record.run_id != original.record.run_id
    old_result = parse_store.get_run(original.record.run_id)
    assert old_result is not None
    assert old_result.page.posts[0].body == " 　AA & text\n　　　　◆quoted >>2\u00a0 "
    assert parse_store.count_runs() == 4


def test_cp932_and_utf8_keep_decoder_warning_meaning(tmp_path: Path) -> None:
    source_store, _, parser = create_parser(tmp_path / "workspace")
    cp932_html = (
        '<html><head><meta charset="utf-8"></head><body><dl>'
        "<dt>1 名前：名無しさん ：2024/01/02 03:04:05</dt>"
        "<dd>日本語のAA本文</dd></dl></body></html>"
    ).encode("cp932")
    capture = create_capture(
        source_store,
        url=_THREAD_URL,
        seed_kind="thread",
        content=cp932_html,
        content_type="text/html; charset=cp932",
    )

    result = parser.parse_capture(capture.capture.capture_id)

    assert result.record.encoding == "cp932"
    assert result.record.encoding_source == "http"
    assert result.page.posts[0].body == "日本語のAA本文"
    assert result.page.status == "partial"
    warning = result.page.diagnostics[0]
    assert (warning.code, warning.severity) == (
        "charset_declaration_conflict",
        "warning",
    )
    assert warning.message == "HTML decoder reported charset_declaration_conflict."

    utf8_capture = create_capture(
        source_store,
        url=_THREAD_URL,
        seed_kind="thread",
        content=cp932_html.decode("cp932").encode("utf-8"),
        content_type="text/html; charset=utf-8",
    )
    utf8_result = parser.parse_capture(utf8_capture.capture.capture_id)
    assert utf8_result.record.encoding == "utf-8"
    assert utf8_result.record.encoding_source == "http"
    assert utf8_result.page.status == "succeeded"


def test_unrecognized_format_and_failed_page_are_errors_not_empty_runs(
    tmp_path: Path,
) -> None:
    source_store, parse_store, parser = create_parser(tmp_path / "workspace")
    unknown = create_capture(
        source_store,
        url="https://example.test/thread/1",
        seed_kind="thread",
        content=b"<html></html>",
    )
    with pytest.raises(UnsupportedPostFormatError):
        parser.parse_capture(unknown.capture.capture_id)
    index = create_capture(
        source_store,
        url="https://rss.r401.net/yaruo/categories/1",
        seed_kind="aggregator_index",
        content=b"<html></html>",
    )
    with pytest.raises(UnsupportedPostFormatError):
        parser.parse_capture(index.capture.capture_id)

    failed = create_capture(
        source_store,
        url=_THREAD_URL,
        seed_kind="thread",
        content=b"<html><title>no posts</title></html>",
    )
    with pytest.raises(PostParseFailedError) as error:
        parser.parse_capture(failed.capture.capture_id)
    assert any(
        item.code == "post_boundaries_not_found" for item in error.value.diagnostics
    )
    assert parse_store.count_runs() == 0


def test_successful_empty_page_is_distinct_and_persisted_as_empty(
    tmp_path: Path,
) -> None:
    class EmptyShitarabaAdapter(ShitarabaAdapter):
        revision = "empty-test-v1"

        def parse(self, context: AdapterContext, page_kind: PageKind) -> ParsePage:
            del context
            return ParsePage(page_kind, "succeeded")

    source_store, parse_store, _ = create_parser(tmp_path / "workspace")
    capture = create_capture(
        source_store,
        url=_THREAD_URL,
        seed_kind="thread",
        content=b"<html></html>",
    )
    parser = InternalArchivePostParser(
        source_store, parse_store, adapters=(EmptyShitarabaAdapter(),)
    )

    result = parser.parse_capture(capture.capture.capture_id)

    assert result.record.status == "empty"
    assert result.record.parser_status == "succeeded"
    assert result.page.posts == ()
    saved = parse_store.get_run(result.record.run_id)
    assert saved is not None and saved.record.status == "empty"


def test_mid_save_failure_rolls_back_run_posts_and_references(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    html = _THREAD_HTML.replace(
        "</dl>", """<dt>2 名前：別名</dt><dd>second</dd></dl>"""
    )
    source_store, parse_store, parser = create_parser(tmp_path / "workspace")
    capture = create_capture(
        source_store,
        url=_THREAD_URL,
        seed_kind="thread",
        content=html.encode("utf-8"),
    )
    original_insert = parse_store._insert_post

    def fail_after_first(
        connection: sqlite3.Connection, run_id: str, post: PostObservation
    ) -> None:
        original_insert(connection, run_id, post)
        if post.ordinal == 1:
            raise RuntimeError("injected mid-save failure")

    monkeypatch.setattr(parse_store, "_insert_post", fail_after_first)
    with pytest.raises(RuntimeError, match="injected mid-save failure"):
        parser.parse_capture(capture.capture.capture_id)

    assert parse_store.count_runs() == 0
    assert parse_store.count_posts() == 0


def test_parse_store_is_explicit_separate_and_workspace_scoped(tmp_path: Path) -> None:
    workspace_a = tmp_path / "workspace-a"
    source_a = InternalArchiveSourceStore.initialize(workspace_a)
    capture_a = create_capture(
        source_a,
        url=_THREAD_URL,
        seed_kind="thread",
        content=_THREAD_HTML.encode("utf-8"),
    )
    source_db = workspace_a / "source-store.sqlite3"
    source_digest = hashlib.sha256(source_db.read_bytes()).hexdigest()
    story_db = tmp_path / "project" / "story.db"
    story_db.parent.mkdir()
    story_db.write_bytes(b"story database sentinel")
    story_digest = hashlib.sha256(story_db.read_bytes()).hexdigest()

    with pytest.raises(PostParseStoreNotInitializedError):
        InternalArchivePostParseStore.open(workspace_a)
    parse_a = InternalArchivePostParseStore.initialize(workspace_a)
    InternalArchivePostParseStore.initialize(workspace_a)
    parser_a = InternalArchivePostParser(source_a, parse_a)
    parser_a.parse_capture(capture_a.capture.capture_id)
    source_after = hashlib.sha256(source_db.read_bytes()).hexdigest()
    assert source_after == source_digest

    source_b = InternalArchiveSourceStore.initialize(tmp_path / "workspace-b")
    parse_b = InternalArchivePostParseStore.initialize(tmp_path / "workspace-b")
    parser_b = InternalArchivePostParser(source_b, parse_b)
    capture_b = create_capture(
        source_b,
        url=_THREAD_URL,
        seed_kind="thread",
        content=_THREAD_HTML.encode("utf-8"),
    )
    parser_b.parse_capture(capture_b.capture.capture_id)
    with pytest.raises(PostParseStoreOwnershipError):
        InternalArchivePostParser(source_a, parse_b)
    assert parse_a.count_runs() == 1
    assert parse_b.count_runs() == 1
    assert hashlib.sha256(story_db.read_bytes()).hexdigest() == story_digest


def test_project_scoped_run_pages_join_readers_in_application_layer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_store = InternalArchiveSourceStore.initialize(tmp_path / "workspace")
    parse_store = InternalArchivePostParseStore.initialize(tmp_path / "workspace")
    owner_project_uuid = str(uuid4())
    foreign_project_uuid = str(uuid4())
    records = []

    for index in range(205):
        stored = source_store.store_source_bytes(
            f"fixture:owned:{index}",
            f"owned capture {index}".encode(),
            owner_project_uuid=owner_project_uuid,
        )
        result = parse_store.save_result(
            run_id=f"{index + 1:064x}",
            capture_id=stored.capture.capture_id,
            raw_sha256=stored.capture.artifact.sha256,
            seed_kind="thread",
            source_url=f"https://example.test/owned/{index}",
            requested_url=None,
            final_url=None,
            parser_id="fixture",
            parser_version="1",
            settings_json="{}",
            encoding="utf-8",
            encoding_source="test",
            page=ParsePage("thread", "succeeded"),
        )
        records.append(result.record)

    foreign = source_store.store_source_bytes(
        "fixture:foreign", b"foreign", owner_project_uuid=foreign_project_uuid
    )
    foreign_run = parse_store.save_result(
        run_id=f"{206:064x}",
        capture_id=foreign.capture.capture_id,
        raw_sha256=foreign.capture.artifact.sha256,
        seed_kind="thread",
        source_url="https://example.test/foreign",
        requested_url=None,
        final_url=None,
        parser_id="fixture",
        parser_version="1",
        settings_json="{}",
        encoding="utf-8",
        encoding_source="test",
        page=ParsePage("thread", "succeeded"),
    )
    legacy = source_store.store_source_bytes("fixture:legacy", b"legacy")
    legacy_run = parse_store.save_result(
        run_id=f"{207:064x}",
        capture_id=legacy.capture.capture_id,
        raw_sha256=legacy.capture.artifact.sha256,
        seed_kind="thread",
        source_url="https://example.test/legacy",
        requested_url=None,
        final_url=None,
        parser_id="fixture",
        parser_version="1",
        settings_json="{}",
        encoding="utf-8",
        encoding_source="test",
        page=ParsePage("thread", "succeeded"),
    )
    missing_capture_run = parse_store.save_result(
        run_id=f"{208:064x}",
        capture_id=999_999,
        raw_sha256="a" * 64,
        seed_kind="thread",
        source_url="https://example.test/missing",
        requested_url=None,
        final_url=None,
        parser_id="fixture",
        parser_version="1",
        settings_json="{}",
        encoding="utf-8",
        encoding_source="test",
        page=ParsePage("thread", "succeeded"),
    )

    statements: list[str] = []
    original_connect = sqlite3.connect

    def trace_connect(*args, **kwargs) -> sqlite3.Connection:
        connection = original_connect(*args, **kwargs)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(sqlite3, "connect", trace_connect)
    source_digest = hashlib.sha256(source_store.database_path.read_bytes()).hexdigest()
    parse_digest = hashlib.sha256(parse_store.database_path.read_bytes()).hexdigest()
    expected = sorted(records, key=lambda item: item.run_id)
    expected.sort(key=lambda item: item.created_at, reverse=True)
    first_total, first_page = parse_store.list_runs(
        limit=75, offset=0, owner_project_uuid=owner_project_uuid
    )
    second_total, second_page = parse_store.list_runs(
        limit=75, offset=75, owner_project_uuid=owner_project_uuid
    )
    third_total, third_page = parse_store.list_runs(
        limit=75, offset=150, owner_project_uuid=owner_project_uuid
    )

    assert (first_total, second_total, third_total) == (205, 205, 205)
    assert first_page == tuple(expected[:75])
    assert second_page == tuple(expected[75:150])
    assert third_page == tuple(expected[150:])
    assert (
        parse_store.get_run_page(
            expected[0].run_id, owner_project_uuid=owner_project_uuid
        )
        is not None
    )
    assert (
        parse_store.get_run_page(
            expected[-1].run_id, owner_project_uuid=owner_project_uuid
        )
        is not None
    )
    assert (
        parse_store.get_run_page(
            foreign_run.record.run_id, owner_project_uuid=owner_project_uuid
        )
        is None
    )
    assert (
        parse_store.get_run_page(
            legacy_run.record.run_id, owner_project_uuid=owner_project_uuid
        )
        is None
    )
    assert (
        parse_store.get_run_page(
            missing_capture_run.record.run_id,
            owner_project_uuid=owner_project_uuid,
        )
        is None
    )
    assert not any(
        statement.lstrip().upper().startswith("ATTACH DATABASE")
        for statement in statements
    )
    assert hashlib.sha256(source_store.database_path.read_bytes()).hexdigest() == (
        source_digest
    )
    assert hashlib.sha256(parse_store.database_path.read_bytes()).hexdigest() == (
        parse_digest
    )


def test_parse_run_gets_do_not_initialize_or_migrate_source_store(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    source_store = InternalArchiveSourceStore.initialize(workspace)
    parse_store = InternalArchivePostParseStore.initialize(workspace)
    owner_project_uuid = str(uuid4())
    database_path = source_store.database_path

    with closing(sqlite3.connect(database_path)) as connection:
        connection.execute("ALTER TABLE sources DROP COLUMN owner_project_uuid")
        connection.execute("PRAGMA user_version = 2")
        connection.commit()
    v2_digest = hashlib.sha256(database_path.read_bytes()).hexdigest()
    parse_digest = hashlib.sha256(parse_store.database_path.read_bytes()).hexdigest()

    with pytest.raises(InternalArchiveStoreSchemaError):
        InternalArchivePostParseStore.open(workspace)
    assert hashlib.sha256(database_path.read_bytes()).hexdigest() == v2_digest
    with closing(sqlite3.connect(database_path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
    assert hashlib.sha256(parse_store.database_path.read_bytes()).hexdigest() == (
        parse_digest
    )

    migrated_source_store = InternalArchiveSourceStore.open(workspace)
    assert migrated_source_store.workspace_id == source_store.workspace_id
    assert hashlib.sha256(database_path.read_bytes()).hexdigest() != v2_digest

    parse_store = InternalArchivePostParseStore.open(workspace)
    database_path.unlink()
    with pytest.raises(InternalArchiveStoreNotInitializedError):
        parse_store.list_runs(owner_project_uuid=owner_project_uuid)
    assert not database_path.exists()


def test_parse_run_reads_reject_unsupported_source_schema_without_changes(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    source_store = InternalArchiveSourceStore.initialize(workspace)
    parse_store = InternalArchivePostParseStore.initialize(workspace)
    with closing(sqlite3.connect(source_store.database_path)) as connection:
        connection.execute("PRAGMA user_version = 4")
        connection.commit()
    before = source_store.database_path.read_bytes()

    with pytest.raises(InternalArchiveStoreSchemaError):
        parse_store.list_runs(owner_project_uuid=str(uuid4()))
    assert source_store.database_path.read_bytes() == before
