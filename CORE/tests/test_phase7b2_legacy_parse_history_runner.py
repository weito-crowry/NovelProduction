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

import novel_core.phase6_conversion.legacy_parse_history_runner as runner
from novel_core.phase6_conversion import legacy_parse_history_cli as cli
from novel_core.phase6_conversion.legacy_parse_history_models import (
    LegacyParseHistoryProgress,
)
from novel_core.phase6_conversion.models import ConversionError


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
    (output / "request.json").write_text(json.dumps(request), encoding="utf-8")
    (output / "legacy-source-history-import.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "status": "complete",
                "backup_set_id": backup_set_id,
                "archive_count": workspace_count,
                "operation_sha256": "a" * 64,
            }
        ),
        encoding="utf-8",
    )
    for workspace_id in selections.values():
        workspace_root = output / "internal" / "workspaces" / workspace_id
        workspace_root.mkdir(parents=True)
        store_path = workspace_root / "legacy-parse-history.sqlite3"
        with closing(sqlite3.connect(store_path)) as connection:
            with connection:
                connection.execute("PRAGMA user_version = 1")
                connection.execute(
                    """CREATE TABLE legacy_parse_history_imports (
                           singleton INTEGER PRIMARY KEY,
                           schema_version INTEGER NOT NULL,
                           workspace_id TEXT NOT NULL,
                           backup_set_id TEXT NOT NULL,
                           status TEXT NOT NULL
                       )"""
                )
                connection.execute(
                    "INSERT INTO legacy_parse_history_imports "
                    "VALUES (1, 1, ?, ?, 'complete')",
                    (workspace_id, backup_set_id),
                )
    (output / "legacy-parse-history-import.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "status": "complete",
                "backup_set_id": backup_set_id,
                "operation_sha256": "b" * 64,
                "archive_count": workspace_count,
                "table_count": workspace_count * 15,
                "row_count": workspace_count * 11,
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
                    11,
                    completed,
                    len(selections),
                )
            )
            callback(
                LegacyParseHistoryProgress(
                    "table_started",
                    workspace,
                    "raw_artifacts",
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
                    "raw_artifacts",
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
                    11,
                    11,
                    completed + 1,
                    len(selections),
                )
            )

    return run


def test_runner_appends_runs_and_logs_actual_workspace_table_and_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, conversion, output, selections = _stages(tmp_path, workspace_count=2)
    calls: list[dict[str, str]] = []

    def import_fixture(**kwargs: Any) -> dict[str, int | str]:
        calls.append(kwargs["selections"])
        _progress_callback(kwargs["selections"])(kwargs["progress_callback"])
        return {
            "status": "complete",
            "archive_count": 2,
            "table_count": 30,
            "row_count": 22,
        }

    monkeypatch.setattr(runner, "import_legacy_parse_history_stage", import_fixture)
    log_path = tmp_path / "operator.jsonl"
    first = runner.run_legacy_parse_history_import(
        source_stage=source,
        conversion_stage=conversion,
        copy_path=output,
        log_path=log_path,
    )
    second = runner.run_legacy_parse_history_import(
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
    assert len(starts) == 2
    assert starts[0]["run_id"] != starts[1]["run_id"]
    assert calls == [selections, selections]
    assert first["row_count"] == second["row_count"] == 22
    assert {item["workspace_ordinal"] for item in progress} == {1, 2}
    assert any(item["table"] == "raw_artifacts" for item in progress)
    assert any(
        item["rows_completed"] == 3 and item["rows_total"] == 3 for item in progress
    )
    assert any(
        item["activity"] == "raw_sha256_and_b2_crosswalk_row_lookup"
        for item in progress
    )
    encoded = log_path.read_text(encoding="utf-8")
    assert all(workspace_id not in encoded for workspace_id in selections.values())
    assert str(source) not in encoded
    assert first["full_parity"] is False


def test_runner_heartbeat_reports_alive_without_percent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, conversion, output, selections = _stages(tmp_path)
    log_path = tmp_path / "heartbeat.jsonl"

    def delayed_import(**kwargs: Any) -> dict[str, int | str]:
        time.sleep(1.1)
        _progress_callback(kwargs["selections"])(kwargs["progress_callback"])
        return {
            "status": "complete",
            "archive_count": 1,
            "table_count": 15,
            "row_count": 11,
        }

    monkeypatch.setattr(runner, "import_legacy_parse_history_stage", delayed_import)
    result = runner.run_legacy_parse_history_import(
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
    assert heartbeat["phase"] == "parse_history_import"
    assert "percent" not in heartbeat


def test_verify_only_checks_b1_and_parse_completion_markers_without_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, conversion, output, _selections = _stages(tmp_path, workspace_count=2)

    def should_not_import(**_kwargs: Any) -> None:
        raise AssertionError("VerifyOnly must not run the importer")

    monkeypatch.setattr(runner, "import_legacy_parse_history_stage", should_not_import)
    result = runner.verify_legacy_parse_history_completion(
        source_stage=source,
        conversion_stage=conversion,
        copy_path=output,
    )

    assert result["status"] == "complete"
    assert result["archive_count"] == 2
    assert result["validation_scope"] == "completion_markers_only"
    assert result["full_parity"] is False


def test_runner_rejects_invalid_paths_before_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, conversion, output, _selections = _stages(tmp_path)

    def should_not_import(**_kwargs: Any) -> None:
        raise AssertionError("invalid paths must fail before import")

    monkeypatch.setattr(runner, "import_legacy_parse_history_stage", should_not_import)
    with pytest.raises(runner.LegacyParseHistoryRunError) as missing:
        runner.run_legacy_parse_history_import(
            source_stage=source / "missing",
            conversion_stage=conversion,
            copy_path=output,
        )
    assert missing.value.code == "stage_unavailable"

    log_directory = tmp_path / "log-directory"
    log_directory.mkdir()
    with pytest.raises(runner.LegacyParseHistoryRunError) as invalid_log:
        runner.run_legacy_parse_history_import(
            source_stage=source,
            conversion_stage=conversion,
            copy_path=output,
            log_path=log_directory,
        )
    assert invalid_log.value.code == "log_unavailable"


def test_cli_returns_nonzero_and_redacted_json_for_import_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source, conversion, output, _selections = _stages(tmp_path)

    def fail_import(**_kwargs: Any) -> None:
        raise ConversionError("legacy_parse_table_fingerprint_mismatch")

    monkeypatch.setattr(runner, "import_legacy_parse_history_stage", fail_import)
    result = cli.main(
        [
            "--source-stage",
            str(source),
            "--conversion-stage",
            str(conversion),
            "--copy-path",
            str(output),
            "--log-path",
            str(tmp_path / "failure.jsonl"),
        ]
    )

    captured = capsys.readouterr()
    summary = json.loads(captured.out)
    assert result == 4
    assert summary["reason"] == "legacy_parse_table_fingerprint_mismatch"
    assert summary["full_parity"] is False
    assert str(source) not in captured.out


def test_cli_returns_zero_and_machine_readable_counts_on_complete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source, conversion, output, selections = _stages(tmp_path)

    def complete_import(**kwargs: Any) -> dict[str, int | str]:
        _progress_callback(kwargs["selections"])(kwargs["progress_callback"])
        return {
            "status": "complete",
            "archive_count": 1,
            "table_count": 15,
            "row_count": 11,
        }

    monkeypatch.setattr(runner, "import_legacy_parse_history_stage", complete_import)
    result = cli.main(
        [
            "--source-stage",
            str(source),
            "--conversion-stage",
            str(conversion),
            "--copy-path",
            str(output),
        ]
    )

    summary = json.loads(capsys.readouterr().out)
    assert result == 0
    assert summary["status"] == "complete"
    assert summary["archive_count"] == len(selections)
    assert summary["table_count"] == 15
    assert summary["row_count"] == 11
    assert summary["exit_code"] == 0
    assert summary["full_parity"] is False
