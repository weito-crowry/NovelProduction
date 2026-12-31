from __future__ import annotations

import hashlib
import io
import json
import shutil
import sqlite3
from contextlib import closing, redirect_stdout
from pathlib import Path
from uuid import uuid4

import pytest
from _phase6_backup_support import make_evidence, make_fixture, snapshot_hashes

import novel_core.phase6_conversion.operations as conversion_operations
from novel_core.internal_archive_source_store import InternalArchiveSourceStore
from novel_core.phase6_backup import backup_set, restore_stage
from novel_core.phase6_backup.models import BackupError, SourceRoot
from novel_core.phase6_conversion import (
    ConversionError,
    apply_conversion,
    dry_run_conversion,
    import_legacy_source_history_stage,
    resume_conversion,
    verify_backup_stage,
    verify_conversion_stage,
)
from novel_core.phase6_conversion.cli import main as conversion_cli_main


def _add_conversion_rows(fixture_paths: tuple[Path, ...]) -> None:
    for index, path in enumerate(fixture_paths):
        with closing(sqlite3.connect(path)) as connection:
            connection.execute(
                "ALTER TABLE raw_artifacts ADD COLUMN created_at TEXT "
                "NOT NULL DEFAULT '2026-12-01T00:00:00Z'"
            )
            connection.execute(
                "CREATE TABLE legacy_same_pk("
                "id INTEGER PRIMARY KEY, payload TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO legacy_same_pk VALUES (1, ?)",
                (f"private fixture workspace {index}",),
            )
            connection.execute(
                "CREATE TABLE fetch_records(id INTEGER PRIMARY KEY, status TEXT, "
                "error_kind TEXT, error_message TEXT)"
            )
            connection.execute(
                "INSERT INTO fetch_records VALUES (1, 'failed', 'fixture_error', "
                "'redacted synthetic failure')"
            )
            connection.execute(
                "CREATE TABLE curation_revisions(id INTEGER PRIMARY KEY, "
                "base_revision INTEGER, operations_json TEXT NOT NULL)"
            )
            connection.execute(
                "INSERT INTO curation_revisions VALUES (1, 0, '{\"fixture\":true}')"
            )
            connection.execute(
                "CREATE TABLE curation_relations(id INTEGER PRIMARY KEY, "
                "relation_type TEXT, status TEXT, replacement_text TEXT)"
            )
            connection.execute(
                "INSERT INTO curation_relations VALUES "
                "(1, 'correction', 'pending', 'synthetic fixture')"
            )
            connection.execute("CREATE TABLE unkeyed_legacy_notes(note TEXT)")
            connection.executemany(
                "INSERT INTO unkeyed_legacy_notes VALUES (?)",
                (("fixture-only",), ("fixture-only",)),
            )
            connection.commit()


def _complete_b1_stage(
    root: Path,
) -> tuple[Path, dict[str, str], tuple[Path, ...], Path]:
    fixture = make_fixture(root)
    _add_conversion_rows(fixture.archive_paths)
    watched = (*fixture.archive_paths, *fixture.raw_paths, fixture.story_path)
    backup = backup_set(
        roots=fixture.roots,
        destination_root=root / "backup-sets",
        backup_set_id=str(uuid4()),
        evidence=make_evidence(fixture.roots),
    )
    assert backup.status == "complete"
    stage = root / "b1-stages" / "restore-fixture"
    restored = restore_stage(backup_path=backup.path, stage_path=stage)
    assert restored.status == "complete"
    manifest = json.loads((stage / "backup-manifest.json").read_text(encoding="utf-8"))
    selections = {
        str(item["asset_id"]): str(uuid4())
        for item in manifest["databases"]
        if item["source_root_role"] == "archive"
    }
    return stage, selections, tuple(watched), root / "b1-stages"


def _tree_hashes(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _legacy_source_history_stage(
    root: Path,
) -> tuple[Path, dict[str, str], tuple[Path, ...]]:
    fixture = make_fixture(root)
    for index, path in enumerate(fixture.archive_paths):
        with closing(sqlite3.connect(path)) as connection:
            connection.execute(
                "ALTER TABLE raw_artifacts ADD COLUMN created_at TEXT "
                "NOT NULL DEFAULT '2026-12-01T00:00:00Z'"
            )
            connection.executescript(
                "CREATE TABLE source_seeds("
                "id INTEGER PRIMARY KEY, project_id TEXT NOT NULL, "
                "url TEXT NOT NULL, kind TEXT NOT NULL, created_at TEXT NOT NULL, "
                "UNIQUE(project_id, url));"
                "CREATE TABLE fetch_records("
                "id INTEGER PRIMARY KEY, project_id TEXT NOT NULL, "
                "source_kind TEXT NOT NULL, requested_url TEXT, final_url TEXT, "
                "import_name TEXT, started_at TEXT NOT NULL, "
                "finished_at TEXT NOT NULL, http_status INTEGER, content_type TEXT, "
                "charset_hint TEXT, artifact_sha256 TEXT REFERENCES raw_artifacts, "
                "status TEXT NOT NULL CHECK(status IN ('succeeded','failed')), "
                "error_kind TEXT, error_message TEXT);"
            )
            project_id = fixture.archive_ids[index]
            digest = hashlib.sha256(
                f"fixture archive artifact {index}".encode()
            ).hexdigest()
            connection.execute(
                "INSERT INTO source_seeds VALUES (1, ?, ?, 'board_index', ?)",
                (
                    project_id,
                    f"https://legacy.invalid/board/{index}?q=1#preserved",
                    "2026-12-01T00:00:00Z",
                ),
            )
            connection.executemany(
                """INSERT INTO fetch_records VALUES (
                       ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                   )""",
                (
                    (
                        1,
                        project_id,
                        "local_file",
                        f"C:/old/path/source-{index}.html",
                        f"C:/old/path/source-{index}.html",
                        f"source-{index}.html",
                        "2026-12-01T00:00:01Z",
                        "2026-12-01T00:00:02Z",
                        None,
                        None,
                        "legacy-charset",
                        digest,
                        "succeeded",
                        None,
                        None,
                    ),
                    (
                        2,
                        project_id,
                        "http",
                        f"https://legacy.invalid/alias/{index}",
                        f"https://legacy.invalid/final/{index}",
                        None,
                        "2026-12-02T00:00:01Z",
                        "2026-12-02T00:00:02Z",
                        200,
                        "text/html",
                        "utf-8",
                        digest,
                        "succeeded",
                        None,
                        None,
                    ),
                    (
                        3,
                        project_id,
                        "http",
                        f"https://legacy.invalid/no-seed/{index}",
                        None,
                        None,
                        "2026-12-03T00:00:01Z",
                        "2026-12-03T00:00:02Z",
                        None,
                        None,
                        None,
                        None,
                        "failed",
                        "transport",
                        "synthetic failure",
                    ),
                ),
            )
            connection.commit()

    backup = backup_set(
        roots=fixture.roots,
        destination_root=root / "backup-sets",
        backup_set_id=str(uuid4()),
        evidence=make_evidence(fixture.roots),
    )
    assert backup.status == "complete"
    stage = root / "b1-stages" / "legacy-source-history"
    restored = restore_stage(backup_path=backup.path, stage_path=stage)
    assert restored.status == "complete"
    manifest = json.loads((stage / "backup-manifest.json").read_text(encoding="utf-8"))
    selections = {
        str(item["asset_id"]): str(uuid4())
        for item in manifest["databases"]
        if item["source_root_role"] == "archive"
    }
    return stage, selections, fixture.archive_paths


def test_legacy_source_history_import_uses_b2_ledger_and_independent_copy(
    tmp_path: Path,
) -> None:
    stage, selections, watched = _legacy_source_history_stage(tmp_path)
    source_watched_before = snapshot_hashes(watched)
    output = tmp_path / "b2"
    apply_conversion(source_stage=stage, output_stage=output, selections=selections)
    output_before = _tree_hashes(output)
    stage_before = _tree_hashes(stage)
    output_copy = tmp_path / "copy"
    shutil.copytree(output, output_copy)
    asset_bindings = {asset_id: {1: 1, 2: 1} for asset_id in selections}

    first = import_legacy_source_history_stage(
        source_stage=stage,
        conversion_stage=output,
        output_stage_copy=output_copy,
        selections=selections,
        fetch_source_bindings=asset_bindings,
    )
    assert first["status"] == "complete"
    assert first["archive_count"] == 2
    assert all(item["imported_seed_count"] == 1 for item in first["archives"])
    assert all(item["imported_fetch_count"] == 3 for item in first["archives"])
    assert all(item["projected_capture_count"] == 1 for item in first["archives"])
    assert all(item["shared_capture_count"] == 1 for item in first["archives"])
    assert verify_conversion_stage(output_copy)["status"] == "complete"

    repeated = import_legacy_source_history_stage(
        source_stage=stage,
        conversion_stage=output,
        output_stage_copy=output_copy,
        selections=selections,
        fetch_source_bindings=asset_bindings,
    )
    assert all(item["reused_seed_count"] == 1 for item in repeated["archives"])
    assert all(item["reused_fetch_count"] == 3 for item in repeated["archives"])
    assert _tree_hashes(output) == output_before
    assert _tree_hashes(stage) == stage_before
    assert snapshot_hashes(watched) == source_watched_before

    for asset_id, workspace_id in selections.items():
        store = InternalArchiveSourceStore.open(
            output_copy / "internal" / "workspaces" / workspace_id
        )
        project_id = next(
            str(item["project_uuid"])
            for item in first["archives"]
            if item["asset_id"] == asset_id
        )
        seed_count, seeds = store.list_legacy_source_seeds(
            archive_project_uuid=project_id
        )
        fetch_count, fetches = store.list_legacy_fetch_records(
            archive_project_uuid=project_id
        )
        assert seed_count == 1 and seeds[0].source_id is not None
        assert fetch_count == 3
        by_id = {item.id: item for item in fetches}
        assert by_id[1].charset_hint == "legacy-charset"
        assert by_id[1].capture_id == by_id[2].capture_id
        assert by_id[3].status == "failed"
        assert by_id[3].source_id is None and by_id[3].capture_id is None
        assert store.list_captures()[0] == 1

    assert _tree_hashes(output) == output_before


def test_legacy_history_import_rejects_wrong_raw_crosswalk_key_read_only(
    tmp_path: Path,
) -> None:
    stage, selections, _watched = _legacy_source_history_stage(tmp_path)
    output = tmp_path / "b2"
    apply_conversion(source_stage=stage, output_stage=output, selections=selections)
    output_copy = tmp_path / "copy"
    shutil.copytree(output, output_copy)
    for ledger_path in (
        output / "migration-ledger.sqlite3",
        output_copy / "migration-ledger.sqlite3",
    ):
        with closing(sqlite3.connect(ledger_path)) as ledger:
            row = ledger.execute(
                "SELECT workspace_id, archive_uuid, legacy_pk_json "
                "FROM row_crosswalk WHERE source_table='raw_artifacts' LIMIT 1"
            ).fetchone()
            assert row is not None
            ledger.execute(
                """UPDATE row_crosswalk SET target_key_json = ?
                   WHERE workspace_id = ? AND archive_uuid = ?
                     AND source_table = 'raw_artifacts' AND legacy_pk_json = ?""",
                (json.dumps("0" * 64), *row),
            )
            ledger.commit()
    original_before = _tree_hashes(output)
    with pytest.raises(ConversionError) as error:
        import_legacy_source_history_stage(
            source_stage=stage,
            conversion_stage=output,
            output_stage_copy=output_copy,
            selections=selections,
            fetch_source_bindings={asset_id: {1: 1} for asset_id in selections},
        )
    assert error.value.code == "history_ledger_row_mismatch"
    assert _tree_hashes(output) == original_before


def test_stage_conversion_projects_exact_raw_and_keeps_legacy_lineage(
    tmp_path: Path,
) -> None:
    stage, selections, watched, _stage_parent = _complete_b1_stage(tmp_path)
    source_before = _tree_hashes(stage)
    source_watched_before = snapshot_hashes(watched)
    output = tmp_path / "phase6b2-output"

    plan = dry_run_conversion(source_stage=stage, selections=selections)
    assert plan["status"] == "dry_run"
    assert plan["archive_database_count"] == 2
    assert plan["target_candidate_count"] == 2
    assert plan["projected_count"] == 2
    assert plan["full_parity"] is False
    assert not output.exists()

    result = apply_conversion(
        source_stage=stage,
        output_stage=output,
        selections=selections,
    )
    assert result["status"] == "complete"
    assert result["projected_count"] == 2
    assert result["unprojected_count"] > 0
    assert result["full_parity"] is False
    assert result["source_stage"] == "verified"
    table_summaries = {
        str(item["source_table"]): item for item in result["table_summaries"]
    }
    assert table_summaries["raw_artifacts"]["projected_count"] == 2
    assert table_summaries["raw_artifacts"]["status"] == "projected"
    assert table_summaries["fetch_records"]["unprojected_count"] == 2
    assert table_summaries["fetch_records"]["status"] == "unprojected_legacy_preserved"
    verified_output = verify_conversion_stage(output)
    assert verified_output["status"] == result["status"]
    assert verified_output["source_row_count"] == result["source_row_count"]
    assert _tree_hashes(stage) == source_before
    assert snapshot_hashes(watched) == source_watched_before

    ledger_path = output / "migration-ledger.sqlite3"
    with closing(
        sqlite3.connect(f"{ledger_path.as_uri()}?mode=ro", uri=True)
    ) as ledger:
        same_pk = ledger.execute(
            "SELECT workspace_id, source_hash, transform_status "
            "FROM row_crosswalk WHERE source_table='legacy_same_pk' "
            "AND legacy_pk_json LIKE '%\"value\":1%' ORDER BY workspace_id"
        ).fetchall()
        assert len(same_pk) == 2
        assert same_pk[0][0] != same_pk[1][0]
        assert same_pk[0][1] != same_pk[1][1]
        assert {str(row[2]) for row in same_pk} == {"unprojected_legacy_preserved"}
        failed_fetch = ledger.execute(
            "SELECT transform_status, reason FROM row_crosswalk "
            "WHERE source_table='fetch_records'"
        ).fetchall()
        assert len(failed_fetch) == 2
        assert all(row[0] == "unprojected_legacy_preserved" for row in failed_fetch)
        revisions = ledger.execute(
            "SELECT transform_status FROM row_crosswalk "
            "WHERE source_table IN ('curation_revisions', 'curation_relations')"
        ).fetchall()
        assert len(revisions) == 4
        assert all(row[0] == "unprojected_legacy_preserved" for row in revisions)
        unkeyed = ledger.execute(
            "SELECT legacy_pk_json, source_hash FROM row_crosswalk "
            "WHERE source_table='unkeyed_legacy_notes' ORDER BY legacy_pk_json"
        ).fetchall()
        assert len(unkeyed) == 4
        assert len({str(row[0]) for row in unkeyed}) == 2

    for workspace_id in selections.values():
        source_store = output / "internal" / "workspaces" / workspace_id
        with closing(
            sqlite3.connect(
                f"{(source_store / 'source-store.sqlite3').as_uri()}?mode=ro",
                uri=True,
            )
        ) as target:
            assert (
                target.execute("SELECT count(*) FROM raw_artifacts").fetchone()[0] == 1
            )
            assert target.execute("SELECT count(*) FROM sources").fetchone()[0] == 0
            assert (
                target.execute("SELECT count(*) FROM source_captures").fetchone()[0]
                == 0
            )
    assert not (output / "story.db").exists()
    assert not (output / "registry.sqlite3").exists()
    assert (output / "conversion-report.json").exists()


def test_source_bound_verify_rejects_target_created_at_change_and_resume(
    tmp_path: Path,
) -> None:
    stage, selections, _watched, _stage_parent = _complete_b1_stage(tmp_path)
    source_before = _tree_hashes(stage)
    output = tmp_path / "phase6b2-created-at-check"
    apply_conversion(source_stage=stage, output_stage=output, selections=selections)
    workspace_id = next(iter(selections.values()))
    target_db = (
        output / "internal" / "workspaces" / workspace_id / "source-store.sqlite3"
    )

    cli_output = io.StringIO()
    with redirect_stdout(cli_output):
        assert (
            conversion_cli_main(
                [
                    "verify",
                    "--source-stage",
                    str(stage),
                    "--output-stage",
                    str(output),
                ]
            )
            == 0
        )
    assert json.loads(cli_output.getvalue())["output_stage"] == "verified"

    with closing(sqlite3.connect(target_db)) as target:
        target.execute("UPDATE raw_artifacts SET created_at='1999-01-01T00:00:00Z'")
        target.commit()

    # This output-only check cannot establish that metadata still matches B1.
    assert verify_conversion_stage(output)["status"] == "complete"
    cli_output = io.StringIO()
    with redirect_stdout(cli_output):
        assert (
            conversion_cli_main(
                [
                    "verify",
                    "--source-stage",
                    str(stage),
                    "--output-stage",
                    str(output),
                ]
            )
            == 2
        )
    assert json.loads(cli_output.getvalue())["reason"] == (
        "target_artifact_metadata_mismatch"
    )
    with pytest.raises(ConversionError, match="target_artifact_metadata_mismatch"):
        resume_conversion(
            source_stage=stage,
            output_stage=output,
            selections=selections,
        )
    assert _tree_hashes(stage) == source_before


@pytest.mark.parametrize("target_rows", ["missing", "extra"])
def test_source_bound_verify_rejects_missing_or_extra_target_rows(
    tmp_path: Path, target_rows: str
) -> None:
    stage, selections, _watched, _stage_parent = _complete_b1_stage(tmp_path)
    source_before = _tree_hashes(stage)
    output = tmp_path / f"phase6b2-target-row-{target_rows}"
    apply_conversion(source_stage=stage, output_stage=output, selections=selections)
    workspace_id = next(iter(selections.values()))
    target_db = (
        output / "internal" / "workspaces" / workspace_id / "source-store.sqlite3"
    )
    with closing(sqlite3.connect(target_db)) as target:
        if target_rows == "missing":
            target.execute("DELETE FROM raw_artifacts")
        else:
            target.execute(
                "INSERT INTO raw_artifacts VALUES (?, ?, ?, ?)",
                (
                    "f" * 64,
                    0,
                    f"raw/{'f' * 64}.bin",
                    "2026-12-01T00:00:00Z",
                ),
            )
        target.commit()

    cli_output = io.StringIO()
    with redirect_stdout(cli_output):
        assert (
            conversion_cli_main(
                [
                    "verify",
                    "--source-stage",
                    str(stage),
                    "--output-stage",
                    str(output),
                ]
            )
            == 2
        )
    assert json.loads(cli_output.getvalue())["status"] == "failed"
    assert _tree_hashes(stage) == source_before


def test_interrupted_conversion_resumes_and_completed_retry_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage, selections, _watched, _stage_parent = _complete_b1_stage(tmp_path)
    output = tmp_path / "phase6b2-resume"
    original_copy = conversion_operations._copy_verified_raw
    interrupted = False

    def interrupt_after_raw_copy(*args: object, **kwargs: object) -> None:
        nonlocal interrupted
        original_copy(*args, **kwargs)  # type: ignore[arg-type]
        if not interrupted:
            interrupted = True
            raise ConversionError("fixture_interruption")

    monkeypatch.setattr(
        conversion_operations, "_copy_verified_raw", interrupt_after_raw_copy
    )
    with pytest.raises(ConversionError, match="fixture_interruption"):
        apply_conversion(
            source_stage=stage,
            output_stage=output,
            selections=selections,
        )
    assert not output.exists()
    work_stage = output.with_name(f".{output.name}.b2wip")
    assert work_stage.is_dir()

    monkeypatch.setattr(conversion_operations, "_copy_verified_raw", original_copy)
    changed_selection = dict(selections)
    changed_selection[next(iter(changed_selection))] = str(uuid4())
    with pytest.raises(ConversionError, match="resume_identity_or_input_changed"):
        resume_conversion(
            source_stage=stage,
            output_stage=output,
            selections=changed_selection,
        )

    completed = resume_conversion(
        source_stage=stage,
        output_stage=output,
        selections=selections,
    )
    assert completed["status"] == "complete"
    assert completed["source_stage"] == "verified"
    assert (
        verify_conversion_stage(output)["source_row_count"]
        == completed["source_row_count"]
    )
    assert (
        resume_conversion(
            source_stage=stage,
            output_stage=output,
            selections=selections,
        )
        == completed
    )
    with pytest.raises(ConversionError, match="conversion_destination_exists"):
        apply_conversion(
            source_stage=stage,
            output_stage=output,
            selections=selections,
        )


def test_existing_output_is_never_replaced_and_changed_b1_input_is_rejected(
    tmp_path: Path,
) -> None:
    stage, selections, _watched, _stage_parent = _complete_b1_stage(tmp_path)
    output = tmp_path / "already-used"
    output.mkdir()
    marker = output / "preserve.txt"
    marker.write_text("keep", encoding="utf-8")
    with pytest.raises(ConversionError, match="conversion_destination_exists"):
        apply_conversion(
            source_stage=stage,
            output_stage=output,
            selections=selections,
        )
    assert marker.read_text(encoding="utf-8") == "keep"

    manifest = json.loads((stage / "backup-manifest.json").read_text(encoding="utf-8"))
    archive = next(
        item for item in manifest["databases"] if item["source_root_role"] == "archive"
    )
    database = stage / archive["backup_relative_path"]
    with closing(sqlite3.connect(database)) as connection:
        connection.execute(
            "UPDATE legacy_same_pk SET payload='changed fixture input' WHERE id=1"
        )
        connection.commit()
    with pytest.raises(ConversionError, match="source_stage_validation_failed"):
        dry_run_conversion(source_stage=stage, selections=selections)


@pytest.mark.parametrize(
    "fixture_options",
    [
        {"missing_duplicate_raw": True},
        {"tamper_raw": True},
    ],
)
def test_b1_partial_missing_or_mismatched_raw_never_reaches_apply(
    tmp_path: Path, fixture_options: dict[str, bool]
) -> None:
    fixture = make_fixture(tmp_path, **fixture_options)
    backup = backup_set(
        roots=fixture.roots,
        destination_root=tmp_path / "backup-sets",
        backup_set_id=str(uuid4()),
        evidence=make_evidence(fixture.roots),
    )
    assert backup.status == "partial"
    stage = tmp_path / "rejected-stage"
    with pytest.raises(BackupError):
        restore_stage(backup_path=backup.path, stage_path=stage)
    with pytest.raises(ConversionError):
        verify_backup_stage(stage)
    assert not stage.exists()


def test_b1_untrusted_legacy_raw_path_is_rejected_before_restore(
    tmp_path: Path,
) -> None:
    fixture = make_fixture(tmp_path)
    with closing(sqlite3.connect(fixture.archive_paths[0])) as connection:
        connection.execute("UPDATE raw_artifacts SET relative_path='../outside.bin'")
        connection.commit()
    backup = backup_set(
        roots=fixture.roots,
        destination_root=tmp_path / "backup-sets",
        backup_set_id=str(uuid4()),
        evidence=make_evidence(fixture.roots),
    )
    assert backup.status == "partial"
    stage = tmp_path / "rejected-stage"
    with pytest.raises(BackupError):
        restore_stage(backup_path=backup.path, stage_path=stage)
    assert not stage.exists()
    assert not (tmp_path / "outside.bin").exists()


def _write_archive(path: Path, project_uuid: str, payload: bytes) -> None:
    path.parent.mkdir(parents=True)
    raw_dir = path.parent / "raw"
    raw_dir.mkdir()
    digest = hashlib.sha256(payload).hexdigest()
    (raw_dir / f"{digest}.bin").write_bytes(payload)
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(
            "CREATE TABLE projects(id TEXT PRIMARY KEY);"
            "CREATE TABLE raw_artifacts(sha256 TEXT PRIMARY KEY, "
            "size_bytes INTEGER NOT NULL, relative_path TEXT NOT NULL, "
            "created_at TEXT NOT NULL);"
            "CREATE TABLE schema_migrations(version TEXT, checksum TEXT);"
            "PRAGMA user_version=7;"
        )
        connection.execute("INSERT INTO projects VALUES (?)", (project_uuid,))
        connection.execute(
            "INSERT INTO raw_artifacts VALUES (?, ?, ?, ?)",
            (digest, len(payload), f"raw/{digest}.bin", "2026-12-01T00:00:00Z"),
        )
        connection.commit()


def test_duplicate_uuid_isolated_archive_is_not_active_conversion_input(
    tmp_path: Path,
) -> None:
    project_uuid = str(uuid4())
    active_root = tmp_path / "active"
    isolated_root = tmp_path / "a06-copy"
    _write_archive(active_root / "archive.sqlite3", project_uuid, b"same fixture raw")
    _write_archive(
        isolated_root / "nested" / "archive.sqlite3", project_uuid, b"same fixture raw"
    )
    roots = (
        SourceRoot("archive", "aa", active_root),
        SourceRoot("isolated_archive", "a06", isolated_root),
    )
    backup = backup_set(
        roots=roots,
        destination_root=tmp_path / "backup-sets",
        backup_set_id=str(uuid4()),
        evidence=make_evidence(roots),
    )
    assert backup.status == "complete"
    stage = tmp_path / "b1-stages" / "restore-duplicate"
    assert restore_stage(backup_path=backup.path, stage_path=stage).status == "complete"
    manifest = json.loads((stage / "backup-manifest.json").read_text(encoding="utf-8"))
    active = next(
        item for item in manifest["databases"] if item["source_root_role"] == "archive"
    )
    isolated = next(
        item
        for item in manifest["databases"]
        if item["source_root_role"] == "isolated_archive"
    )
    assert isolated["identity"]["active_dataset_eligible"] is False
    active_id = str(active["asset_id"])
    stable_id = str(uuid4())
    assert (
        dry_run_conversion(
            source_stage=stage,
            selections={active_id: stable_id},
        )["projected_count"]
        == 1
    )
    with pytest.raises(ConversionError, match="archive_database_not_active_eligible"):
        dry_run_conversion(
            source_stage=stage,
            selections={str(isolated["asset_id"]): str(uuid4())},
        )


def test_phase6b2_cli_fixture_dogfood(tmp_path: Path) -> None:
    stage, selections, _watched, _stage_parent = _complete_b1_stage(tmp_path)
    output = tmp_path / "phase6b2-cli-output"

    def run(arguments: list[str]) -> dict[str, object]:
        captured = io.StringIO()
        with redirect_stdout(captured):
            assert conversion_cli_main(arguments) == 0
        return json.loads(captured.getvalue())

    assert run(["verify", "--source-stage", str(stage)])["status"] == "complete"
    selection_args = [
        argument
        for asset_id, workspace_id in selections.items()
        for argument in ("--archive", f"{asset_id}={workspace_id}")
    ]
    assert (
        run(["dry-run", "--source-stage", str(stage), *selection_args])["status"]
        == "dry_run"
    )
    assert (
        run(
            [
                "apply",
                "--source-stage",
                str(stage),
                "--output-stage",
                str(output),
                *selection_args,
            ]
        )["status"]
        == "complete"
    )
    assert (
        run(
            [
                "verify",
                "--source-stage",
                str(stage),
                "--output-stage",
                str(output),
            ]
        )["output_stage"]
        == "verified"
    )
    assert (
        run(
            [
                "resume",
                "--source-stage",
                str(stage),
                "--output-stage",
                str(output),
                *selection_args,
            ]
        )["status"]
        == "complete"
    )
