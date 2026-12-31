from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from test_phase6_conversion import _legacy_source_history_stage, _tree_hashes

from novel_core.internal_archive_source_store import InternalArchiveSourceStore
from novel_core.phase6_conversion import (
    ConversionError,
    apply_conversion,
    import_legacy_source_history_stage,
    verify_conversion_stage,
)


def test_legacy_history_import_failure_is_incomplete_and_same_identity_resumes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stage, selections, _watched = _legacy_source_history_stage(tmp_path)
    output = tmp_path / "b2"
    apply_conversion(source_stage=stage, output_stage=output, selections=selections)
    output_before = _tree_hashes(output)
    output_copy = tmp_path / "copy"
    shutil.copytree(output, output_copy)
    copied_ledger = output_copy / "migration-ledger.sqlite3"
    copied_ledger_before = copied_ledger.read_bytes()
    asset_bindings = {asset_id: {1: 1, 2: 1} for asset_id in selections}
    import_method = InternalArchiveSourceStore.import_legacy_source_history
    calls = 0

    def fail_second_workspace(store: InternalArchiveSourceStore, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("injected second workspace failure")
        return import_method(store, **kwargs)

    monkeypatch.setattr(
        InternalArchiveSourceStore,
        "import_legacy_source_history",
        fail_second_workspace,
    )
    with pytest.raises(RuntimeError, match="injected second workspace failure"):
        import_legacy_source_history_stage(
            source_stage=stage,
            conversion_stage=output,
            output_stage_copy=output_copy,
            selections=selections,
            fetch_source_bindings=asset_bindings,
        )

    import_state = output_copy / "legacy-source-history-import.json"
    incomplete = json.loads(import_state.read_text(encoding="utf-8"))
    assert incomplete["status"] == "in_progress"
    assert len(incomplete["operation_sha256"]) == 64
    assert _tree_hashes(output) == output_before
    assert copied_ledger.read_bytes() == copied_ledger_before
    with pytest.raises(ConversionError) as incomplete_error:
        verify_conversion_stage(output_copy)
    assert incomplete_error.value.code == "history_import_incomplete"

    changed_bindings = {asset_id: {1: 1} for asset_id in selections}
    with pytest.raises(ConversionError) as error:
        import_legacy_source_history_stage(
            source_stage=stage,
            conversion_stage=output,
            output_stage_copy=output_copy,
            selections=selections,
            fetch_source_bindings=changed_bindings,
        )
    assert error.value.code == "history_import_identity_conflict"
    assert json.loads(import_state.read_text(encoding="utf-8"))["status"] == (
        "in_progress"
    )

    monkeypatch.setattr(
        InternalArchiveSourceStore,
        "import_legacy_source_history",
        import_method,
    )
    resumed = import_legacy_source_history_stage(
        source_stage=stage,
        conversion_stage=output,
        output_stage_copy=output_copy,
        selections=selections,
        fetch_source_bindings=asset_bindings,
    )

    assert resumed["status"] == "complete"
    assert resumed["archive_count"] == 2
    assert json.loads(import_state.read_text(encoding="utf-8"))["status"] == (
        "complete"
    )
    assert verify_conversion_stage(output_copy)["status"] == "complete"
    assert _tree_hashes(output) == output_before
    assert copied_ledger.read_bytes() == copied_ledger_before
