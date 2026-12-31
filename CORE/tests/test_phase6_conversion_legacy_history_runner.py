from __future__ import annotations

import json
import stat
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_phase6_conversion import (
    _legacy_source_history_stage,
    _tree_hashes,
)

from novel_core.internal_archive_source_store import InternalArchiveSourceStore
from novel_core.phase6_conversion import apply_conversion
from novel_core.phase6_conversion import legacy_source_history_cli as cli
from novel_core.phase6_conversion import legacy_source_history_progress as progress
from novel_core.phase6_conversion import legacy_source_history_runner as runner


def _prepared_history_stages(
    tmp_path: Path,
) -> tuple[Path, Path, dict[str, str], dict[str, dict[str, int]]]:
    source_stage, selections, _watched = _legacy_source_history_stage(tmp_path)
    conversion_stage = tmp_path / "b2"
    apply_conversion(
        source_stage=source_stage,
        output_stage=conversion_stage,
        selections=selections,
    )
    request = json.loads(
        (conversion_stage / "request.json").read_text(encoding="utf-8")
    )
    assert len(request["archive_selections"]) == len(selections)
    bindings = {asset_id: {1: 1, 2: 1} for asset_id in selections}
    return source_stage, conversion_stage, selections, bindings


def test_runner_copies_and_imports_without_changing_either_source_stage(
    tmp_path: Path,
) -> None:
    source_stage, conversion_stage, selections, _bindings = _prepared_history_stages(
        tmp_path
    )
    source_before = _tree_hashes(source_stage)
    conversion_before = _tree_hashes(conversion_stage)
    copy_path = tmp_path / "independent-copy"
    progress: list[tuple[str, int, int]] = []

    result = runner.run_legacy_source_history_stage(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        copy_path=copy_path,
        progress_callback=lambda phase, completed, total: progress.append(
            (phase, completed, total)
        ),
    )

    assert result["status"] == "complete"
    assert result["archive_count"] == len(selections)
    assert result["fetch_bindings_count"] == 0
    assert result["copy_status"] == "complete"
    assert (copy_path / "legacy-source-history-import.json").is_file()
    assert runner.verify_legacy_source_history_copy(copy_path)["status"] == "complete"
    assert source_before == _tree_hashes(source_stage)
    assert conversion_before == _tree_hashes(conversion_stage)
    assert progress[-1] == ("import", len(selections), len(selections))
    assert all(
        event[2] == len(selections) for event in progress if event[0] == "import"
    )


def test_copy_failure_is_marked_incomplete_and_same_identity_resumes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_stage, conversion_stage, _selections, _bindings = _prepared_history_stages(
        tmp_path
    )
    source_before = _tree_hashes(source_stage)
    conversion_before = _tree_hashes(conversion_stage)
    copy_path = tmp_path / "independent-copy"
    log_path = tmp_path / "operator.jsonl"
    original_log_line = '{"event":"previous_run"}\n'
    log_path.write_text(original_log_line, encoding="utf-8")
    original_copy_file = runner._copy_file
    calls = 0

    def fail_second_file(
        source: Path,
        target: Path,
        progress_callback,
    ) -> str:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("injected copy failure")
        return original_copy_file(source, target, progress_callback)

    monkeypatch.setattr(runner, "_copy_file", fail_second_file)
    with pytest.raises(runner.LegacyHistoryRunError) as failure:
        runner.run_legacy_source_history_stage(
            source_stage=source_stage,
            conversion_stage=conversion_stage,
            copy_path=copy_path,
            log_path=log_path,
        )
    assert failure.value.code == "copy_failed"
    state = json.loads(runner.copy_state_path(copy_path).read_text(encoding="utf-8"))
    assert state["status"] == "incomplete"
    assert not copy_path.exists()
    assert runner.partial_copy_path(copy_path).is_dir()
    assert source_before == _tree_hashes(source_stage)
    assert conversion_before == _tree_hashes(conversion_stage)
    assert log_path.read_text(encoding="utf-8").startswith(original_log_line)

    monkeypatch.setattr(runner, "_copy_file", original_copy_file)
    resumed = runner.run_legacy_source_history_stage(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        copy_path=copy_path,
        log_path=log_path,
    )
    assert resumed["status"] == "complete"
    assert resumed["copy_status"] == "complete"
    assert source_before == _tree_hashes(source_stage)
    assert conversion_before == _tree_hashes(conversion_stage)
    records = [
        json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()
    ]
    run_starts = [record for record in records if record["event"] == "run_started"]
    run_ids = [record["run_id"] for record in run_starts]
    assert records[0] == {"event": "previous_run"}
    assert len(run_ids) == 2
    assert len(set(run_ids)) == 2
    assert {
        record["event"] for record in records if record.get("run_id") == run_ids[0]
    } >= {"run_started", "run_failed"}
    assert {
        record["event"] for record in records if record.get("run_id") == run_ids[1]
    } >= {"run_started", "run_complete"}


def test_incomplete_copy_rejects_a_different_import_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_stage, conversion_stage, selections, bindings = _prepared_history_stages(
        tmp_path
    )
    source_before = _tree_hashes(source_stage)
    conversion_before = _tree_hashes(conversion_stage)
    copy_path = tmp_path / "independent-copy"
    original_copy_file = runner._copy_file
    calls = 0

    def fail_first_file(
        source: Path,
        target: Path,
        progress_callback,
    ) -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("injected copy failure")
        return original_copy_file(source, target, progress_callback)

    monkeypatch.setattr(runner, "_copy_file", fail_first_file)
    with pytest.raises(runner.LegacyHistoryRunError):
        runner.run_legacy_source_history_stage(
            source_stage=source_stage,
            conversion_stage=conversion_stage,
            copy_path=copy_path,
        )

    monkeypatch.setattr(runner, "_copy_file", original_copy_file)
    with pytest.raises(runner.LegacyHistoryRunError) as conflict:
        runner.run_legacy_source_history_stage(
            source_stage=source_stage,
            conversion_stage=conversion_stage,
            copy_path=copy_path,
            fetch_source_bindings=bindings,
        )
    assert conflict.value.code == "copy_identity_conflict"
    assert len(selections) > 0
    assert source_before == _tree_hashes(source_stage)
    assert conversion_before == _tree_hashes(conversion_stage)


def test_import_failure_resumes_same_identity_without_recopying(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_stage, conversion_stage, _selections, _bindings = _prepared_history_stages(
        tmp_path
    )
    source_before = _tree_hashes(source_stage)
    conversion_before = _tree_hashes(conversion_stage)
    copy_path = tmp_path / "independent-copy"
    log_path = tmp_path / "operator.jsonl"
    import_method = InternalArchiveSourceStore.import_legacy_source_history
    calls = 0

    def fail_second_workspace(store: InternalArchiveSourceStore, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("injected workspace failure")
        return import_method(store, **kwargs)

    monkeypatch.setattr(
        InternalArchiveSourceStore,
        "import_legacy_source_history",
        fail_second_workspace,
    )
    with pytest.raises(runner.LegacyHistoryRunError) as failure:
        runner.run_legacy_source_history_stage(
            source_stage=source_stage,
            conversion_stage=conversion_stage,
            copy_path=copy_path,
            log_path=log_path,
        )
    assert failure.value.phase == "import"
    import_state = copy_path / "legacy-source-history-import.json"
    assert json.loads(import_state.read_text(encoding="utf-8"))["status"] == (
        "in_progress"
    )

    monkeypatch.setattr(
        InternalArchiveSourceStore,
        "import_legacy_source_history",
        import_method,
    )
    monkeypatch.setattr(
        runner,
        "_copy_file",
        lambda *_args: (_ for _ in ()).throw(AssertionError("copy was repeated")),
    )
    resumed = runner.run_legacy_source_history_stage(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        copy_path=copy_path,
        log_path=log_path,
    )
    assert resumed["status"] == "complete"
    assert source_before == _tree_hashes(source_stage)
    assert conversion_before == _tree_hashes(conversion_stage)
    records = [
        json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()
    ]
    run_starts = [record for record in records if record["event"] == "run_started"]
    run_ids = [record["run_id"] for record in run_starts]
    assert len(run_ids) == 2
    assert len(set(run_ids)) == 2
    assert any(
        record["event"] == "run_failed"
        and record["phase"] == "import"
        and record["run_id"] == run_ids[0]
        for record in records
    )
    assert any(
        record["event"] == "run_complete" and record["run_id"] == run_ids[1]
        for record in records
    )


def test_log_path_appends_regular_files_and_rejects_invalid_types(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    regular_log = tmp_path / "regular.jsonl"
    original = '{"event":"prior"}\n'
    regular_log.write_text(original, encoding="utf-8")
    reporter = progress.LegacyHistoryReporter(
        regular_log,
        started=time.monotonic(),
        heartbeat_seconds=30,
        total_files=0,
        total_bytes=0,
        total_archives=0,
        progress_callback=None,
    )
    reporter.start()
    reporter.finish("run_complete")
    reporter.close()
    lines = regular_log.read_text(encoding="utf-8").splitlines()
    assert lines[0] == '{"event":"prior"}'
    assert json.loads(lines[1])["event"] == "run_started"
    assert json.loads(lines[2])["event"] == "run_complete"

    directory = tmp_path / "directory.jsonl"
    directory.mkdir()
    with pytest.raises(OSError):
        progress._open_jsonl_append(directory)

    symlink = tmp_path / "symlink.jsonl"
    special = tmp_path / "special.jsonl"
    original_lstat = Path.lstat
    invalid_modes = {symlink: stat.S_IFLNK, special: stat.S_IFIFO}

    def lstat_with_special_file(path: Path):
        if path in invalid_modes:
            return SimpleNamespace(st_mode=invalid_modes[path])
        return original_lstat(path)

    monkeypatch.setattr(Path, "lstat", lstat_with_special_file)
    with pytest.raises(OSError):
        progress._open_jsonl_append(symlink)
    with pytest.raises(OSError):
        progress._open_jsonl_append(special)

    source_stage, conversion_stage, _selections, _bindings = _prepared_history_stages(
        tmp_path
    )
    with pytest.raises(runner.LegacyHistoryRunError) as failure:
        runner.run_legacy_source_history_stage(
            source_stage=source_stage,
            conversion_stage=conversion_stage,
            copy_path=tmp_path / "independent-copy",
            log_path=symlink,
        )
    assert failure.value.code == "log_unavailable"


def test_runner_refuses_existing_unowned_destination_without_overwriting(
    tmp_path: Path,
) -> None:
    source_stage, conversion_stage, _selections, _bindings = _prepared_history_stages(
        tmp_path
    )
    copy_path = tmp_path / "independent-copy"
    copy_path.mkdir()
    marker = copy_path / "user-file.txt"
    marker.write_text("keep", encoding="utf-8")
    source_before = _tree_hashes(source_stage)
    conversion_before = _tree_hashes(conversion_stage)

    with pytest.raises(runner.LegacyHistoryRunError) as failure:
        runner.run_legacy_source_history_stage(
            source_stage=source_stage,
            conversion_stage=conversion_stage,
            copy_path=copy_path,
        )

    assert failure.value.code == "copy_destination_exists"
    assert marker.read_text(encoding="utf-8") == "keep"
    assert source_before == _tree_hashes(source_stage)
    assert conversion_before == _tree_hashes(conversion_stage)


def test_summary_contains_counts_and_no_workspace_or_local_paths(
    tmp_path: Path,
) -> None:
    source_stage, conversion_stage, selections, _bindings = _prepared_history_stages(
        tmp_path
    )
    copy_path = tmp_path / "independent-copy"

    summary = runner.run_legacy_source_history_stage(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        copy_path=copy_path,
    )
    encoded = json.dumps(summary, sort_keys=True)

    assert summary["archive_count"] == len(selections)
    assert summary["copied_file_count"] > 0
    assert summary["copied_bytes"] > 0
    assert all(workspace_id not in encoded for workspace_id in selections.values())


def test_verify_only_checks_completion_markers_without_running_conversion(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_stage, conversion_stage, _selections, _bindings = _prepared_history_stages(
        tmp_path
    )
    copy_path = tmp_path / "independent-copy"
    runner.run_legacy_source_history_stage(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        copy_path=copy_path,
    )

    result = cli.main(["--verify-only", "--copy-path", str(copy_path)])

    summary = json.loads(capsys.readouterr().out)
    assert result == 0
    assert summary["status"] == "complete"
    assert summary["validation_scope"] == "completion_markers_only"
    assert summary["full_parity"] is False


def test_long_fixture_emits_liveness_heartbeat_with_observed_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_stage, conversion_stage, _selections, _bindings = _prepared_history_stages(
        tmp_path
    )
    original_copy_file = runner._copy_file

    def delayed_copy(source: Path, target: Path, progress_callback) -> None:
        time.sleep(1.1)
        original_copy_file(source, target, progress_callback)

    monkeypatch.setattr(runner, "_copy_file", delayed_copy)
    result = runner.run_legacy_source_history_stage(
        source_stage=source_stage,
        conversion_stage=conversion_stage,
        copy_path=tmp_path / "independent-copy",
        heartbeat_seconds=1,
    )

    capsys.readouterr()
    records = [
        json.loads(line)
        for line in Path(result["log_file"]).read_text(encoding="utf-8").splitlines()
    ]
    heartbeat = next(item for item in records if item["event"] == "heartbeat")
    assert heartbeat["phase"] == "copy"
    assert 0 <= heartbeat["files_completed"] <= heartbeat["files_total"]
    assert 0 <= heartbeat["bytes_completed"] <= heartbeat["bytes_total"]
    assert "percent" not in heartbeat


def test_cli_reports_stable_exit_code_and_machine_readable_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli,
        "run_legacy_source_history_stage",
        lambda **_kwargs: (_ for _ in ()).throw(
            runner.LegacyHistoryRunError("copy_failed", phase="copy")
        ),
    )

    result = cli.main(
        [
            "--source-stage",
            str(tmp_path / "source"),
            "--conversion-stage",
            str(tmp_path / "conversion"),
            "--copy-path",
            str(tmp_path / "copy"),
        ]
    )

    captured = capsys.readouterr()
    summary = json.loads(captured.out)
    assert result == 3
    assert summary["status"] == "failed"
    assert summary["reason"] == "copy_failed"
    assert summary["phase"] == "copy"
    assert summary["copy_status"] == "not_started"
    assert str(tmp_path) not in captured.out
