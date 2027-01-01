from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from _phase6_backup_support import make_fixture, snapshot_hashes
from test_phase6_conversion_legacy_parse_history import (
    _create_parse_archive,
    _prepare_conversion_copy,
    _tree_hashes,
)

from novel_core.phase6_conversion import (
    ConversionError,
    import_legacy_classification_semantic_history_stage,
)
from novel_core.phase6_conversion import (
    legacy_classification_semantic_history_schema as history_schema,
)
from novel_core.phase6_conversion import (
    legacy_classification_semantic_history_workspace as classification_workspace,
)


def test_classification_semantic_history_import_preserves_legacy_closure_and_reuses(
    tmp_path: Path,
) -> None:
    source_stage, conversion_stage, output_copy, selections, watched, archive_paths = (
        _prepare_conversion_copy(tmp_path)
    )
    source_before = snapshot_hashes(watched)
    source_stage_before = _tree_hashes(source_stage)
    conversion_before = _tree_hashes(conversion_stage)
    b1_store_paths = tuple(
        output_copy / "internal" / "workspaces" / workspace_id / "source-store.sqlite3"
        for workspace_id in selections.values()
    )
    b1_store_before = snapshot_hashes(b1_store_paths)

    imported = import_legacy_classification_semantic_history_stage(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        output_stage_copy=output_copy,
        selections=selections,
    )

    expected_tables = {
        "projects",
        "raw_artifacts",
        "boards",
        "aggregate_articles",
        "fetch_records",
        "threads",
        "parse_records",
        "posts",
        "post_observations",
        "listed_posts",
        "author_identities",
        "match_runs",
        "match_candidates",
        "classification_runs",
        "classification_run_articles",
        "post_classifications",
        "classification_post_observations",
        "classification_listed_items",
        "classification_listed_candidates",
        "semantic_tasks",
        "semantic_task_context",
        "semantic_results",
    }
    metadata_tables = {
        "legacy_classification_semantic_history_imports",
        "legacy_classification_semantic_history_tables",
        "legacy_classification_semantic_history_row_hashes",
    }
    ledger_path = conversion_stage / "migration-ledger.sqlite3"
    workspace_row_counts: dict[str, int] = {}
    with closing(
        sqlite3.connect(f"file:{ledger_path.as_posix()}?mode=ro", uri=True)
    ) as ledger:
        for workspace_id in selections.values():
            operations = ledger.execute(
                "SELECT source_table, source_row_count FROM operations "
                "WHERE workspace_id=?",
                (workspace_id,),
            ).fetchall()
            counts = {
                str(table): int(row_count)
                for table, row_count in operations
                if str(table) in expected_tables
            }
            assert set(counts) == expected_tables
            workspace_row_counts[workspace_id] = sum(counts.values())
    expected_row_count = sum(workspace_row_counts.values())
    assert imported["status"] == "complete"
    assert imported["workspace_count"] == len(selections) == 2
    assert imported["primary_table_count"] == 9 * len(selections)
    assert imported["primary_row_count"] == 9 * len(selections)
    assert imported["table_count"] == len(expected_tables) * len(selections)
    assert imported["row_count"] == expected_row_count
    assert imported["dependency_table_count"] == 13 * len(selections)
    assert (
        imported["dependency_row_count"]
        == expected_row_count - imported["primary_row_count"]
    )
    assert all(not item["reused"] for item in imported["workspaces"])

    marker = json.loads(
        (output_copy / "legacy-classification-semantic-history-import.json").read_text(
            encoding="utf-8"
        )
    )
    assert marker["status"] == "complete"
    assert marker["archive_count"] == len(selections)
    assert marker["table_count"] == imported["table_count"]
    assert marker["row_count"] == imported["row_count"]
    assert marker["primary_table_count"] == imported["primary_table_count"]
    assert marker["primary_row_count"] == imported["primary_row_count"]
    assert marker["dependency_table_count"] == imported["dependency_table_count"]
    assert marker["dependency_row_count"] == imported["dependency_row_count"]

    for workspace_id, archive_path in zip(
        selections.values(), archive_paths, strict=True
    ):
        target_path = (
            output_copy
            / "internal"
            / "workspaces"
            / workspace_id
            / "legacy-classification-semantic-history.sqlite3"
        )
        with closing(
            sqlite3.connect(f"file:{target_path.as_posix()}?mode=ro", uri=True)
        ) as target:
            assert target.execute("PRAGMA foreign_key_check").fetchall() == []
            names = {
                str(row[0])
                for row in target.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%'"
                )
            }
            assert names == expected_tables | metadata_tables
            assert not any(name.startswith("curation_") for name in names)
            state = target.execute(
                "SELECT workspace_id, archive_project_uuid, backup_set_id, "
                "source_database_sha256, operation_sha256, status, table_count, "
                "row_count, primary_table_count, primary_row_count, completed_at "
                "FROM legacy_classification_semantic_history_imports "
                "WHERE singleton=1"
            ).fetchone()
            assert state is not None
            assert state[0] == workspace_id
            assert state[5:10] == (
                "complete",
                len(expected_tables),
                workspace_row_counts[workspace_id],
                9,
                9,
            )
            assert len(state[3]) == len(state[4]) == 64
            assert state[10] is not None
            row_hashes = target.execute(
                "SELECT source_table, legacy_pk_json, source_row_sha256 "
                "FROM legacy_classification_semantic_history_row_hashes "
                "ORDER BY source_table, legacy_pk_json"
            ).fetchall()
            assert len(row_hashes) == workspace_row_counts[workspace_id]
            ledger_path = conversion_stage / "migration-ledger.sqlite3"
            with closing(
                sqlite3.connect(f"file:{ledger_path.as_posix()}?mode=ro", uri=True)
            ) as ledger:
                for table, legacy_pk_json, source_row_sha256 in row_hashes:
                    assert ledger.execute(
                        "SELECT source_hash FROM row_crosswalk "
                        "WHERE workspace_id=? AND archive_uuid=? "
                        "AND source_table=? AND legacy_pk_json=?",
                        (workspace_id, state[1], table, legacy_pk_json),
                    ).fetchone() == (source_row_sha256,)
            assert target.execute(
                "SELECT id, status, input_fingerprint FROM classification_runs"
            ).fetchall() == [(1, "partial", "c" * 64)]
            assert target.execute(
                "SELECT post_id, selected_observation_id, actor_status, actor_origin, "
                "listing_status, listing_origin, work_belonging, work_origin, "
                "post_kind, post_kind_origin, acceptance, acceptance_origin "
                "FROM post_classifications"
            ).fetchall() == [
                (
                    None,
                    1,
                    "target_author",
                    "human",
                    "listed",
                    "deterministic",
                    "target",
                    "model",
                    "main",
                    "model",
                    "included",
                    "human",
                )
            ]
            assert target.execute(
                "SELECT semantic_task_id, position, relation, parse_id, "
                "post_observation_id, post_ordinal, original_number, body_sha256 "
                "FROM semantic_task_context"
            ).fetchall() == [(1, 0, "target", 2, 1, 17, 42, "2" * 64)]
            assert target.execute(
                "SELECT semantic_task_id, result_fingerprint, confidence, "
                "provider, model FROM semantic_results"
            ).fetchall() == [(1, "3" * 64, None, None, None)]
            context_pk = tuple(
                str(row[1])
                for row in sorted(
                    (
                        row
                        for row in target.execute(
                            "PRAGMA table_info(semantic_task_context)"
                        )
                        if int(row[5]) > 0
                    ),
                    key=lambda row: int(row[5]),
                )
            )
            classification_observation_pk = tuple(
                str(row[1])
                for row in sorted(
                    (
                        row
                        for row in target.execute(
                            "PRAGMA table_info(classification_post_observations)"
                        )
                        if int(row[5]) > 0
                    ),
                    key=lambda row: int(row[5]),
                )
            )
            assert context_pk == ("semantic_task_id", "position")
            assert classification_observation_pk == (
                "classification_post_id",
                "post_observation_id",
            )
            source = sqlite3.connect(
                f"file:{archive_path.as_posix()}?mode=ro", uri=True
            )
            try:
                for table in expected_tables:
                    source_ddl = source.execute(
                        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                        (table,),
                    ).fetchone()[0]
                    target_ddl = target.execute(
                        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                        (table,),
                    ).fetchone()[0]
                    assert target_ddl == source_ddl
                    source_indexes = source.execute(
                        "SELECT name, sql FROM sqlite_master "
                        "WHERE type='index' AND tbl_name=? AND sql IS NOT NULL "
                        "ORDER BY name",
                        (table,),
                    ).fetchall()
                    target_indexes = target.execute(
                        "SELECT name, sql FROM sqlite_master "
                        "WHERE type='index' AND tbl_name=? AND sql IS NOT NULL "
                        "ORDER BY name",
                        (table,),
                    ).fetchall()
                    assert target_indexes == source_indexes
            finally:
                source.close()

        with closing(sqlite3.connect(target_path)) as mutable:
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                mutable.execute("UPDATE semantic_results SET actor_label='changed'")
            mutable.rollback()
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                mutable.execute("UPDATE semantic_task_context SET relation='before'")
            mutable.rollback()

    first_copy_hashes = _tree_hashes(output_copy)
    repeated = import_legacy_classification_semantic_history_stage(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        output_stage_copy=output_copy,
        selections=selections,
    )
    assert repeated["status"] == "complete"
    assert all(item["reused"] for item in repeated["workspaces"])
    assert _tree_hashes(output_copy) == first_copy_hashes
    assert _tree_hashes(source_stage) == source_stage_before
    assert snapshot_hashes(watched) == source_before
    assert _tree_hashes(conversion_stage) == conversion_before
    assert snapshot_hashes(b1_store_paths) == b1_store_before


def test_classification_semantic_history_rejects_b2_parent_hash_mismatch(
    tmp_path: Path,
) -> None:
    source_stage, conversion_stage, output_copy, selections, watched, _ = (
        _prepare_conversion_copy(tmp_path)
    )
    workspace_id = selections[sorted(selections)[0]]
    ledger_path = conversion_stage / "migration-ledger.sqlite3"
    with closing(sqlite3.connect(ledger_path)) as ledger:
        row = ledger.execute(
            "SELECT archive_uuid, legacy_pk_json FROM row_crosswalk "
            "WHERE workspace_id=? AND source_table='match_runs' "
            "ORDER BY legacy_pk_json LIMIT 1",
            (workspace_id,),
        ).fetchone()
        assert row is not None
        ledger.execute(
            "UPDATE row_crosswalk SET source_hash=? WHERE workspace_id=? "
            "AND archive_uuid=? AND source_table='match_runs' AND legacy_pk_json=?",
            ("f" * 64, workspace_id, *row),
        )
        ledger.commit()

    conversion_before = _tree_hashes(conversion_stage)
    source_stage_before = _tree_hashes(source_stage)
    source_before = snapshot_hashes(watched)
    with pytest.raises(ConversionError) as failure:
        import_legacy_classification_semantic_history_stage(
            source_stage=source_stage,
            conversion_stage=conversion_stage,
            output_stage_copy=output_copy,
            selections=selections,
        )
    assert failure.value.code == "history_ledger_row_mismatch"
    assert _tree_hashes(conversion_stage) == conversion_before
    assert _tree_hashes(source_stage) == source_stage_before
    assert snapshot_hashes(watched) == source_before


def test_classification_semantic_history_preserves_unprojected_raw_artifact_rows(
    tmp_path: Path,
) -> None:
    source_stage, conversion_stage, output_copy, selections, watched, _ = (
        _prepare_conversion_copy(tmp_path)
    )
    workspace_id = selections[sorted(selections)[0]]
    ledger_path = conversion_stage / "migration-ledger.sqlite3"
    with closing(sqlite3.connect(ledger_path)) as ledger:
        row = ledger.execute(
            "SELECT archive_uuid, legacy_pk_json FROM row_crosswalk "
            "WHERE workspace_id=? AND source_table='raw_artifacts' "
            "ORDER BY legacy_pk_json LIMIT 1",
            (workspace_id,),
        ).fetchone()
        assert row is not None
        ledger.execute(
            "UPDATE row_crosswalk SET target_key_json=NULL, "
            "transform_status='unprojected_legacy_preserved', "
            "reason='fixture_unprojected' WHERE workspace_id=? "
            "AND archive_uuid=? AND source_table='raw_artifacts' "
            "AND legacy_pk_json=?",
            (workspace_id, *row),
        )
        ledger.commit()
    conversion_before = _tree_hashes(conversion_stage)
    source_before = _tree_hashes(source_stage)
    watched_before = snapshot_hashes(watched)

    imported = import_legacy_classification_semantic_history_stage(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        output_stage_copy=output_copy,
        selections=selections,
    )

    assert imported["status"] == "complete"
    target_path = (
        output_copy
        / "internal"
        / "workspaces"
        / workspace_id
        / "legacy-classification-semantic-history.sqlite3"
    )
    with closing(
        sqlite3.connect(f"file:{target_path.as_posix()}?mode=ro", uri=True)
    ) as target:
        assert target.execute("SELECT COUNT(*) FROM raw_artifacts").fetchone() == (1,)
    assert _tree_hashes(conversion_stage) == conversion_before
    assert _tree_hashes(source_stage) == source_before
    assert snapshot_hashes(watched) == watched_before


def test_classification_semantic_history_rejects_missing_fk_dependency(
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
        connection.execute("DROP TABLE match_runs")
        with pytest.raises(ConversionError) as failure:
            history_schema.validate_fk_dependency_closure(connection)
    assert failure.value.code == "legacy_classification_semantic_table_missing"


def test_classification_semantic_history_rolls_back_and_resumes_after_fk_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_stage, conversion_stage, output_copy, selections, watched, _ = (
        _prepare_conversion_copy(tmp_path)
    )
    source_before = snapshot_hashes(watched)
    source_stage_before = _tree_hashes(source_stage)
    conversion_before = _tree_hashes(conversion_stage)
    b1_store_paths = tuple(
        output_copy / "internal" / "workspaces" / workspace_id / "source-store.sqlite3"
        for workspace_id in selections.values()
    )
    b1_store_before = snapshot_hashes(b1_store_paths)
    original_copy = classification_workspace.copy_table_rows
    workspace_id = selections[sorted(selections)[0]]
    workspace_root = output_copy / "internal" / "workspaces" / workspace_id
    wip_path = workspace_root / "legacy-classification-semantic-history.sqlite3.wip"
    final_path = workspace_root / "legacy-classification-semantic-history.sqlite3"

    def interrupt_midway(**kwargs: Any) -> int:
        result = original_copy(**kwargs)
        if kwargs["operation"].source_table == "match_runs":
            raise RuntimeError("fixture interruption")
        return result

    monkeypatch.setattr(classification_workspace, "copy_table_rows", interrupt_midway)
    with pytest.raises(ConversionError) as interruption:
        import_legacy_classification_semantic_history_stage(
            source_stage=source_stage,
            conversion_stage=conversion_stage,
            output_stage_copy=output_copy,
            selections=selections,
        )
    assert interruption.value.code == "legacy_classification_semantic_import_failed"
    assert wip_path.is_file()
    assert not final_path.exists()
    with closing(
        sqlite3.connect(f"file:{wip_path.as_posix()}?mode=ro", uri=True)
    ) as db:
        assert db.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='posts'"
        ).fetchone() == (0,)

    def inject_missing_parent(**kwargs: Any) -> int:
        result = original_copy(**kwargs)
        if kwargs["operation"].source_table == "semantic_results":
            target = kwargs["target"]
            target.execute("PRAGMA defer_foreign_keys = ON")
            target.execute("INSERT INTO posts VALUES (999, 999, 999)")
        return result

    monkeypatch.setattr(
        classification_workspace, "copy_table_rows", inject_missing_parent
    )
    with pytest.raises(ConversionError) as failure:
        import_legacy_classification_semantic_history_stage(
            source_stage=source_stage,
            conversion_stage=conversion_stage,
            output_stage_copy=output_copy,
            selections=selections,
        )
    assert failure.value.code == "legacy_classification_semantic_fk_violation"
    assert wip_path.is_file()
    assert not final_path.exists()
    with closing(
        sqlite3.connect(f"file:{wip_path.as_posix()}?mode=ro", uri=True)
    ) as db:
        state = db.execute(
            "SELECT status, operation_sha256 "
            "FROM legacy_classification_semantic_history_imports WHERE singleton=1"
        ).fetchone()
        assert state is not None and state[0] == "in_progress"
        assert db.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='posts'"
        ).fetchone() == (0,)

    monkeypatch.setattr(classification_workspace, "copy_table_rows", original_copy)
    assert state is not None
    with closing(sqlite3.connect(wip_path)) as db:
        db.execute(
            "UPDATE legacy_classification_semantic_history_imports "
            "SET operation_sha256=? WHERE singleton=1",
            ("f" * 64,),
        )
        db.commit()
    with pytest.raises(ConversionError) as conflict:
        import_legacy_classification_semantic_history_stage(
            source_stage=source_stage,
            conversion_stage=conversion_stage,
            output_stage_copy=output_copy,
            selections=selections,
        )
    assert conflict.value.code == "legacy_classification_semantic_identity_conflict"
    with closing(sqlite3.connect(wip_path)) as db:
        db.execute(
            "UPDATE legacy_classification_semantic_history_imports "
            "SET operation_sha256=? WHERE singleton=1",
            (str(state[1]),),
        )
        db.commit()

    resumed = import_legacy_classification_semantic_history_stage(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        output_stage_copy=output_copy,
        selections=selections,
    )
    assert resumed["status"] == "complete"
    assert all(not item["reused"] for item in resumed["workspaces"])
    assert not wip_path.exists()
    assert final_path.is_file()
    stable_copy = _tree_hashes(output_copy)
    repeated = import_legacy_classification_semantic_history_stage(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        output_stage_copy=output_copy,
        selections=selections,
    )
    assert repeated["status"] == "complete"
    assert all(item["reused"] for item in repeated["workspaces"])
    assert _tree_hashes(output_copy) == stable_copy
    assert _tree_hashes(source_stage) == source_stage_before
    assert snapshot_hashes(watched) == source_before
    assert _tree_hashes(conversion_stage) == conversion_before
    assert snapshot_hashes(b1_store_paths) == b1_store_before
