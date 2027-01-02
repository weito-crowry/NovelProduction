from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import test_phase6_conversion_legacy_parse_history as parse_history_tests
from _phase6_backup_support import snapshot_hashes
from _phase7b4_curation_support import add_full_curation_schema, insert_curation_rows
from test_phase6_conversion_legacy_parse_history import (
    _create_parse_archive,
    _prepare_conversion_copy,
    _tree_hashes,
)

from novel_core.phase6_conversion import (
    ConversionError,
    import_legacy_classification_semantic_history_stage,
    import_legacy_curation_history_stage,
)
from novel_core.phase6_conversion import (
    legacy_curation_history_schema as history_schema,
)
from novel_core.phase6_conversion import (
    legacy_curation_history_workspace as curation_workspace,
)


def _prepare_b4_fixture(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    missing_fk: bool = False,
    unproject_raw_for_first_workspace: bool = True,
) -> tuple[Path, Path, Path, dict[str, str], tuple[Path, ...]]:
    root.mkdir(parents=True, exist_ok=True)
    original_create = _create_parse_archive

    def create_archive_with_curation(*args: Any, **kwargs: Any) -> None:
        original_create(*args, **kwargs)
        archive_path = Path(args[0])
        with closing(sqlite3.connect(archive_path)) as connection:
            add_full_curation_schema(connection)
            insert_curation_rows(
                connection,
                created_at="2026-12-30T00:00:00Z",
            )
            if missing_fk:
                connection.execute(
                    """INSERT INTO curation_episodes (
                           id, curation_run_id, episode_key, title, episode_order,
                           order_state, order_evidence_json, source_article_parse_id,
                           merged_into_episode_id, created_revision, updated_revision
                       ) VALUES (3, 1, 'orphan', NULL, NULL, 'unknown', '{}', NULL,
                                 999, 1, 1)"""
                )
            connection.commit()

    monkeypatch.setattr(
        parse_history_tests, "_create_parse_archive", create_archive_with_curation
    )
    source_stage, conversion_stage, output_copy, selections, watched, _archive_paths = (
        _prepare_conversion_copy(root)
    )
    if unproject_raw_for_first_workspace:
        first_workspace = next(iter(selections.values()))
        ledger_path = conversion_stage / "migration-ledger.sqlite3"
        with closing(sqlite3.connect(ledger_path)) as ledger:
            ledger.execute(
                """UPDATE row_crosswalk SET target_key_json=NULL,
                          transform_status='unprojected_legacy_preserved'
                   WHERE workspace_id=? AND source_table='raw_artifacts'""",
                (first_workspace,),
            )
            raw_statuses = ledger.execute(
                "SELECT workspace_id, transform_status FROM row_crosswalk "
                "WHERE source_table='raw_artifacts' ORDER BY workspace_id"
            ).fetchall()
            assert sorted(str(row[1]) for row in raw_statuses) == [
                "projected",
                "unprojected_legacy_preserved",
            ]
            ledger.commit()
    import_legacy_classification_semantic_history_stage(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        output_stage_copy=output_copy,
        selections=selections,
    )
    return source_stage, conversion_stage, output_copy, selections, watched


def _run_b4(
    source_stage: Path,
    conversion_stage: Path,
    output_copy: Path,
    selections: dict[str, str],
    *,
    progress: list[object] | None = None,
) -> dict[str, Any]:
    return import_legacy_curation_history_stage(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        output_stage_copy=output_copy,
        selections=selections,
        progress_callback=None if progress is None else progress.append,
    )


def _b4_path(output_copy: Path, workspace_id: str) -> Path:
    return (
        output_copy
        / "internal"
        / "workspaces"
        / workspace_id
        / history_schema.LEGACY_CURATION_HISTORY_DATABASE
    )


def test_curation_history_copies_exact_closure_and_reuses_immutably(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_stage, conversion_stage, output_copy, selections, watched = (
        _prepare_b4_fixture(tmp_path, monkeypatch)
    )
    source_before = snapshot_hashes(watched)
    source_stage_before = _tree_hashes(source_stage)
    conversion_before = _tree_hashes(conversion_stage)
    b1_paths = tuple(
        output_copy / "internal" / "workspaces" / workspace_id / "source-store.sqlite3"
        for workspace_id in selections.values()
    )
    b3_paths = tuple(
        output_copy
        / "internal"
        / "workspaces"
        / workspace_id
        / "legacy-classification-semantic-history.sqlite3"
        for workspace_id in selections.values()
    )
    b1_before = snapshot_hashes(b1_paths)
    b3_before = snapshot_hashes(b3_paths)

    progress: list[object] = []
    imported = _run_b4(
        source_stage,
        conversion_stage,
        output_copy,
        selections,
        progress=progress,
    )

    assert imported["status"] == "complete"
    assert imported["workspace_count"] == 2
    assert imported["primary_table_count"] == 12 * 2
    assert imported["dependency_table_count"] == 17 * 2
    assert imported["table_count"] == 29 * 2
    assert imported["row_count"] == (
        imported["primary_row_count"] + imported["dependency_row_count"]
    )
    assert imported["full_parity"] is False
    assert any(getattr(item, "phase", None) == "table_complete" for item in progress)
    assert all(not workspace["reused"] for workspace in imported["workspaces"])

    marker = json.loads(
        (output_copy / history_schema.LEGACY_CURATION_HISTORY_STATE_FILE).read_text(
            encoding="utf-8"
        )
    )
    assert marker["status"] == "complete"
    assert marker["archive_count"] == 2
    assert marker["table_count"] == imported["table_count"]
    assert marker["primary_table_count"] == 24
    assert marker["dependency_table_count"] == 34

    for workspace_id in selections.values():
        target_path = _b4_path(output_copy, workspace_id)
        with closing(
            sqlite3.connect(f"file:{target_path.as_posix()}?mode=ro", uri=True)
        ) as target:
            names = {
                str(row[0])
                for row in target.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%'"
                )
            }
            assert names == set(history_schema.TABLE_ORDER) | set(
                history_schema.METADATA_TABLES
            )
            assert (
                not {
                    "classification_run_articles",
                    "classification_post_observations",
                    "classification_listed_items",
                    "classification_listed_candidates",
                    "semantic_task_context",
                    "curation_snapshots",
                }
                & names
            )
            assert target.execute("PRAGMA foreign_key_check").fetchall() == []
            state = target.execute(
                """SELECT status, table_count, row_count, primary_table_count,
                          primary_row_count, dependency_table_count,
                          dependency_row_count, completed_at
                   FROM legacy_curation_history_imports WHERE singleton=1"""
            ).fetchone()
            assert state is not None
            assert state[0] == "complete"
            assert state[1] == 29
            assert state[3] == 12
            assert state[5] == 17
            assert state[2] == state[4] + state[6]
            assert state[7] is not None
            assert target.execute(
                "SELECT table_role, COUNT(*) FROM legacy_curation_history_tables "
                "GROUP BY table_role ORDER BY table_role"
            ).fetchall() == [("dependency", 17), ("primary", 12)]
            assert target.execute(
                "SELECT id, title, episode_order, source_article_parse_id, "
                "merged_into_episode_id FROM curation_episodes ORDER BY id"
            ).fetchall() == [
                (1, "first", 1, 4, 2),
                (2, None, None, None, None),
            ]
            assert target.execute(
                "SELECT curation_run_id, semantic_result_id "
                "FROM curation_run_semantic_results"
            ).fetchall() == [(1, 1)]
            assert target.execute(
                "SELECT seed_item_id, semantic_result_id "
                "FROM curation_seed_semantic_results"
            ).fetchall() == [(1, 1)]
            assert target.execute(
                "SELECT episode_id, article_parse_id FROM curation_episode_articles"
            ).fetchall() == [(1, 4)]
            assert target.execute(
                "SELECT start_cp, end_cp FROM curation_item_spans"
            ).fetchall() == [(0, 5)]
            assert target.execute(
                "SELECT target_episode_id, replacement_kind, replacement_text, "
                "evidence_json FROM curation_relations"
            ).fetchall() == [(2, "literal", "replacement", '{"relation":1}')]
            assert target.execute(
                "SELECT actor_status, evidence_observation_ids_json "
                "FROM curation_author_overrides"
            ).fetchall() == [("target_author", "[1]")]
            assert target.execute(
                "SELECT operations_json, summary_json FROM curation_revisions"
            ).fetchall() == [
                ('{"operations":[{"op":"include"}]}', '{"summary":"fixture"}')
            ]
            info = target.execute(
                "PRAGMA table_info('curation_seed_candidates')"
            ).fetchall()
            primary_columns = sorted(
                (row for row in info if int(row[5]) > 0), key=lambda row: int(row[5])
            )
            assert [str(row[1]) for row in primary_columns] == [
                "seed_item_id",
                "match_candidate_id",
            ]
            old_revision_triggers = target.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='trigger' "
                "AND name IN ('curation_revisions_immutable_update', "
                "'curation_revisions_immutable_delete') ORDER BY name"
            ).fetchall()
            assert len(old_revision_triggers) == 2
            assert target.execute(
                "SELECT COUNT(*) FROM legacy_curation_history_row_hashes"
            ).fetchone() == (state[2],)

    assert snapshot_hashes(watched) == source_before
    assert _tree_hashes(source_stage) == source_stage_before
    assert _tree_hashes(conversion_stage) == conversion_before
    assert snapshot_hashes(b1_paths) == b1_before
    assert snapshot_hashes(b3_paths) == b3_before

    reused = _run_b4(source_stage, conversion_stage, output_copy, selections)
    assert all(workspace["reused"] for workspace in reused["workspaces"])
    assert reused["row_count"] == imported["row_count"]
    for workspace_id in selections.values():
        target_path = _b4_path(output_copy, workspace_id)
        with closing(sqlite3.connect(target_path)) as target:
            with pytest.raises(sqlite3.IntegrityError):
                target.execute("UPDATE curation_revisions SET actor_label='changed'")
            with pytest.raises(sqlite3.IntegrityError):
                target.execute("DELETE FROM curation_revisions")
            with pytest.raises(sqlite3.IntegrityError):
                target.execute("UPDATE curation_runs SET current_revision=9")


def test_curation_history_rejects_b2_hash_and_b3_marker_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_stage, conversion_stage, output_copy, selections, _watched = (
        _prepare_b4_fixture(tmp_path, monkeypatch)
    )
    first_workspace = next(iter(selections.values()))
    ledger_path = conversion_stage / "migration-ledger.sqlite3"
    with closing(sqlite3.connect(ledger_path)) as ledger:
        ledger.execute(
            """UPDATE row_crosswalk SET source_hash=?
               WHERE workspace_id=? AND source_table='curation_items'""",
            ("0" * 64, first_workspace),
        )
        ledger.commit()
    with pytest.raises(ConversionError) as mismatch:
        _run_b4(source_stage, conversion_stage, output_copy, selections)
    assert mismatch.value.code == "legacy_curation_ledger_row_mismatch"

    ledger_before = _tree_hashes(conversion_stage)
    marker_path = output_copy / "legacy-classification-semantic-history-import.json"
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    marker["row_count"] += 1
    marker_path.write_text(json.dumps(marker), encoding="utf-8")
    with pytest.raises(ConversionError) as b3_mismatch:
        _run_b4(source_stage, conversion_stage, output_copy, selections)
    assert b3_mismatch.value.code == "legacy_curation_b3_marker_mismatch"
    assert _tree_hashes(conversion_stage) == ledger_before


def test_curation_history_rejects_missing_fk_and_resumes_after_interruption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_stage, conversion_stage, output_copy, selections, _watched = (
        _prepare_b4_fixture(
            tmp_path, monkeypatch, unproject_raw_for_first_workspace=False
        )
    )
    original_copy = curation_workspace.copy_table_rows
    first_workspace = next(iter(selections.values()))
    called = False

    def inject_missing_fk(**kwargs: Any) -> int:
        count = original_copy(**kwargs)
        if (
            kwargs["selection"].workspace_id == first_workspace
            and kwargs["operation"].source_table == "curation_episodes"
        ):
            kwargs["target"].execute(
                """INSERT INTO curation_episodes (
                       id, curation_run_id, episode_key, title, episode_order,
                       order_state, order_evidence_json, source_article_parse_id,
                       merged_into_episode_id, created_revision, updated_revision
                   ) VALUES (
                       999, 1, 'fixture orphan', NULL, NULL, 'unknown', '{}', NULL,
                       998, 1, 1
                   )"""
            )
        return count

    monkeypatch.setattr(curation_workspace, "copy_table_rows", inject_missing_fk)
    with pytest.raises(ConversionError) as missing_fk:
        _run_b4(source_stage, conversion_stage, output_copy, selections)
    assert missing_fk.value.code == "legacy_curation_fk_violation"
    wip_path = (
        output_copy
        / "internal"
        / "workspaces"
        / first_workspace
        / history_schema.LEGACY_CURATION_HISTORY_WIP_DATABASE
    )
    assert wip_path.is_file()
    with closing(
        sqlite3.connect(f"file:{wip_path.as_posix()}?mode=ro", uri=True)
    ) as wip:
        assert (
            wip.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name='curation_runs'"
            ).fetchone()
            is None
        )

    def fail_after_episode_copy(**kwargs: Any) -> int:
        nonlocal called
        count = original_copy(**kwargs)
        if (
            not called
            and kwargs["selection"].workspace_id == first_workspace
            and kwargs["operation"].source_table == "curation_episodes"
        ):
            called = True
            raise RuntimeError("fixture interruption")
        return count

    monkeypatch.setattr(curation_workspace, "copy_table_rows", fail_after_episode_copy)
    progress: list[object] = []
    with pytest.raises(ConversionError) as interrupted:
        _run_b4(
            source_stage, conversion_stage, output_copy, selections, progress=progress
        )
    assert interrupted.value.code == "legacy_curation_import_failed"
    assert called
    with closing(
        sqlite3.connect(f"file:{wip_path.as_posix()}?mode=ro", uri=True)
    ) as wip:
        assert wip.execute(
            "SELECT status FROM legacy_curation_history_imports WHERE singleton=1"
        ).fetchone() == ("in_progress",)
        assert (
            wip.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name='curation_runs'"
            ).fetchone()
            is None
        )

    monkeypatch.setattr(curation_workspace, "copy_table_rows", original_copy)
    imported = _run_b4(
        source_stage, conversion_stage, output_copy, selections, progress=progress
    )
    assert imported["status"] == "complete"
    assert any(getattr(item, "phase", None) == "table_complete" for item in progress)
    assert all(not workspace["reused"] for workspace in imported["workspaces"])


def test_curation_history_keeps_same_legacy_keys_workspace_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_stage, conversion_stage, output_copy, selections, _watched = (
        _prepare_b4_fixture(tmp_path, monkeypatch)
    )
    imported = _run_b4(source_stage, conversion_stage, output_copy, selections)
    assert imported["workspace_count"] == 2
    snapshots: list[tuple[int, int, str]] = []
    for workspace_id in selections.values():
        target_path = _b4_path(output_copy, workspace_id)
        with closing(
            sqlite3.connect(f"file:{target_path.as_posix()}?mode=ro", uri=True)
        ) as target:
            snapshots.append(
                target.execute(
                    "SELECT id, curation_run_id, role FROM curation_items"
                ).fetchone()
            )
    assert snapshots == [(1, 1, "main"), (1, 1, "main")]
