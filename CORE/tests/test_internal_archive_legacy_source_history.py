from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest

from novel_core.internal_archive_source_store import (
    InternalArchiveSourceStore,
    LegacySourceHistoryConflictError,
    SourceMetadataConflictError,
)


@dataclass(frozen=True)
class LegacySourceSeedInput:
    id: int
    project_id: str
    url: str
    kind: str
    created_at: str
    source_row_sha256: str


@dataclass(frozen=True)
class LegacyFetchRecordInput:
    id: int
    project_id: str
    source_kind: str
    requested_url: str | None
    final_url: str | None
    import_name: str | None
    started_at: str
    finished_at: str
    http_status: int | None
    content_type: str | None
    charset_hint: str | None
    artifact_sha256: str | None
    status: str
    error_kind: str | None
    error_message: str | None
    source_row_sha256: str


def _store(tmp_path: Path, label: str = "workspace") -> InternalArchiveSourceStore:
    return InternalArchiveSourceStore.initialize(
        tmp_path / label, workspace_id=str(uuid4())
    )


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _seed(
    project_id: str,
    *,
    source_id: int = 7,
    url: str = "https://example.invalid/board",
    kind: str = "board_index",
    created_at: str = "2026-12-01T00:00:00+00:00",
) -> LegacySourceSeedInput:
    return LegacySourceSeedInput(
        id=source_id,
        project_id=project_id,
        url=url,
        kind=kind,
        created_at=created_at,
        source_row_sha256=_digest(
            json.dumps([source_id, project_id, url, kind, created_at])
        ),
    )


def _fetch(
    project_id: str,
    *,
    fetch_id: int = 11,
    source_kind: str = "http",
    requested_url: str | None = "https://example.invalid/board",
    final_url: str | None = "https://example.invalid/board",
    import_name: str | None = None,
    started_at: str = "2026-12-01T00:00:01+00:00",
    finished_at: str = "2026-12-01T00:00:02+00:00",
    http_status: int | None = 200,
    content_type: str | None = "text/html",
    charset_hint: str | None = "utf-8",
    artifact_sha256: str | None = None,
    status: str = "succeeded",
    error_kind: str | None = None,
    error_message: str | None = None,
) -> LegacyFetchRecordInput:
    values = [
        fetch_id,
        project_id,
        source_kind,
        requested_url,
        final_url,
        import_name,
        started_at,
        finished_at,
        http_status,
        content_type,
        charset_hint,
        artifact_sha256,
        status,
        error_kind,
        error_message,
    ]
    return LegacyFetchRecordInput(
        id=fetch_id,
        project_id=project_id,
        source_kind=source_kind,
        requested_url=requested_url,
        final_url=final_url,
        import_name=import_name,
        started_at=started_at,
        finished_at=finished_at,
        http_status=http_status,
        content_type=content_type,
        charset_hint=charset_hint,
        artifact_sha256=artifact_sha256,
        status=status,
        error_kind=error_kind,
        error_message=error_message,
        source_row_sha256=_digest(json.dumps(values)),
    )


def _add_projected_raw(
    store: InternalArchiveSourceStore,
    payload: bytes,
    *,
    created_at: str = "2026-12-01T00:00:00+00:00",
) -> str:
    digest = hashlib.sha256(payload).hexdigest()
    relative_path = f"raw/{digest}.bin"
    (store.raw_root / f"{digest}.bin").write_bytes(payload)
    with closing(sqlite3.connect(store.database_path)) as connection:
        connection.execute(
            "INSERT INTO raw_artifacts VALUES (?, ?, ?, ?)",
            (digest, len(payload), relative_path, created_at),
        )
        connection.commit()
    return digest


def _import(
    store: InternalArchiveSourceStore,
    project_id: str,
    *,
    source_seeds: tuple[LegacySourceSeedInput, ...] = (),
    fetch_records: tuple[LegacyFetchRecordInput, ...] = (),
    fetch_source_bindings: dict[int, int] | None = None,
    backup_set_id: str | None = None,
    source_database_sha256: str | None = None,
):
    return store.import_legacy_source_history(
        backup_set_id=backup_set_id or str(uuid4()),
        archive_project_uuid=project_id,
        source_database_sha256=source_database_sha256 or _digest("db-fixture"),
        source_seeds=source_seeds,
        fetch_records=fetch_records,
        fetch_source_bindings=fetch_source_bindings or {},
    )


def test_legacy_history_import_entrypoint_is_available() -> None:
    assert hasattr(InternalArchiveSourceStore, "import_legacy_source_history")


def test_seed_only_import_is_exact_immutable_and_idempotent(tmp_path: Path) -> None:
    store = _store(tmp_path)
    project_id = str(uuid4())
    seed = _seed(project_id, url="https://example.invalid/a?x=1#legacy")
    backup_set_id = str(uuid4())
    first = _import(
        store,
        project_id,
        source_seeds=(seed,),
        backup_set_id=backup_set_id,
    )
    repeated = _import(
        store,
        project_id,
        source_seeds=(seed,),
        backup_set_id=backup_set_id,
    )

    count, rows = store.list_legacy_source_seeds(archive_project_uuid=project_id)
    assert count == 1
    assert rows[0].url == seed.url
    assert rows[0].source_row_sha256 == seed.source_row_sha256
    assert rows[0].backup_set_id == backup_set_id
    assert rows[0].source_id is not None
    source = store.get_source(rows[0].source_id)
    assert source is not None
    assert source.source_key == seed.url
    assert source.archive_workspace_id == store.workspace_id
    assert source.archive_project_uuid == project_id
    assert source.archive_source_id == seed.id
    assert json.loads(source.provenance_json)["migration"] == "phase7-b1"
    assert first.imported_seed_count == 1
    assert repeated.reused_seed_count == 1
    assert store.list_captures()[0] == 0

    with closing(sqlite3.connect(store.database_path)) as connection:
        seed_columns = {
            str(row[1]): (str(row[2]), int(row[3]))
            for row in connection.execute("PRAGMA table_info(legacy_source_seeds)")
        }
        fetch_columns = {
            str(row[1]): (str(row[2]), int(row[3]))
            for row in connection.execute("PRAGMA table_info(legacy_fetch_records)")
        }
        assert {
            name: seed_columns[name]
            for name in ("id", "project_id", "url", "kind", "created_at")
        } == {
            "id": ("INTEGER", 1),
            "project_id": ("TEXT", 1),
            "url": ("TEXT", 1),
            "kind": ("TEXT", 1),
            "created_at": ("TEXT", 1),
        }
        assert {
            name: fetch_columns[name]
            for name in (
                "id",
                "project_id",
                "source_kind",
                "requested_url",
                "final_url",
                "import_name",
                "started_at",
                "finished_at",
                "http_status",
                "content_type",
                "charset_hint",
                "artifact_sha256",
                "status",
                "error_kind",
                "error_message",
            )
        } == {
            "id": ("INTEGER", 1),
            "project_id": ("TEXT", 1),
            "source_kind": ("TEXT", 1),
            "requested_url": ("TEXT", 0),
            "final_url": ("TEXT", 0),
            "import_name": ("TEXT", 0),
            "started_at": ("TEXT", 1),
            "finished_at": ("TEXT", 1),
            "http_status": ("INTEGER", 0),
            "content_type": ("TEXT", 0),
            "charset_hint": ("TEXT", 0),
            "artifact_sha256": ("TEXT", 0),
            "status": ("TEXT", 1),
            "error_kind": ("TEXT", 0),
            "error_message": ("TEXT", 0),
        }
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute(
                "UPDATE legacy_source_seeds SET url='https://changed.invalid'"
            )
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute("DELETE FROM legacy_source_seeds")


def test_fetch_failure_and_seedless_fetch_remain_history_only(tmp_path: Path) -> None:
    store = _store(tmp_path)
    project_id = str(uuid4())
    seed = _seed(project_id)
    failed = _fetch(
        project_id,
        fetch_id=12,
        requested_url=seed.url,
        final_url="https://example.invalid/final",
        http_status=503,
        content_type="text/plain",
        charset_hint="windows-1252",
        status="failed",
        error_kind="http_status",
        error_message="preserve the original failure text",
    )
    unbound = _fetch(
        project_id,
        fetch_id=13,
        requested_url="https://example.invalid/no-seed",
        artifact_sha256=None,
        status="failed",
        error_kind="transport",
        error_message="no source seed exists",
    )
    result = _import(
        store,
        project_id,
        source_seeds=(seed,),
        fetch_records=(failed, unbound),
        fetch_source_bindings={12: seed.id},
    )

    count, rows = store.list_legacy_fetch_records(archive_project_uuid=project_id)
    assert count == 2
    by_id = {row.id: row for row in rows}
    assert by_id[12].status == "failed"
    assert by_id[12].error_kind == "http_status"
    assert by_id[12].error_message == "preserve the original failure text"
    assert by_id[12].source_id is not None
    assert by_id[12].capture_id is None
    assert by_id[13].source_id is None
    assert by_id[13].capture_id is None
    assert result.projected_capture_count == 0
    assert store.list_captures()[0] == 0


def test_unbound_success_is_preserved_without_capture_projection(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    project_id = str(uuid4())
    digest = _add_projected_raw(store, b"history-only successful bytes")
    fetch = _fetch(project_id, artifact_sha256=digest)

    result = _import(store, project_id, fetch_records=(fetch,))

    stored = store.get_legacy_fetch_record(project_id, fetch.id)
    assert stored is not None
    assert stored.status == "succeeded"
    assert stored.artifact_sha256 == digest
    assert stored.source_id is None and stored.capture_id is None
    assert result.projected_capture_count == 0
    assert store.list_captures()[0] == 0


def test_binding_and_project_scope_must_resolve_before_commit(tmp_path: Path) -> None:
    store = _store(tmp_path)
    project_id = str(uuid4())
    digest = _add_projected_raw(store, b"binding scope fixture")
    fetch = _fetch(project_id, artifact_sha256=digest)
    with pytest.raises(LegacySourceHistoryConflictError, match="binding"):
        _import(
            store,
            project_id,
            fetch_records=(fetch,),
            fetch_source_bindings={fetch.id: 99},
        )
    with pytest.raises(LegacySourceHistoryConflictError, match="project"):
        _import(store, project_id, source_seeds=(_seed(str(uuid4())),))
    assert store.list_legacy_source_seeds()[0] == 0
    assert store.list_legacy_fetch_records()[0] == 0


def test_backup_identity_cannot_be_reused_with_changed_source_or_binding(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    project_id = str(uuid4())
    seed = _seed(project_id)
    backup_set_id = str(uuid4())
    _import(
        store,
        project_id,
        source_seeds=(seed,),
        backup_set_id=backup_set_id,
    )
    with pytest.raises(LegacySourceHistoryConflictError, match="backup identity"):
        _import(
            store,
            project_id,
            source_seeds=(seed,),
            backup_set_id=backup_set_id,
            source_database_sha256=_digest("different database"),
        )
    assert store.list_legacy_source_seeds()[0] == 1


def test_bound_successful_fetch_projects_capture_without_losing_legacy_fields(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    project_id = str(uuid4())
    seed = _seed(project_id)
    digest = _add_projected_raw(store, b"legacy local fixture")
    local_fetch = _fetch(
        project_id,
        fetch_id=20,
        source_kind="local_file",
        requested_url="C:/old/path/source.html",
        final_url="C:/old/path/source.html",
        import_name="source.html",
        http_status=None,
        content_type=None,
        charset_hint="legacy-charset",
        artifact_sha256=digest,
    )

    result = _import(
        store,
        project_id,
        source_seeds=(seed,),
        fetch_records=(local_fetch,),
        fetch_source_bindings={local_fetch.id: seed.id},
    )

    stored = store.get_legacy_fetch_record(project_id, local_fetch.id)
    assert stored is not None
    assert stored.requested_url == local_fetch.requested_url
    assert stored.final_url == local_fetch.final_url
    assert stored.charset_hint == "legacy-charset"
    assert stored.source_id is not None
    assert stored.capture_id is not None
    capture = store.get_capture(stored.capture_id)
    assert capture is not None
    assert capture.capture.source_kind == "local_file"
    assert capture.capture.requested_url is None
    assert capture.capture.final_url is None
    assert capture.capture.import_name == "source.html"
    assert result.projected_capture_count == 1


def test_same_source_and_hash_share_capture_without_replacing_capture_metadata(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    project_id = str(uuid4())
    seed = _seed(project_id)
    digest = _add_projected_raw(store, b"same immutable response")
    first = _fetch(project_id, fetch_id=31, artifact_sha256=digest)
    second = _fetch(
        project_id,
        fetch_id=32,
        requested_url="https://example.invalid/redirect-alias",
        final_url="https://example.invalid/final-alias",
        started_at="2026-12-02T00:00:00+00:00",
        finished_at="2026-12-02T00:00:03+00:00",
        artifact_sha256=digest,
    )

    result = _import(
        store,
        project_id,
        source_seeds=(seed,),
        fetch_records=(first, second),
        fetch_source_bindings={first.id: seed.id, second.id: seed.id},
    )

    one = store.get_legacy_fetch_record(project_id, first.id)
    two = store.get_legacy_fetch_record(project_id, second.id)
    assert one is not None and two is not None
    assert one.capture_id == two.capture_id
    assert two.requested_url == second.requested_url
    assert two.started_at == second.started_at
    capture = store.get_capture(one.capture_id)
    assert capture is not None
    assert capture.capture.requested_url == first.requested_url
    assert capture.capture.started_at == first.started_at
    assert result.projected_capture_count == 1
    assert result.shared_capture_count == 1
    assert store.list_captures()[0] == 1


def test_changed_identity_payload_and_existing_source_mismatch_are_rejected(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    project_id = str(uuid4())
    original = _seed(project_id)
    _import(store, project_id, source_seeds=(original,))
    changed = _seed(project_id, url="https://example.invalid/changed")

    with pytest.raises(SourceMetadataConflictError):
        _import(store, project_id, source_seeds=(changed,))
    assert store.list_legacy_source_seeds(archive_project_uuid=project_id)[0] == 1

    other_store = _store(tmp_path, "mismatch")
    other_store.store_source_bytes(
        original.url,
        b"existing source bytes",
        seed_kind=original.kind,
        created_at=original.created_at,
        provenance_json='{"preexisting":true}',
        archive_workspace_id=other_store.workspace_id,
        archive_project_uuid=project_id,
        archive_source_id=original.id,
    )
    with pytest.raises(SourceMetadataConflictError):
        _import(other_store, project_id, source_seeds=(original,))
    assert other_store.list_legacy_source_seeds(archive_project_uuid=project_id)[0] == 0


def test_same_legacy_pk_is_scoped_by_workspace_and_raw_hash_mismatch_fails(
    tmp_path: Path,
) -> None:
    project_id = str(uuid4())
    first_store = _store(tmp_path, "first")
    second_store = _store(tmp_path, "second")
    first = _seed(project_id, url="https://example.invalid/first")
    second = _seed(project_id, url="https://example.invalid/second")
    _import(first_store, project_id, source_seeds=(first,))
    _import(second_store, project_id, source_seeds=(second,))
    first_source = first_store.list_legacy_source_seeds()[1][0].source_id
    second_source = second_store.list_legacy_source_seeds()[1][0].source_id
    assert first_source != second_source
    assert first_store.workspace_id != second_store.workspace_id

    failed_store = _store(tmp_path, "raw-mismatch")
    wrong_digest = _digest("different bytes")
    fetch = _fetch(project_id, artifact_sha256=wrong_digest)
    with pytest.raises(Exception, match="raw artifact"):
        _import(
            failed_store,
            project_id,
            source_seeds=(first,),
            fetch_records=(fetch,),
            fetch_source_bindings={fetch.id: first.id},
        )
    assert failed_store.list_legacy_source_seeds()[0] == 0
    assert failed_store.list_legacy_fetch_records()[0] == 0


def test_v3_store_migrates_history_tables_without_changing_existing_capture(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    saved = store.store_source_bytes("fixture:pre-v3", b"existing v3 bytes")
    with closing(sqlite3.connect(store.database_path)) as connection:
        trigger_names = tuple(
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )
        )
        for trigger_name in trigger_names:
            connection.execute(f'DROP TRIGGER "{trigger_name}"')
        for table in (
            "legacy_source_history_batches",
            "legacy_fetch_records",
            "legacy_source_seeds",
        ):
            connection.execute(f"DROP TABLE IF EXISTS {table}")
        connection.execute("PRAGMA user_version = 3")
        connection.commit()

    migrated = InternalArchiveSourceStore.open(store.root)

    with closing(sqlite3.connect(migrated.database_path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 4
    capture = migrated.get_capture(saved.capture.capture_id)
    assert capture is not None
    assert capture.capture.artifact.sha256 == saved.capture.artifact.sha256
    assert migrated.list_legacy_source_seeds()[0] == 0
