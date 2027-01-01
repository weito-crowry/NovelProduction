from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from textwrap import dedent
from typing import Any
from uuid import uuid4

import pytest
from _phase6_backup_support import make_evidence, make_fixture, snapshot_hashes
from _phase7b3_classification_support import (
    add_classification_semantic_schema,
    insert_classification_semantic_rows,
)

import novel_core.phase6_conversion.legacy_parse_history_rows as history_rows
import novel_core.phase6_conversion.legacy_parse_history_runner as history_runner
import novel_core.phase6_conversion.legacy_parse_history_workspace as history_workspace
from novel_core.phase6_backup import backup_set, restore_stage
from novel_core.phase6_conversion import (
    ConversionError,
    apply_conversion,
    import_legacy_parse_history_stage,
    import_legacy_source_history_stage,
)
from novel_core.phase6_conversion.legacy_parse_history_schema import (
    LEGACY_PARSE_TABLE_ORDER,
    validate_legacy_parse_schema,
)
from novel_core.phase6_conversion.legacy_parse_history_stage_support import (
    write_stage_state,
)


def _legacy_parse_stage(
    root: Path,
) -> tuple[Path, dict[str, str], tuple[Path, ...], tuple[Path, ...]]:
    fixture = make_fixture(root)
    for index, path in enumerate(fixture.archive_paths):
        _create_parse_archive(
            path,
            project_uuid=fixture.archive_ids[index],
            artifact=fixture.raw_paths[index],
            raw_relative_path=f"raw/{fixture.raw_paths[index].name}",
            index=index,
        )
    watched = (*fixture.archive_paths, *fixture.raw_paths)
    backup = backup_set(
        roots=fixture.roots,
        destination_root=root / "backup-sets",
        backup_set_id=str(uuid4()),
        evidence=make_evidence(fixture.roots),
    )
    assert backup.status == "complete"
    stage = root / "b1-stages" / "legacy-parse-history"
    assert restore_stage(backup_path=backup.path, stage_path=stage).status == "complete"
    manifest = json.loads((stage / "backup-manifest.json").read_text(encoding="utf-8"))
    selections = {
        str(item["asset_id"]): str(uuid4())
        for item in manifest["databases"]
        if item["source_root_role"] == "archive"
    }
    return stage, selections, tuple(watched), fixture.archive_paths


def _create_parse_archive(
    path: Path,
    *,
    project_uuid: str,
    artifact: Path,
    raw_relative_path: str,
    index: int,
) -> None:
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    created_at = "2026-12-30T00:00:00Z"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.executescript(
            dedent(
                """
                DROP TABLE artifact_uses;
                DROP TABLE raw_artifacts;
                DROP TABLE projects;
                CREATE TABLE projects (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE source_seeds (
                    id INTEGER PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    url TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(project_id, url)
                );
                CREATE TABLE raw_artifacts (
                    sha256 TEXT PRIMARY KEY,
                    size_bytes INTEGER NOT NULL,
                    relative_path TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE fetch_records (
                    id INTEGER PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    source_kind TEXT NOT NULL CHECK(
                        source_kind IN ('http', 'local_file')
                    ),
                    requested_url TEXT,
                    final_url TEXT,
                    import_name TEXT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL,
                    http_status INTEGER,
                    content_type TEXT,
                    charset_hint TEXT,
                    artifact_sha256 TEXT REFERENCES raw_artifacts(sha256),
                    status TEXT NOT NULL CHECK(status IN ('succeeded', 'failed')),
                    error_kind TEXT,
                    error_message TEXT,
                    CHECK (
                        (status='succeeded' AND artifact_sha256 IS NOT NULL
                         AND error_kind IS NULL)
                        OR (status='failed' AND artifact_sha256 IS NULL
                            AND error_kind IS NOT NULL)
                    )
                );
                CREATE TABLE boards (
                    id INTEGER PRIMARY KEY,
                    provider TEXT NOT NULL,
                    board_key TEXT NOT NULL,
                    canonical_url TEXT NOT NULL,
                    UNIQUE(provider, board_key)
                );
                CREATE TABLE aggregate_articles (
                    id INTEGER PRIMARY KEY,
                    site_key TEXT NOT NULL,
                    article_key TEXT NOT NULL,
                    canonical_url TEXT NOT NULL,
                    UNIQUE(site_key, article_key)
                );
                CREATE TABLE threads (
                    id INTEGER PRIMARY KEY,
                    board_id INTEGER NOT NULL REFERENCES boards(id),
                    thread_key TEXT NOT NULL,
                    title TEXT,
                    canonical_url TEXT NOT NULL,
                    UNIQUE(board_id, thread_key)
                );
                CREATE TABLE parse_records (
                    id INTEGER PRIMARY KEY,
                    fetch_id INTEGER NOT NULL REFERENCES fetch_records(id),
                    artifact_sha256 TEXT NOT NULL REFERENCES raw_artifacts(sha256),
                    requested_url TEXT,
                    final_url TEXT,
                    adapter_id TEXT NOT NULL,
                    adapter_revision TEXT NOT NULL,
                    page_kind TEXT NOT NULL CHECK(page_kind IN (
                        'board_index', 'thread', 'aggregator_index',
                        'aggregator_article', 'unknown'
                    )),
                    title TEXT,
                    encoding TEXT NOT NULL,
                    encoding_source TEXT NOT NULL,
                    input_fingerprint TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN (
                        'succeeded', 'partial', 'failed', 'unsupported'
                    )),
                    record_count INTEGER NOT NULL DEFAULT 0 CHECK(record_count >= 0),
                    created_at TEXT NOT NULL
                );
                CREATE TABLE posts (
                    id INTEGER PRIMARY KEY,
                    thread_id INTEGER NOT NULL REFERENCES threads(id),
                    original_number INTEGER NOT NULL,
                    UNIQUE(thread_id, original_number)
                );
                CREATE TABLE thread_observations (
                    id INTEGER PRIMARY KEY,
                    parse_id INTEGER NOT NULL REFERENCES parse_records(id)
                        ON DELETE CASCADE,
                    thread_id INTEGER REFERENCES threads(id),
                    title TEXT,
                    observed_url TEXT,
                    thread_key_raw TEXT,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE post_observations (
                    id INTEGER PRIMARY KEY,
                    parse_id INTEGER NOT NULL REFERENCES parse_records(id)
                        ON DELETE CASCADE,
                    post_id INTEGER REFERENCES posts(id),
                    ordinal INTEGER NOT NULL,
                    original_number INTEGER,
                    number_raw TEXT,
                    header_raw TEXT NOT NULL,
                    name_raw TEXT,
                    trip TEXT,
                    email TEXT,
                    datetime_raw TEXT,
                    datetime_iso TEXT,
                    uid TEXT,
                    body TEXT NOT NULL,
                    locator TEXT,
                    deleted INTEGER NOT NULL DEFAULT 0 CHECK(deleted IN (0, 1)),
                    body_state TEXT NOT NULL DEFAULT 'unknown' CHECK(body_state IN (
                        'present', 'empty', 'missing', 'deleted', 'unknown'
                    )),
                    UNIQUE(parse_id, ordinal)
                );
                CREATE TABLE listed_posts (
                    id INTEGER PRIMARY KEY,
                    parse_id INTEGER NOT NULL REFERENCES parse_records(id)
                        ON DELETE CASCADE,
                    article_id INTEGER REFERENCES aggregate_articles(id),
                    ordinal INTEGER NOT NULL,
                    original_number INTEGER,
                    number_raw TEXT,
                    header_raw TEXT NOT NULL,
                    name_raw TEXT,
                    trip TEXT,
                    email TEXT,
                    datetime_raw TEXT,
                    datetime_iso TEXT,
                    uid TEXT,
                    body TEXT NOT NULL,
                    locator TEXT,
                    body_state TEXT NOT NULL DEFAULT 'unknown' CHECK(body_state IN (
                        'present', 'empty', 'missing', 'deleted', 'unknown'
                    )),
                    UNIQUE(parse_id, ordinal)
                );
                CREATE TABLE article_observations (
                    id INTEGER PRIMARY KEY,
                    parse_id INTEGER NOT NULL REFERENCES parse_records(id)
                        ON DELETE CASCADE,
                    article_id INTEGER REFERENCES aggregate_articles(id),
                    title TEXT,
                    published_at_raw TEXT,
                    original_thread_url TEXT,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE source_link_candidates (
                    id INTEGER PRIMARY KEY,
                    parse_id INTEGER NOT NULL REFERENCES parse_records(id)
                        ON DELETE CASCADE,
                    owner_kind TEXT NOT NULL,
                    owner_ordinal INTEGER NOT NULL,
                    ordinal INTEGER NOT NULL,
                    url TEXT,
                    purpose TEXT NOT NULL,
                    display_text TEXT NOT NULL,
                    target_board_key TEXT,
                    target_thread_key TEXT,
                    target_number INTEGER,
                    UNIQUE(parse_id, owner_kind, owner_ordinal, ordinal)
                );
                CREATE TABLE parse_diagnostics (
                    id INTEGER PRIMARY KEY,
                    parse_id INTEGER NOT NULL REFERENCES parse_records(id)
                        ON DELETE CASCADE,
                    ordinal INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    severity TEXT NOT NULL CHECK(
                        severity IN ('info', 'warning', 'error')
                    ),
                    reference TEXT,
                    message TEXT NOT NULL,
                    UNIQUE(parse_id, ordinal)
                );
                CREATE TABLE post_references (
                    id INTEGER PRIMARY KEY,
                    post_observation_id INTEGER NOT NULL
                        REFERENCES post_observations(id) ON DELETE CASCADE,
                    ordinal INTEGER NOT NULL,
                    kind TEXT NOT NULL CHECK(kind IN ('quote', 'link')),
                    reference_text TEXT NOT NULL,
                    url TEXT,
                    target_board_key TEXT,
                    target_thread_key TEXT,
                    target_number INTEGER,
                    UNIQUE(post_observation_id, ordinal)
                );
                CREATE INDEX idx_parse_fetch ON parse_records(fetch_id, id);
                CREATE INDEX idx_parse_fingerprint
                    ON parse_records(input_fingerprint, id);
                CREATE INDEX idx_post_observations_parse
                    ON post_observations(parse_id, ordinal);
                CREATE INDEX idx_listed_posts_article
                    ON listed_posts(article_id, ordinal);
                """
            )
        )
        add_classification_semantic_schema(connection)
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executemany(
            "INSERT INTO projects VALUES (?, ?, ?)",
            ((project_uuid, f"fixture-{index}", created_at),),
        )
        connection.execute(
            "INSERT INTO source_seeds VALUES (1, ?, ?, 'thread', ?)",
            (project_uuid, f"https://legacy.invalid/thread/{index}", created_at),
        )
        connection.execute(
            "INSERT INTO raw_artifacts VALUES (?, ?, ?, ?)",
            (digest, artifact.stat().st_size, raw_relative_path, created_at),
        )
        connection.executemany(
            "INSERT INTO fetch_records VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                (
                    1,
                    project_uuid,
                    "http",
                    f"https://legacy.invalid/thread/{index}",
                    f"https://legacy.invalid/thread/{index}",
                    None,
                    created_at,
                    created_at,
                    200,
                    "text/html",
                    "utf-8",
                    digest,
                    "succeeded",
                    None,
                    None,
                ),
                (
                    2,
                    project_uuid,
                    "http",
                    f"https://legacy.invalid/fail/{index}",
                    None,
                    None,
                    created_at,
                    created_at,
                    None,
                    None,
                    None,
                    None,
                    "failed",
                    "fixture_transport",
                    None,
                ),
            ),
        )
        connection.execute(
            "INSERT INTO boards VALUES (1, 'fixture', ?, ?)",
            (f"board-{index}", f"https://legacy.invalid/board/{index}"),
        )
        connection.execute(
            "INSERT INTO aggregate_articles VALUES (1, 'fixture', ?, ?)",
            (f"article-{index}", f"https://legacy.invalid/article/{index}"),
        )
        connection.execute(
            "INSERT INTO threads VALUES (1, 1, ?, NULL, ?)",
            (f"thread-{index}", f"https://legacy.invalid/thread/{index}"),
        )
        connection.execute("INSERT INTO posts VALUES (1, 1, 42)")
        page_kinds = (
            "board_index",
            "thread",
            "aggregator_index",
            "aggregator_article",
            "unknown",
        )
        statuses = ("succeeded", "partial", "failed", "unsupported", "succeeded")
        connection.executemany(
            "INSERT INTO parse_records VALUES "
            "(?, 1, ?, ?, ?, 'fixture-adapter', 'r1', ?, NULL, 'utf-8', 'header', "
            "?, ?, 0, ?)",
            tuple(
                (
                    identifier,
                    digest,
                    f"https://legacy.invalid/{index}/{identifier}",
                    None
                    if identifier == 3
                    else f"https://legacy.invalid/{index}/{identifier}",
                    page_kind,
                    f"{identifier:064x}",
                    status,
                    created_at,
                )
                for identifier, (page_kind, status) in enumerate(
                    zip(page_kinds, statuses, strict=True), 1
                )
            ),
        )
        connection.execute(
            "INSERT INTO thread_observations "
            "(id, parse_id, thread_id, title, observed_url, thread_key_raw, "
            "metadata_json) VALUES "
            "(1, 2, NULL, NULL, NULL, 'thread-key-raw', '{\"source\":\"fixture\"}')"
        )
        connection.executemany(
            "INSERT INTO post_observations VALUES "
            "(?, 2, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                (
                    1,
                    1,
                    17,
                    42,
                    "42",
                    "header raw",
                    None,
                    None,
                    None,
                    None,
                    None,
                    "uid-raw",
                    "body raw",
                    None,
                    0,
                    "present",
                ),
                (
                    2,
                    None,
                    23,
                    None,
                    None,
                    "header nulls",
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    "",
                    None,
                    0,
                    "missing",
                ),
            ),
        )
        connection.execute(
            "INSERT INTO listed_posts VALUES "
            "(1, 4, 1, 31, NULL, NULL, 'listed header', NULL, NULL, NULL, NULL, "
            "NULL, NULL, '', NULL, 'missing')"
        )
        connection.execute(
            "INSERT INTO article_observations "
            "(id, parse_id, article_id, title, published_at_raw, "
            "original_thread_url, metadata_json) "
            "VALUES (1, 4, 1, NULL, NULL, NULL, '{}')"
        )
        connection.execute(
            "INSERT INTO source_link_candidates VALUES "
            "(1, 2, 'post_observation', 17, 3, NULL, 'source', 'display raw', "
            "NULL, NULL, NULL)"
        )
        connection.executemany(
            "INSERT INTO parse_diagnostics VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                (1, 3, 0, "fetch_error", "error", None, "failure diagnostic"),
                (2, 4, 7, "partial_parse", "warning", "raw-ref", "warning diagnostic"),
            ),
        )
        connection.execute(
            "INSERT INTO post_references VALUES "
            "(1, 1, 9, 'quote', '>>42', NULL, NULL, NULL, 42)"
        )
        insert_classification_semantic_rows(
            connection, project_uuid=project_uuid, created_at=created_at
        )
        connection.execute("PRAGMA user_version = 7")
        connection.commit()


def _tree_hashes(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _prepare_conversion_copy(
    root: Path,
) -> tuple[Path, Path, Path, dict[str, str], tuple[Path, ...], tuple[Path, ...]]:
    source_stage, selections, watched, archive_paths = _legacy_parse_stage(root)
    output = root / "b2"
    apply_conversion(
        source_stage=source_stage, output_stage=output, selections=selections
    )
    output_copy = root / "b2-copy"
    shutil.copytree(output, output_copy)
    import_legacy_source_history_stage(
        source_stage=source_stage,
        conversion_stage=output,
        output_stage_copy=output_copy,
        selections=selections,
        fetch_source_bindings={asset_id: {} for asset_id in selections},
    )
    return source_stage, output, output_copy, selections, watched, archive_paths


def test_legacy_parse_history_import_isolated_idempotent_and_resumable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (
        source_stage,
        conversion_stage,
        output_copy,
        selections,
        watched,
        archive_paths,
    ) = _prepare_conversion_copy(tmp_path)
    source_before = snapshot_hashes(watched)
    conversion_before = _tree_hashes(conversion_stage)
    b1_store_paths = tuple(
        output_copy / "internal" / "workspaces" / workspace_id / "source-store.sqlite3"
        for workspace_id in selections.values()
    )
    b1_store_before = snapshot_hashes(b1_store_paths)
    progress = []

    original_copy = history_workspace.copy_or_verify_table
    original_raw_hash = history_rows.sha256_file
    monkeypatch.setattr(
        history_rows,
        "sha256_file",
        lambda _path: (0, "0" * 64),
    )
    with pytest.raises(ConversionError) as raw_failure:
        import_legacy_parse_history_stage(
            source_stage=source_stage,
            conversion_stage=conversion_stage,
            output_stage_copy=output_copy,
            selections=selections,
        )
    assert raw_failure.value.code == "legacy_parse_b1_raw_file_mismatch"
    monkeypatch.setattr(history_rows, "sha256_file", original_raw_hash)

    def inject_missing_post(**kwargs: Any) -> int:
        result = original_copy(**kwargs)
        if kwargs["operation"].source_table == "post_references":
            target = kwargs["target"]
            target.execute("PRAGMA defer_foreign_keys = ON")
            target.execute(
                "INSERT INTO post_observations "
                "(id, parse_id, post_id, ordinal, header_raw, body) "
                "VALUES (999, 1, 999, 999, 'fixture orphan', 'fixture orphan')"
            )
        return result

    monkeypatch.setattr(history_workspace, "copy_or_verify_table", inject_missing_post)
    with pytest.raises(ConversionError) as foreign_key_failure:
        import_legacy_parse_history_stage(
            source_stage=source_stage,
            conversion_stage=conversion_stage,
            output_stage_copy=output_copy,
            selections=selections,
        )
    assert foreign_key_failure.value.code == "legacy_parse_fk_violation"

    def fail_once(**kwargs: object) -> int:
        result = original_copy(**kwargs)  # type: ignore[arg-type]
        if kwargs["operation"].source_table == "parse_records":  # type: ignore[union-attr]
            raise RuntimeError("fixture interruption")
        return result

    monkeypatch.setattr(history_workspace, "copy_or_verify_table", fail_once)
    with pytest.raises(ConversionError) as failure:
        import_legacy_parse_history_stage(
            source_stage=source_stage,
            conversion_stage=conversion_stage,
            output_stage_copy=output_copy,
            selections=selections,
            progress_callback=progress.append,
        )
    assert failure.value.code == "legacy_parse_history_import_failed", repr(
        failure.value.__cause__
    )
    first_workspace = selections[sorted(selections)[0]]
    workspace_root = output_copy / "internal" / "workspaces" / first_workspace
    wip_path = workspace_root / "legacy-parse-history.sqlite3.wip"
    final_path = workspace_root / "legacy-parse-history.sqlite3"
    assert wip_path.is_file()
    assert not final_path.exists()
    with closing(
        sqlite3.connect(f"file:{wip_path.as_posix()}?mode=ro", uri=True)
    ) as db:
        assert db.execute(
            "SELECT status FROM legacy_parse_history_imports WHERE singleton=1"
        ).fetchone() == ("in_progress",)
        assert db.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
            "AND name='parse_records'"
        ).fetchone() == (0,)

    monkeypatch.setattr(history_workspace, "copy_or_verify_table", original_copy)
    imported = import_legacy_parse_history_stage(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        output_stage_copy=output_copy,
        selections=selections,
        progress_callback=progress.append,
    )
    assert imported["status"] == "complete"
    assert imported["archive_count"] == 2
    assert imported["table_count"] == 2 * len(LEGACY_PARSE_TABLE_ORDER)
    assert any(item.phase == "table_rows" for item in progress)
    assert all(not item["reused"] for item in imported["workspaces"])
    assert snapshot_hashes(watched) == source_before
    assert _tree_hashes(conversion_stage) == conversion_before
    assert snapshot_hashes(b1_store_paths) == b1_store_before

    for workspace_id in selections.values():
        database = (
            output_copy
            / "internal"
            / "workspaces"
            / workspace_id
            / "legacy-parse-history.sqlite3"
        )
        with closing(
            sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)
        ) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (1,)
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
            assert db.execute(
                "SELECT id, page_kind, status FROM parse_records ORDER BY id"
            ).fetchall() == [
                (1, "board_index", "succeeded"),
                (2, "thread", "partial"),
                (3, "aggregator_index", "failed"),
                (4, "aggregator_article", "unsupported"),
                (5, "unknown", "succeeded"),
            ]
            assert db.execute(
                "SELECT id, status, error_kind, error_message "
                "FROM fetch_records ORDER BY id"
            ).fetchall() == [
                (1, "succeeded", None, None),
                (2, "failed", "fixture_transport", None),
            ]
            assert db.execute(
                "SELECT id, ordinal, post_id, name_raw, body_state "
                "FROM post_observations ORDER BY id"
            ).fetchall() == [
                (1, 17, 1, None, "present"),
                (2, 23, None, None, "missing"),
            ]
            assert db.execute(
                "SELECT ordinal, kind, reference_text FROM post_references"
            ).fetchall() == [(9, "quote", ">>42")]

    for path in b1_store_paths:
        with closing(
            sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        ) as db:
            assert db.execute(
                "SELECT id, status, source_id, capture_id "
                "FROM legacy_fetch_records ORDER BY id"
            ).fetchall() == [
                (1, "succeeded", None, None),
                (2, "failed", None, None),
            ]

    stable_copy = _tree_hashes(output_copy)
    repeated = import_legacy_parse_history_stage(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        output_stage_copy=output_copy,
        selections=selections,
    )
    assert all(item["reused"] for item in repeated["workspaces"])
    assert _tree_hashes(output_copy) == stable_copy
    stage_state = json.loads(
        (output_copy / "legacy-parse-history-import.json").read_text(encoding="utf-8")
    )
    with pytest.raises(ConversionError) as conflict:
        write_stage_state(
            output_copy,
            operation_sha256="0" * 64,
            backup_set_id=str(stage_state["backup_set_id"]),
            status="in_progress",
        )
    assert conflict.value.code == "legacy_parse_identity_conflict"
    assert _tree_hashes(output_copy) == stable_copy


def test_legacy_parse_history_import_rejects_b2_row_hash_mismatch(
    tmp_path: Path,
) -> None:
    source_stage, conversion_stage, output_copy, selections, watched, _ = (
        _prepare_conversion_copy(tmp_path)
    )
    ledger_path = conversion_stage / "migration-ledger.sqlite3"
    with closing(sqlite3.connect(ledger_path)) as ledger:
        row = ledger.execute(
            "SELECT workspace_id, archive_uuid, legacy_pk_json FROM row_crosswalk "
            "WHERE source_table='parse_records' ORDER BY legacy_pk_json LIMIT 1"
        ).fetchone()
        assert row is not None
        ledger.execute(
            "UPDATE row_crosswalk SET source_hash=? WHERE workspace_id=? "
            "AND archive_uuid=? AND source_table='parse_records' AND legacy_pk_json=?",
            ("f" * 64, *row),
        )
        ledger.commit()
    conversion_before = _tree_hashes(conversion_stage)
    source_before = snapshot_hashes(watched)
    with pytest.raises(ConversionError) as failure:
        import_legacy_parse_history_stage(
            source_stage=source_stage,
            conversion_stage=conversion_stage,
            output_stage_copy=output_copy,
            selections=selections,
        )
    assert failure.value.code == "history_ledger_row_mismatch", repr(
        failure.value.__cause__
    )
    assert _tree_hashes(conversion_stage) == conversion_before
    assert snapshot_hashes(watched) == source_before


def test_legacy_parse_history_schema_rejects_missing_fk_dependency(
    tmp_path: Path,
) -> None:
    fixture = make_fixture(tmp_path)
    archive_path = fixture.archive_paths[0]
    _create_parse_archive(
        archive_path,
        project_uuid=fixture.archive_ids[0],
        artifact=fixture.raw_paths[0],
        raw_relative_path=f"raw/{fixture.raw_paths[0].name}",
        index=0,
    )
    with closing(sqlite3.connect(archive_path)) as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute("DROP TABLE threads")
        with pytest.raises(ValueError, match="legacy_parse_dependency_missing"):
            validate_legacy_parse_schema(connection)


def test_phase7_runner_updates_existing_copy_and_resumes_same_identity(
    tmp_path: Path,
) -> None:
    source_stage, conversion_stage, output_copy, selections, watched, _ = (
        _prepare_conversion_copy(tmp_path)
    )
    source_before = snapshot_hashes(watched)
    conversion_before = _tree_hashes(conversion_stage)
    b1_store_paths = tuple(
        output_copy / "internal" / "workspaces" / workspace_id / "source-store.sqlite3"
        for workspace_id in selections.values()
    )
    b1_store_before = snapshot_hashes(b1_store_paths)
    log_path = tmp_path / "phase7-runner.jsonl"

    first = history_runner.run_legacy_parse_history_import(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        copy_path=output_copy,
        log_path=log_path,
    )
    after_first = _tree_hashes(output_copy)
    resumed = history_runner.run_legacy_parse_history_import(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        copy_path=output_copy,
        log_path=log_path,
    )
    after_resume = _tree_hashes(output_copy)
    verified = history_runner.verify_legacy_parse_history_completion(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        copy_path=output_copy,
        log_path=log_path,
    )

    records = [
        json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()
    ]
    assert first["status"] == resumed["status"] == "complete"
    assert first["archive_count"] == resumed["archive_count"] == len(selections)
    assert first["table_count"] == resumed["table_count"]
    assert first["row_count"] == resumed["row_count"]
    assert after_first == after_resume
    assert verified["validation_scope"] == "completion_markers_only"
    assert [item["event"] for item in records].count("run_started") == 3
    assert any(item["event"] == "verify_complete" for item in records)
    assert snapshot_hashes(watched) == source_before
    assert _tree_hashes(conversion_stage) == conversion_before
    assert snapshot_hashes(b1_store_paths) == b1_store_before
