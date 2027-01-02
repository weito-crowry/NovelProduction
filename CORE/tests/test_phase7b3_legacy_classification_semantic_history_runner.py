from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from novel_core.phase6_conversion import (
    legacy_classification_semantic_history_cli as cli,
)
from novel_core.phase6_conversion import (
    legacy_classification_semantic_history_runner,
)
from novel_core.phase6_conversion.legacy_parse_history_models import (
    LegacyParseHistoryProgress,
)
from novel_core.phase6_conversion.models import ConversionError

runner = legacy_classification_semantic_history_runner

_TABLES_PER_WORKSPACE = 22
_PRIMARY_TABLES_PER_WORKSPACE = 9
_ROWS_PER_WORKSPACE = 110
_PRIMARY_ROWS_PER_WORKSPACE = 90


def _stages(
    root: Path, *, workspace_count: int = 1
) -> tuple[Path, Path, Path, dict[str, str]]:
    source = root / "source"
    conversion = root / "conversion"
    output = root / "b1-copy"
    source.mkdir()
    conversion.mkdir()
    output.mkdir()
    backup_set_id = str(uuid4())
    manifest = {
        "manifest_version": 1,
        "status": "complete",
        "valid": True,
        "backup_set_id": backup_set_id,
    }
    manifest_path = source / "backup-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    selections = {
        f"asset-{index}": str(uuid4()) for index in range(1, workspace_count + 1)
    }
    request = {
        "backup_set_id": backup_set_id,
        "source_manifest_sha256": hashlib.sha256(
            manifest_path.read_bytes()
        ).hexdigest(),
        "archive_selections": [
            {"asset_id": asset_id, "workspace_id": workspace_id}
            for asset_id, workspace_id in selections.items()
        ],
    }
    (conversion / "request.json").write_text(json.dumps(request), encoding="utf-8")
    for workspace_id in selections.values():
        workspace_root = output / "internal" / "workspaces" / workspace_id
        workspace_root.mkdir(parents=True)
        store_path = workspace_root / "legacy-classification-semantic-history.sqlite3"
        with closing(sqlite3.connect(store_path)) as connection:
            with connection:
                connection.execute("PRAGMA user_version = 1")
                connection.execute(
                    """CREATE TABLE legacy_classification_semantic_history_imports (
                           singleton INTEGER PRIMARY KEY,
                           schema_version INTEGER NOT NULL,
                           workspace_id TEXT NOT NULL,
                           archive_project_uuid TEXT NOT NULL,
                           backup_set_id TEXT NOT NULL,
                           source_database_sha256 TEXT NOT NULL,
                           operation_sha256 TEXT NOT NULL,
                           status TEXT NOT NULL,
                           table_count INTEGER NOT NULL,
                           row_count INTEGER NOT NULL,
                           primary_table_count INTEGER NOT NULL,
                           primary_row_count INTEGER NOT NULL,
                           created_at TEXT NOT NULL,
                           completed_at TEXT
                       )"""
                )
                connection.execute(
                    "INSERT INTO legacy_classification_semantic_history_imports "
                    "VALUES (1, 1, ?, ?, ?, ?, ?, 'complete', ?, ?, ?, ?, "
                    "'created', 'done')",
                    (
                        workspace_id,
                        str(uuid4()),
                        backup_set_id,
                        "a" * 64,
                        "b" * 64,
                        _TABLES_PER_WORKSPACE,
                        _ROWS_PER_WORKSPACE,
                        _PRIMARY_TABLES_PER_WORKSPACE,
                        _PRIMARY_ROWS_PER_WORKSPACE,
                    ),
                )
    (output / "legacy-classification-semantic-history-import.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "status": "complete",
                "backup_set_id": backup_set_id,
                "operation_sha256": "c" * 64,
                "archive_count": workspace_count,
                "table_count": workspace_count * _TABLES_PER_WORKSPACE,
                "row_count": workspace_count * _ROWS_PER_WORKSPACE,
                "primary_table_count": workspace_count * _PRIMARY_TABLES_PER_WORKSPACE,
                "primary_row_count": workspace_count * _PRIMARY_ROWS_PER_WORKSPACE,
                "dependency_table_count": workspace_count
                * (_TABLES_PER_WORKSPACE - _PRIMARY_TABLES_PER_WORKSPACE),
                "dependency_row_count": workspace_count
                * (_ROWS_PER_WORKSPACE - _PRIMARY_ROWS_PER_WORKSPACE),
            }
        ),
        encoding="utf-8",
    )
    return source, conversion, output, selections


def _progress_callback(selections: dict[str, str]) -> Callable[..., None]:
    def run(callback: Callable[[LegacyParseHistoryProgress], None]) -> None:
        for completed, (_asset, workspace) in enumerate(sorted(selections.items())):
            callback(
                LegacyParseHistoryProgress(
                    "workspace_started",
                    workspace,
                    None,
                    0,
                    _ROWS_PER_WORKSPACE,
                    completed,
                    len(selections),
                )
            )
            callback(
                LegacyParseHistoryProgress(
                    "table_started",
                    workspace,
                    "classification_runs",
                    0,
                    3,
                    completed,
                    len(selections),
                )
            )
            callback(
                LegacyParseHistoryProgress(
                    "table_rows",
                    workspace,
                    "classification_runs",
                    3,
                    3,
                    completed,
                    len(selections),
                )
            )
            callback(
                LegacyParseHistoryProgress(
                    "workspace_complete",
                    workspace,
                    None,
                    _ROWS_PER_WORKSPACE,
                    _ROWS_PER_WORKSPACE,
                    completed + 1,
                    len(selections),
                )
            )

    return run


def _import_summary(**kwargs: Any) -> dict[str, int | str]:
    _progress_callback(kwargs["selections"])(kwargs["progress_callback"])
    workspace_count = len(kwargs["selections"])
    return {
        "status": "complete",
        "workspace_count": workspace_count,
        "table_count": workspace_count * _TABLES_PER_WORKSPACE,
        "row_count": workspace_count * _ROWS_PER_WORKSPACE,
        "primary_table_count": workspace_count * _PRIMARY_TABLES_PER_WORKSPACE,
        "primary_row_count": workspace_count * _PRIMARY_ROWS_PER_WORKSPACE,
        "dependency_table_count": workspace_count
        * (_TABLES_PER_WORKSPACE - _PRIMARY_TABLES_PER_WORKSPACE),
        "dependency_row_count": workspace_count
        * (_ROWS_PER_WORKSPACE - _PRIMARY_ROWS_PER_WORKSPACE),
    }


def test_runner_appends_progress_and_counts_for_repeated_imports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source, conversion, output, selections = _stages(tmp_path, workspace_count=2)
    calls: list[dict[str, str]] = []

    def import_fixture(**kwargs: Any) -> dict[str, int | str]:
        calls.append(kwargs["selections"])
        return _import_summary(**kwargs)

    monkeypatch.setattr(
        runner, "import_legacy_classification_semantic_history_stage", import_fixture
    )
    log_path = tmp_path / "operator.jsonl"
    first = runner.run_legacy_classification_semantic_history_import(
        source_stage=source,
        conversion_stage=conversion,
        copy_path=output,
        log_path=log_path,
    )
    second = runner.run_legacy_classification_semantic_history_import(
        source_stage=source,
        conversion_stage=conversion,
        copy_path=output,
        log_path=log_path,
    )

    records = [
        json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()
    ]
    starts = [item for item in records if item["event"] == "run_started"]
    progress = [item for item in records if item["event"] == "progress"]
    captured = capsys.readouterr()
    assert len(starts) == 2
    assert starts[0]["run_id"] != starts[1]["run_id"]
    assert calls == [selections, selections]
    assert first["archive_count"] == first["workspace_count"] == 2
    assert first["table_count"] == second["table_count"] == 44
    assert first["primary_table_count"] == 18
    assert first["dependency_table_count"] == 26
    assert first["row_count"] == second["row_count"] == 220
    assert {item["workspace_ordinal"] for item in progress} == {1, 2}
    assert any(item["table"] == "classification_runs" for item in progress)
    assert any(
        item["rows_completed"] == 3 and item["rows_total"] == 3 for item in progress
    )
    assert "workspace=1/2" in captured.err
    assert "table=classification_runs" in captured.err
    assert "rows=3/3" in captured.err
    assert all(
        workspace_id not in log_path.read_text(encoding="utf-8")
        for workspace_id in selections.values()
    )
    assert str(source) not in log_path.read_text(encoding="utf-8")
    assert first["full_parity"] is False


def test_runner_heartbeat_reports_phase_and_activity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, conversion, output, _selections = _stages(tmp_path)
    log_path = tmp_path / "heartbeat.jsonl"

    def delayed_import(**kwargs: Any) -> dict[str, int | str]:
        time.sleep(1.1)
        return _import_summary(**kwargs)

    monkeypatch.setattr(
        runner, "import_legacy_classification_semantic_history_stage", delayed_import
    )
    result = runner.run_legacy_classification_semantic_history_import(
        source_stage=source,
        conversion_stage=conversion,
        copy_path=output,
        log_path=log_path,
        heartbeat_seconds=1,
    )

    records = [
        json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()
    ]
    heartbeat = next(item for item in records if item["event"] == "heartbeat")
    assert result["status"] == "complete"
    assert heartbeat["phase"] == "classification_semantic_history_import"
    assert heartbeat["activity"] == "b2_ledger_plan_and_workspace_validation"
    assert "percent" not in heartbeat


def test_verify_only_reads_completion_markers_and_workspace_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, conversion, output, _selections = _stages(tmp_path, workspace_count=2)
    original_open = runner.open_readonly
    statements: list[str] = []

    def tracked_open(path: Path) -> sqlite3.Connection:
        connection = original_open(path)
        connection.set_trace_callback(statements.append)
        return connection

    def should_not_import(**_kwargs: Any) -> None:
        raise AssertionError("VerifyOnly must not run the importer")

    monkeypatch.setattr(runner, "open_readonly", tracked_open)
    monkeypatch.setattr(
        runner, "import_legacy_classification_semantic_history_stage", should_not_import
    )
    result = runner.verify_legacy_classification_semantic_history_completion(
        source_stage=source,
        conversion_stage=conversion,
        copy_path=output,
    )

    metadata_queries = [
        item
        for item in statements
        if "legacy_classification_semantic_history_imports" in item
    ]
    assert result["status"] == "complete"
    assert result["archive_count"] == result["workspace_count"] == 2
    assert result["table_count"] == 44
    assert result["row_count"] == 220
    assert result["primary_table_count"] == 18
    assert result["dependency_row_count"] == 40
    assert result["validation_scope"] == "completion_markers_only"
    assert result["full_parity"] is False
    assert len(metadata_queries) == 2
    assert all("WHERE singleton=1" in query for query in metadata_queries)
    assert all("SELECT COUNT" not in query.upper() for query in statements)
    assert all(
        "legacy_classification_semantic_history_tables" not in query
        for query in statements
    )


def test_verify_only_rejects_workspace_backup_identity_mismatch(
    tmp_path: Path,
) -> None:
    source, conversion, output, selections = _stages(tmp_path)
    workspace_id = next(iter(selections.values()))
    store_path = (
        output
        / "internal"
        / "workspaces"
        / workspace_id
        / "legacy-classification-semantic-history.sqlite3"
    )
    with closing(sqlite3.connect(store_path)) as connection, connection:
        connection.execute(
            "UPDATE legacy_classification_semantic_history_imports "
            "SET backup_set_id='wrong' WHERE singleton=1"
        )

    with pytest.raises(runner.LegacyClassificationSemanticHistoryRunError) as failure:
        runner.verify_legacy_classification_semantic_history_completion(
            source_stage=source,
            conversion_stage=conversion,
            copy_path=output,
        )
    assert failure.value.exit_code == 4
    assert failure.value.phase == "verify"


def test_runner_rejects_invalid_paths_before_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, conversion, output, _selections = _stages(tmp_path)

    def should_not_import(**_kwargs: Any) -> None:
        raise AssertionError("invalid paths must fail before import")

    monkeypatch.setattr(
        runner, "import_legacy_classification_semantic_history_stage", should_not_import
    )
    with pytest.raises(runner.LegacyClassificationSemanticHistoryRunError) as missing:
        runner.run_legacy_classification_semantic_history_import(
            source_stage=source / "missing",
            conversion_stage=conversion,
            copy_path=output,
        )
    assert missing.value.code == "stage_unavailable"
    assert missing.value.exit_code == 2

    with pytest.raises(runner.LegacyClassificationSemanticHistoryRunError) as overlap:
        runner.run_legacy_classification_semantic_history_import(
            source_stage=source,
            conversion_stage=conversion,
            copy_path=source,
        )
    assert overlap.value.code == "stage_paths_overlap"

    log_directory = tmp_path / "log-directory"
    log_directory.mkdir()
    with pytest.raises(
        runner.LegacyClassificationSemanticHistoryRunError
    ) as invalid_log:
        runner.run_legacy_classification_semantic_history_import(
            source_stage=source,
            conversion_stage=conversion,
            copy_path=output,
            log_path=log_directory,
        )
    assert invalid_log.value.code == "log_unavailable"


def test_cli_appends_after_interruption_and_returns_compact_success_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source, conversion, output, _selections = _stages(tmp_path)
    calls = 0

    def resumable_import(**kwargs: Any) -> dict[str, int | str]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ConversionError("legacy_classification_semantic_store_interrupted")
        return _import_summary(**kwargs)

    monkeypatch.setattr(
        runner,
        "import_legacy_classification_semantic_history_stage",
        resumable_import,
    )
    log_path = tmp_path / "resume.jsonl"
    arguments = [
        "--source-stage",
        str(source),
        "--conversion-stage",
        str(conversion),
        "--copy-path",
        str(output),
        "--log-path",
        str(log_path),
    ]
    failure_code = cli.main(arguments)
    failure_summary = json.loads(capsys.readouterr().out)
    success_code = cli.main(arguments)
    success_output = capsys.readouterr().out
    success_summary = json.loads(success_output)

    assert failure_code == 4
    assert (
        failure_summary["reason"] == "legacy_classification_semantic_store_interrupted"
    )
    assert success_code == 0
    assert success_summary["status"] == "complete"
    assert success_summary["exit_code"] == 0
    assert success_summary["archive_count"] == 1
    assert success_summary["table_count"] == _TABLES_PER_WORKSPACE
    assert success_summary["primary_table_count"] == _PRIMARY_TABLES_PER_WORKSPACE
    assert success_summary["dependency_table_count"] == (
        _TABLES_PER_WORKSPACE - _PRIMARY_TABLES_PER_WORKSPACE
    )
    assert success_summary["full_parity"] is False
    assert " " not in success_output.strip()
    events = [json.loads(line)["event"] for line in log_path.read_text().splitlines()]
    assert events.count("run_started") == 2
    assert "run_failed" in events
    assert "run_complete" in events


def test_cli_verify_only_emits_validation_scope_and_exit_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source, conversion, output, _selections = _stages(tmp_path)
    monkeypatch.setattr(
        runner,
        "import_legacy_classification_semantic_history_stage",
        lambda **_kwargs: pytest.fail("VerifyOnly invoked the importer"),
    )
    result = cli.main(
        [
            "--source-stage",
            str(source),
            "--conversion-stage",
            str(conversion),
            "--copy-path",
            str(output),
            "--verify-only",
        ]
    )
    summary = json.loads(capsys.readouterr().out)
    assert result == summary["exit_code"] == 0
    assert summary["validation_scope"] == "completion_markers_only"
    assert summary["status"] == "complete"


def test_cli_emits_failure_reason_for_invalid_stage_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source, conversion, output, _selections = _stages(tmp_path)
    result = cli.main(
        [
            "--source-stage",
            str(source / "missing"),
            "--conversion-stage",
            str(conversion),
            "--copy-path",
            str(output),
        ]
    )
    summary = json.loads(capsys.readouterr().out)
    assert result == summary["exit_code"] == 2
    assert summary["reason"] == "stage_unavailable"
    assert summary["phase"] == "preflight"
