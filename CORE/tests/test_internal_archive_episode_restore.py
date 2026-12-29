"""C3 episode restoration, immutable storage, and NovelExport v1 tests."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from _internal_archive_classification_support import PROJECT_B, post
from _internal_archive_episode_restore_support import (
    apply_manual_decision,
    create_restore_fixture,
    plan_for,
    with_body_state,
)

from novel_core._internal_archive_curation_models import CurationEvidenceRef
from novel_core._internal_archive_episode_restore_models import (
    EpisodeArticleSelection,
    EpisodeRestoreInputError,
)
from novel_core.internal_archive_episode_restore import (
    InternalArchiveEpisodeRestoreService,
)

MAX_NOVEL_RESPONSE_BYTES = 60 * 1024


def test_episode_document_matches_novel_export_v1_fixture_and_preserves_body(
    tmp_path: Path,
) -> None:
    body = "  first body\t\n　end  "
    fixture = create_restore_fixture(
        tmp_path / "workspace",
        posts=(post(1, 101, body, trip="◆target"),),
    )
    subject_key = fixture.snapshot.items[0].subject_key
    plan = plan_for(
        fixture,
        titles=("fixture episode",),
        item_overrides={
            subject_key: {
                "role": "bonus",
                "section": "main",
                "body_inclusion": "included",
                "reason": "fixture body included",
            }
        },
    )
    service = InternalArchiveEpisodeRestoreService.initialize(fixture.root)
    receipt = service.restore(plan)
    document = service.episode_document(receipt.restore_id, receipt.revision, 1)

    expected_path = (
        Path(__file__).parent
        / "fixtures"
        / "internal_archive"
        / "novel_export_v1_minimal.json"
    )
    expected = json.loads(expected_path.read_text(encoding="utf-8"))
    expected["completeness"]["source_status"] = fixture.classification.status
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    expected["project_id"] = fixture.project_uuid
    expected["curation_run_id"] = fixture.curation_id
    expected["revision"] = fixture.snapshot.curation_revision
    expected_item = expected["main_items"][0]
    expected_item["source"]["post_parse_id"] = plan.items[0].observation.parse_run_id
    expected_item["body"]["source_sha256"] = digest
    expected_item["body"]["effective_sha256"] = digest
    expected_item["body"]["segments"][0]["source_sha256"] = digest
    expected_item["body"]["segments"][0]["effective_sha256"] = digest
    expected_item["body"]["segments"][0]["end_cp"] = len(body)
    expected_item["body"]["segments"][0]["effective_end_cp"] = len(body)

    assert _canonical_v1(document) == expected
    encoded = service.encode_episode(receipt.restore_id, receipt.revision, 1)
    assert encoded.endswith(b"\n")
    assert (
        encoded.decode("utf-8")
        == json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    )
    actual_item = cast(dict[str, object], cast(list[object], document["main_items"])[0])
    actual_body = cast(dict[str, object], actual_item["body"])
    assert actual_body["effective_text"] == body
    assert actual_body["effective_sha256"] == digest


def test_episode_boundaries_titles_sections_and_adopted_order_are_explicit(
    tmp_path: Path,
) -> None:
    fixture = create_restore_fixture(tmp_path / "workspace")
    subject_keys = tuple(item.subject_key for item in fixture.snapshot.items)
    assert len(subject_keys) == 3
    plan = plan_for(
        fixture,
        groups=(subject_keys[:2], subject_keys[2:]),
        titles=("第一話", None),
        order_states=("confirmed", "unknown"),
        item_overrides={subject_keys[1]: {"role": "bonus", "section": "supplement"}},
    )
    service = InternalArchiveEpisodeRestoreService.initialize(fixture.root)
    receipt = service.restore(plan)
    first = service.episode_document(receipt.restore_id, receipt.revision, 1)
    second = service.episode_document(receipt.restore_id, receipt.revision, 2)

    first_episode = cast(dict[str, object], first["episode"])
    second_episode = cast(dict[str, object], second["episode"])
    assert first_episode["title"] == "第一話"
    assert second_episode["title"] is None
    assert second_episode["order_state"] == "unknown"
    assert [item["role"] for item in first["main_items"]] == ["main"]  # type: ignore[index]
    assert [item["role"] for item in first["supplement_items"]] == ["bonus"]  # type: ignore[index]
    assert [
        item["item_id"] for item in first["main_items"] + first["supplement_items"]
    ] == [  # type: ignore[operator]
        fixture.snapshot.items[0].ordinal,
        fixture.snapshot.items[1].ordinal,
    ]
    assert [item["item_id"] for item in second["main_items"]] == [  # type: ignore[index]
        fixture.snapshot.items[2].ordinal
    ]
    assert cast(dict[str, object], first["completeness"])["complete"] is False
    assert cast(dict[str, object], second["completeness"])["complete"] is False

    wrong_groups = (tuple(reversed(subject_keys)),)
    wrong_order = plan_for(fixture, groups=wrong_groups)
    with pytest.raises(EpisodeRestoreInputError, match="preserve adopted"):
        service.restore(wrong_order)


def test_each_adopted_subject_requires_a_member_c1_observation_and_scope(
    tmp_path: Path,
) -> None:
    fixture = create_restore_fixture(tmp_path / "workspace")
    subjects = fixture.snapshot.items
    plan = plan_for(fixture)
    service = InternalArchiveEpisodeRestoreService.initialize(fixture.root)

    wrong_project = replace(plan, project_uuid=PROJECT_B)
    with pytest.raises(EpisodeRestoreInputError, match="another project"):
        service.restore(wrong_project)

    wrong_observation = plan_for(
        fixture,
        item_overrides={
            subjects[0].subject_key: {
                "observation": subjects[1].observations[0],
            }
        },
    )
    with pytest.raises(EpisodeRestoreInputError, match="not a member"):
        service.restore(wrong_observation)

    missing_subject = plan_for(
        fixture, groups=(tuple(item.subject_key for item in subjects[:-1]),)
    )
    with pytest.raises(EpisodeRestoreInputError, match="preserve adopted"):
        service.restore(missing_subject)


def test_multiple_observations_are_selected_explicitly_and_settings_append_revisions(
    tmp_path: Path,
) -> None:
    fixture = create_restore_fixture(
        tmp_path / "workspace",
        posts=(post(1, 101, "same body from two parses", trip="◆target"),),
        duplicate_thread_observations=True,
    )
    item = fixture.snapshot.items[0]
    assert len(item.observations) == 2
    service = InternalArchiveEpisodeRestoreService.initialize(fixture.root)
    first_plan = plan_for(fixture)
    first = service.restore(first_plan)
    replay = service.restore(first_plan)
    second_plan = plan_for(
        fixture,
        item_overrides={item.subject_key: {"observation": item.observations[1]}},
    )
    second = service.restore(second_plan)
    third_plan = plan_for(
        fixture,
        item_overrides={
            item.subject_key: {
                "observation": item.observations[1],
                "section": "supplement",
            }
        },
    )
    third = service.restore(third_plan)

    assert first.revision == replay.revision == 1
    assert replay.reused is True
    assert second.revision == 2
    assert third.revision == 3
    assert service.store.count_revisions(first.restore_id) == 3
    first_document = service.episode_document(first.restore_id, first.revision, 1)
    second_document = service.episode_document(second.restore_id, second.revision, 1)
    third_document = service.episode_document(third.restore_id, third.revision, 1)
    first_ref = cast(
        dict[str, object], cast(list[object], first_document["main_items"])[0]
    )
    second_ref = cast(
        dict[str, object], cast(list[object], second_document["main_items"])[0]
    )
    third_ref = cast(
        dict[str, object], cast(list[object], third_document["supplement_items"])[0]
    )
    assert cast(dict[str, object], first_ref["source"])["post_parse_id"] == (
        item.observations[0].parse_run_id
    )
    assert cast(dict[str, object], second_ref["source"])["post_parse_id"] == (
        item.observations[1].parse_run_id
    )
    assert cast(dict[str, object], third_ref["source"])["post_parse_id"] == (
        item.observations[1].parse_run_id
    )
    with closing(service.store._connect()) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute(
                "UPDATE episode_restore_revisions SET documents_json='[]' "
                "WHERE restore_id=? AND revision=1",
                (first.restore_id,),
            )
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute(
                "DELETE FROM episode_restore_revisions "
                "WHERE restore_id=? AND revision=1",
                (first.restore_id,),
            )
    assert service.episode_document(first.restore_id, 1, 1) == first_document


def test_empty_missing_deleted_and_whitespace_bodies_remain_distinct(
    tmp_path: Path,
) -> None:
    posts = (
        post(1, 101, "  AA\t本文Ａ\n続き  ", trip="◆target"),
        post(2, 102, "", trip="◆target"),
        with_body_state(post(3, 103, None, trip="◆target"), "missing"),
        with_body_state(post(4, 104, None, trip="◆target"), "deleted"),
    )
    fixture = create_restore_fixture(tmp_path / "workspace", posts=posts)
    subject_by_post_ordinal = {
        item.observations[0].post_ordinal: item.subject_key
        for item in fixture.snapshot.items
    }
    service = InternalArchiveEpisodeRestoreService.initialize(fixture.root)
    plan = plan_for(
        fixture,
        item_overrides={
            subject_by_post_ordinal[3]: {
                "body_inclusion": "excluded",
                "reason": "missing source",
            },
            subject_by_post_ordinal[4]: {
                "body_inclusion": "undecided",
                "reason": "deleted source",
            },
        },
    )
    missing_as_included = plan_for(
        fixture,
        item_overrides={subject_by_post_ordinal[3]: {"body_inclusion": "included"}},
    )
    with pytest.raises(EpisodeRestoreInputError, match="present"):
        service.restore(missing_as_included)

    receipt = service.restore(plan)
    document = service.episode_document(receipt.restore_id, receipt.revision, 1)
    main_items = cast(list[dict[str, object]], document["main_items"])
    diagnostics = cast(list[dict[str, object]], document["diagnostics"])
    assert [item["body"]["effective_text"] for item in main_items] == [  # type: ignore[index]
        "  AA\t本文Ａ\n続き  ",
        "",
    ]
    empty_body = cast(dict[str, object], main_items[1]["body"])
    empty_segments = cast(list[dict[str, object]], empty_body["segments"])
    assert empty_segments[0]["end_cp"] == 0
    assert {reason for row in diagnostics for reason in row["diagnostic_reasons"]} == {
        "excluded",
        "pending",
        "body_missing",
        "body_deleted",
    }
    counts = cast(dict[str, int], document["counts"])
    assert counts["included"] == 2
    assert counts["excluded"] == 1
    assert counts["pending"] == 1
    assert counts["stale"] == 2
    completeness = cast(dict[str, object], document["completeness"])
    assert completeness["source_status"] == "partial"
    assert completeness["snapshot_complete"] is False
    assert completeness["complete"] is False


def test_manual_overlay_revision_is_historical_and_stored_restore_is_frozen(
    tmp_path: Path,
) -> None:
    fixture = create_restore_fixture(
        tmp_path / "workspace",
        posts=(
            post(1, 101, "distinctive body number one", trip="◆target"),
            post(2, 102, "distinctive body number two", trip="◆target"),
        ),
        article_posts=(post(1, 102, "distinctive body number two", trip="◆target"),),
    )
    manual_revision = apply_manual_decision(fixture, "adopt", expected_revision=0)
    listing = fixture.classification.listings[0]
    article = EpisodeArticleSelection(
        CurationEvidenceRef(listing.article_parse_run_id, listing.article_post_ordinal),
        "confirmed",
        "fixture article order",
    )
    plan = plan_for(
        fixture,
        manual_match_revision=manual_revision,
        article_refs=((article,),),
    )
    service = InternalArchiveEpisodeRestoreService.initialize(fixture.root)
    first = service.restore(plan)
    original = service.episode_document(first.restore_id, first.revision, 1)

    later_revision = apply_manual_decision(
        fixture, "hold", expected_revision=manual_revision
    )
    historical = fixture.curation.manual_match_resolution(
        fixture.curation_id,
        listing.article_parse_run_id,
        listing.article_post_ordinal,
        manual_revision=manual_revision,
    )
    current = fixture.curation.manual_match_resolution(
        fixture.curation_id,
        listing.article_parse_run_id,
        listing.article_post_ordinal,
    )
    assert historical.state == "linked"
    assert current.state == "held"
    replay = service.restore(plan)
    assert replay.reused is True
    assert service.episode_document(first.restore_id, first.revision, 1) == original

    changed_plan = replace(plan, manual_match_revision=later_revision)
    with pytest.raises(EpisodeRestoreInputError, match="manual listing resolution"):
        service.restore(changed_plan)
    assert service.store.count_revisions(first.restore_id) == 1


def test_partial_snapshot_hold_and_undecided_counts_propagate(
    tmp_path: Path,
) -> None:
    fixture = create_restore_fixture(
        tmp_path / "workspace",
        thread_status="partial",
        article_coverage="partial",
        adopt_count=1,
        hold_count=1,
    )
    assert fixture.snapshot.complete is False
    assert fixture.snapshot.counts.hold == 1
    assert fixture.snapshot.counts.undecided == 1
    service = InternalArchiveEpisodeRestoreService.initialize(fixture.root)
    receipt = service.restore(plan_for(fixture))
    document = service.episode_document(receipt.restore_id, receipt.revision, 1)
    completeness = cast(dict[str, object], document["completeness"])
    assert completeness["source_status"] == "partial"
    assert completeness["article_coverage"] == "partial"
    assert completeness["snapshot_complete"] is False
    assert completeness["complete"] is False
    assert completeness["snapshot_counts"] == {
        "adopt": 1,
        "exclude": 0,
        "hold": 1,
        "undecided": 1,
    }


def test_restore_transaction_rolls_back_and_upstream_databases_are_read_only(
    tmp_path: Path,
) -> None:
    fixture = create_restore_fixture(tmp_path / "workspace")
    service = InternalArchiveEpisodeRestoreService.initialize(fixture.root)
    plan = plan_for(fixture)
    upstream_paths = tuple(
        fixture.root / name
        for name in (
            "source-store.sqlite3",
            "post-parse.sqlite3",
            "post-classification.sqlite3",
            "post-semantic-tasks.sqlite3",
            "post-curation.sqlite3",
        )
    )
    before = {path.name: _sha256_file(path) for path in upstream_paths}
    with closing(sqlite3.connect(service.store.database_path)) as connection:
        connection.execute(
            """CREATE TRIGGER fail_episode_restore
               BEFORE INSERT ON episode_restore_revisions
               BEGIN SELECT RAISE(ABORT, 'injected restore failure'); END"""
        )
        connection.commit()
    with pytest.raises(sqlite3.IntegrityError, match="injected restore failure"):
        service.restore(plan)
    with closing(service.store._connect()) as connection:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM episode_restore_revisions"
            ).fetchone()[0]
            == 0
        )
    assert {path.name: _sha256_file(path) for path in upstream_paths} == before


def test_episode_page_uses_utf8_60_kib_limit_and_reconstructs_unicode_body(
    tmp_path: Path,
) -> None:
    body = "あ" * 30_000
    fixture = create_restore_fixture(
        tmp_path / "workspace",
        posts=(post(1, 101, body, trip="◆target"),),
    )
    service = InternalArchiveEpisodeRestoreService.initialize(fixture.root)
    receipt = service.restore(plan_for(fixture))
    page = service.episode_page(
        receipt.restore_id,
        receipt.revision,
        1,
        byte_budget=MAX_NOVEL_RESPONSE_BYTES,
    )
    text_chunks: list[str] = []
    current = page
    while True:
        encoded = json.dumps(current, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
        assert len(encoded) <= MAX_NOVEL_RESPONSE_BYTES
        page_items = cast(list[dict[str, object]], current["items"])
        assert len(page_items) == 1
        body_chunk = cast(dict[str, object], page_items[0]["body_chunk"])
        text_chunks.append(cast(str, body_chunk["text"]))
        next_cursor = current["next_cursor"]
        if next_cursor is None:
            break
        cursor = cast(dict[str, int], next_cursor)
        current = service.episode_page(
            receipt.restore_id,
            receipt.revision,
            1,
            item_offset=cursor["item_offset"],
            body_offset=cursor["body_offset"],
            byte_budget=MAX_NOVEL_RESPONSE_BYTES,
        )
    assert "".join(text_chunks) == body
    assert len(text_chunks) > 1
    with pytest.raises(EpisodeRestoreInputError, match="byte_budget"):
        service.episode_page(
            receipt.restore_id,
            receipt.revision,
            1,
            byte_budget=MAX_NOVEL_RESPONSE_BYTES + 1,
        )
    with pytest.raises(EpisodeRestoreInputError, match="byte_budget"):
        service.episode_page(
            receipt.restore_id,
            receipt.revision,
            1,
            byte_budget=1_023,
        )


def _canonical_v1(document: dict[str, object]) -> dict[str, object]:
    completeness = cast(dict[str, object], document["completeness"])
    return {
        "format": document["format"],
        "schema_version": document["schema_version"],
        "project_id": document["project_id"],
        "curation_run_id": document["curation_run_id"],
        "revision": document["revision"],
        "completeness": {
            "source_status": completeness["source_status"],
            "article_coverage": completeness["article_coverage"],
        },
        "episode": document["episode"],
        "counts": document["counts"],
        "relation_status_counts": document["relation_status_counts"],
        "main_items": document["main_items"],
        "supplement_items": document["supplement_items"],
        "diagnostics": document["diagnostics"],
    }


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
