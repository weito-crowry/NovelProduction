"""I4-A-compatible deterministic author, match, and listing snapshots."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from _internal_archive_classification_support import (
    PROJECT_A,
    PROJECT_B,
    create_identity,
    create_service,
    post,
    save_article,
    save_thread,
)

from novel_core._internal_archive_classification_models import (
    CapAlias,
    ClassificationInputValidationError,
)


def test_exact_author_rules_unique_match_and_independent_default_axes(
    tmp_path: Path,
) -> None:
    service, source_store, parse_store = create_service(tmp_path / "workspace")
    target_body = "target author post with a sufficiently long body"
    thread_id = save_thread(
        source_store,
        parse_store,
        "authors-thread",
        (
            post(1, 10, target_body, trip="◆target", uid="target-uid"),
            post(
                2, 11, "other author post with a sufficiently long body", trip="◆other"
            ),
            post(3, 12, "uid only post with a sufficiently long body", uid="uid-only"),
            post(
                4,
                13,
                "cap alias post with a sufficiently long body",
                trip=None,
                uid="cap-uid",
                name="cap-target★",
            ),
        ),
    )
    article_id = save_article(
        source_store,
        parse_store,
        "authors-article",
        (post(1, 10, target_body, trip="◆target", uid="target-uid"),),
    )
    source_store_before = source_store.database_path.read_bytes()
    parse_store_before = parse_store.database_path.read_bytes()
    identity = create_identity(
        service,
        cap_aliases=(
            CapAlias("shitaraba", "board-a", "cap-target★", "fixture evidence"),
        ),
    )
    matching = service.create_match_run(
        project_uuid=PROJECT_A,
        thread_parse_run_ids=(thread_id,),
        article_parse_run_ids=(article_id,),
    )
    classified = service.create_classification_run(
        project_uuid=PROJECT_A,
        author_identity_id=identity.identity_id,
        matching_run_id=matching.run_id,
        article_coverage="complete",
    )

    assert matching.items[0].mechanical_status == "matched"
    assert matching.items[0].candidates[0].mechanical_status == "matched"
    assert matching.items[0].candidates[0].thread_parse_run_id == thread_id
    assert matching.items[0].candidates[0].thread_post_ordinal == 1
    by_number = {item.original_number: item for item in classified.posts}
    assert by_number[10].actor_status == "target_author"
    assert by_number[10].listing_status == "listed"
    assert by_number[10].work_belonging == "unknown"
    assert by_number[10].post_kind == "unknown"
    assert by_number[10].acceptance == "pending"
    assert by_number[11].actor_status == "other_author"
    assert by_number[11].listing_status == "not_listed"
    assert by_number[12].actor_status == "unknown"
    assert by_number[12].listing_status == "not_listed"
    assert by_number[13].actor_status == "target_author"
    assert by_number[13].actor_reason == "exact_scoped_cap_alias_match"
    assert source_store.database_path.read_bytes() == source_store_before
    assert parse_store.database_path.read_bytes() == parse_store_before
    with closing(
        sqlite3.connect(f"{service.store.database_path.as_uri()}?mode=ro", uri=True)
    ) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1


def test_scoped_cap_alias_can_identify_without_a_trip(
    tmp_path: Path,
) -> None:
    service, source_store, parse_store = create_service(tmp_path / "workspace")
    thread_id = save_thread(
        source_store,
        parse_store,
        "cap-only-thread",
        (
            post(
                1, 31, "formal cap author post with enough body text", name="Creator★"
            ),
            post(2, 32, "nearby name is not an exact cap alias", name="Creator ★"),
        ),
    )
    article_id = save_article(source_store, parse_store, "cap-only-article", ())
    identity = create_identity(
        service,
        trip_aliases=(),
        cap_aliases=(CapAlias("shitaraba", "board-a", "Creator★", "fixture evidence"),),
    )
    matching = service.create_match_run(
        project_uuid=PROJECT_A,
        thread_parse_run_ids=(thread_id,),
        article_parse_run_ids=(article_id,),
    )
    classified = service.create_classification_run(
        project_uuid=PROJECT_A,
        author_identity_id=identity.identity_id,
        matching_run_id=matching.run_id,
        article_coverage="complete",
    )

    by_number = {item.original_number: item for item in classified.posts}
    assert by_number[31].actor_status == "target_author"
    assert by_number[31].actor_reason == "exact_scoped_cap_alias_match"
    assert by_number[32].actor_status == "unknown"


def test_conflicting_same_thread_observations_are_preserved_and_held(
    tmp_path: Path,
) -> None:
    service, source_store, parse_store = create_service(tmp_path / "workspace")
    body = "same original body has enough detail for exact comparison"
    first_thread = save_thread(
        source_store,
        parse_store,
        "conflict-thread-one",
        (post(1, 21, body, trip="◆target"),),
        thread_key="stable-thread",
    )
    second_thread = save_thread(
        source_store,
        parse_store,
        "conflict-thread-two",
        (post(1, 21, body + " changed", trip="◆other"),),
        thread_key="stable-thread",
    )
    article = save_article(
        source_store,
        parse_store,
        "conflict-article",
        (post(1, 21, body, trip="◆target"),),
    )
    identity = create_identity(service)
    matching = service.create_match_run(
        project_uuid=PROJECT_A,
        thread_parse_run_ids=(first_thread, second_thread),
        article_parse_run_ids=(article,),
    )
    classified = service.create_classification_run(
        project_uuid=PROJECT_A,
        author_identity_id=identity.identity_id,
        matching_run_id=matching.run_id,
        article_coverage="complete",
    )

    assert len(classified.posts) == 1
    assert classified.posts[0].actor_status == "unknown"
    assert classified.posts[0].hold_reason == "conflicting_observations"
    assert {
        (item.parse_run_id, item.post_ordinal)
        for item in classified.posts[0].observations
    } == {(first_thread, 1), (second_thread, 1)}
    assert classified.listings[0].resolution == "held"
    assert classified.listings[0].reason == "conflicting_observations"


def test_ambiguous_candidates_remain_unknown_under_complete_coverage(
    tmp_path: Path,
) -> None:
    service, source_store, parse_store = create_service(tmp_path / "workspace")
    body = "same body makes the candidate evidence equally strong"
    first_thread = save_thread(
        source_store,
        parse_store,
        "ambiguous-thread-one",
        (post(1, 5, body, trip="◆target"),),
        thread_key="thread-one",
    )
    second_thread = save_thread(
        source_store,
        parse_store,
        "ambiguous-thread-two",
        (post(1, 5, body, trip="◆target"),),
        thread_key="thread-two",
    )
    article = save_article(
        source_store,
        parse_store,
        "ambiguous-article",
        (
            post(1, 5, body, trip="◆target"),
            post(2, 99, "a listed post with no matching original candidate"),
        ),
    )
    identity = create_identity(service)
    matching = service.create_match_run(
        project_uuid=PROJECT_A,
        thread_parse_run_ids=(first_thread, second_thread),
        article_parse_run_ids=(article,),
    )
    assert matching.items[0].mechanical_status == "ambiguous"
    assert tuple(item.mechanical_status for item in matching.items[0].candidates) == (
        "ambiguous",
        "ambiguous",
    )
    assert matching.items[0].evidence == {
        "candidate_count": 2,
        "listed_body_state": "present",
        "listed_number": 5,
    }
    assert matching.items[1].mechanical_status == "unmatched"
    assert matching.items[1].evidence == {
        "candidate_count": 0,
        "listed_body_state": "present",
        "listed_number": 99,
    }

    complete = service.create_classification_run(
        project_uuid=PROJECT_A,
        author_identity_id=identity.identity_id,
        matching_run_id=matching.run_id,
        article_coverage="complete",
    )
    partial = service.create_classification_run(
        project_uuid=PROJECT_A,
        author_identity_id=identity.identity_id,
        matching_run_id=matching.run_id,
        article_coverage="partial",
    )
    assert {item.listing_status for item in complete.posts} == {"unknown"}
    assert {item.listing_status for item in partial.posts} == {"unknown"}
    assert complete.listings[0].resolution == "held"
    assert complete.listings[0].reason == "ambiguous_candidates"
    assert complete.listings[1].resolution == "held"
    assert complete.listings[1].reason == "unmatched"
    assert complete.status == "partial"
    assert partial.run_id != complete.run_id


def test_thread_identity_separates_equal_numbers_and_duplicate_occurrences(
    tmp_path: Path,
) -> None:
    service, source_store, parse_store = create_service(tmp_path / "workspace")
    selected_body = "selected source post is long enough to be informative"
    first_thread = save_thread(
        source_store,
        parse_store,
        "separate-thread-one",
        (post(1, 8, selected_body, trip="◆target"),),
        thread_key="thread-one",
    )
    second_thread = save_thread(
        source_store,
        parse_store,
        "separate-thread-two",
        (post(1, 8, "different source post with another informative body"),),
        thread_key="thread-two",
    )
    article = save_article(
        source_store,
        parse_store,
        "separate-thread-article",
        (
            post(1, 8, selected_body, trip="◆target"),
            post(2, 8, selected_body, trip="◆target"),
        ),
    )
    identity = create_identity(service)
    matching = service.create_match_run(
        project_uuid=PROJECT_A,
        thread_parse_run_ids=(first_thread, second_thread),
        article_parse_run_ids=(article,),
    )
    classified = service.create_classification_run(
        project_uuid=PROJECT_A,
        author_identity_id=identity.identity_id,
        matching_run_id=matching.run_id,
        article_coverage="complete",
    )

    assert len(classified.posts) == 2
    assert classified.posts[0].subject_key != classified.posts[1].subject_key
    assert len(classified.listings) == 2
    assert all(item.resolution == "linked" for item in classified.listings), [
        (
            item.mechanical_status,
            item.reason,
            tuple(
                (
                    candidate.mechanical_status,
                    candidate.evidence.get("number_match"),
                    candidate.evidence.get("body_exact"),
                    candidate.evidence.get("body_informative"),
                    candidate.evidence.get("trip_match"),
                )
                for candidate in item.candidates
            ),
        )
        for item in matching.items
    ]
    assert classified.listings[0].subject_key == classified.listings[1].subject_key
    assert classified.summary["listing_occurrence_count"] == 2
    assert classified.summary["duplicate_listing_occurrence_count"] == 1
    assert len(classified.listings[0].candidates) == 2
    assert {item.listing_status for item in classified.posts} == {
        "listed",
        "not_listed",
    }


def test_missing_and_duplicate_original_numbers_keep_separate_references(
    tmp_path: Path,
) -> None:
    service, source_store, parse_store = create_service(tmp_path / "workspace")
    first_duplicate = "first duplicate body has more than twenty four chars"
    missing_number = "missing number body has more than twenty four chars"
    thread_id = save_thread(
        source_store,
        parse_store,
        "missing-duplicate-thread",
        (
            post(1, 9, first_duplicate, trip="◆target"),
            post(2, 9, "second duplicate body has more than twenty four chars"),
            post(3, None, missing_number, trip="◆target"),
        ),
    )
    article_id = save_article(
        source_store,
        parse_store,
        "missing-duplicate-article",
        (
            post(1, 9, first_duplicate, trip="◆target"),
            post(2, None, missing_number, trip="◆target"),
        ),
    )
    identity = create_identity(service)
    matching = service.create_match_run(
        project_uuid=PROJECT_A,
        thread_parse_run_ids=(thread_id,),
        article_parse_run_ids=(article_id,),
    )
    classified = service.create_classification_run(
        project_uuid=PROJECT_A,
        author_identity_id=identity.identity_id,
        matching_run_id=matching.run_id,
        article_coverage="complete",
    )

    assert len(classified.posts) == 3
    duplicate_subjects = {
        item.subject_key for item in classified.posts if item.original_number == 9
    }
    assert len(duplicate_subjects) == 2
    assert all(item.startswith("observation:") for item in duplicate_subjects)
    assert classified.listings[0].resolution == "linked", (
        tuple(
            (
                candidate.mechanical_status,
                candidate.evidence.get("number_match"),
                candidate.evidence.get("body_exact"),
                candidate.evidence.get("body_informative"),
                candidate.evidence.get("trip_match"),
            )
            for candidate in matching.items[0].candidates
        ),
        classified.listings[0],
    )
    assert classified.listings[0].subject_key in duplicate_subjects
    assert classified.listings[1].resolution == "held"
    assert classified.listings[1].reason == "stable_post_id_missing"
    missing_post = next(
        item for item in classified.posts if item.original_number is None
    )
    assert missing_post.listing_status == "unknown"
    assert missing_post.selected_parse_run_id == thread_id
    assert missing_post.selected_post_ordinal == 3


def test_partial_article_parse_and_unknown_coverage_never_produce_not_listed(
    tmp_path: Path,
) -> None:
    service, source_store, parse_store = create_service(tmp_path / "workspace")
    thread_id = save_thread(
        source_store,
        parse_store,
        "partial-thread",
        (post(1, 1, "unmatched original post has enough body text"),),
    )
    article_id = save_article(
        source_store, parse_store, "empty-article", (), status="partial"
    )
    identity = create_identity(service)
    matching = service.create_match_run(
        project_uuid=PROJECT_A,
        thread_parse_run_ids=(thread_id,),
        article_parse_run_ids=(article_id,),
    )
    classified = service.create_classification_run(
        project_uuid=PROJECT_A,
        author_identity_id=identity.identity_id,
        matching_run_id=matching.run_id,
        article_coverage="complete",
    )
    assert classified.posts[0].listing_status == "unknown"

    unknown = service.create_classification_run(
        project_uuid=PROJECT_A,
        author_identity_id=identity.identity_id,
        matching_run_id=matching.run_id,
        article_coverage="unknown",
    )
    assert unknown.posts[0].listing_status == "unknown"


def test_project_and_workspace_references_are_scoped(tmp_path: Path) -> None:
    workspace_a = tmp_path / "workspace-a"
    service, source_store, parse_store = create_service(workspace_a)
    thread_a = save_thread(
        source_store,
        parse_store,
        "project-a-thread",
        (post(1, 1, "project scoped original body text"),),
        project_uuid=PROJECT_A,
    )
    article_a = save_article(
        source_store,
        parse_store,
        "project-a-article",
        (),
        project_uuid=PROJECT_A,
    )
    with pytest.raises(
        ClassificationInputValidationError, match="another Archive project"
    ):
        service.create_match_run(
            project_uuid=PROJECT_B,
            thread_parse_run_ids=(thread_a,),
            article_parse_run_ids=(article_a,),
        )

    identity_b = create_identity(service, project_uuid=PROJECT_B)
    matching_a = service.create_match_run(
        project_uuid=PROJECT_A,
        thread_parse_run_ids=(thread_a,),
        article_parse_run_ids=(article_a,),
    )
    with pytest.raises(ClassificationInputValidationError, match="matching run"):
        service.create_classification_run(
            project_uuid=PROJECT_B,
            author_identity_id=identity_b.identity_id,
            matching_run_id=matching_a.run_id,
            article_coverage="complete",
        )

    service_b, source_store_b, parse_store_b = create_service(tmp_path / "workspace-b")
    thread_b = save_thread(
        source_store_b,
        parse_store_b,
        "project-b-thread",
        (post(1, 1, "project scoped original body text"),),
        project_uuid=PROJECT_A,
    )
    article_b = save_article(
        source_store_b,
        parse_store_b,
        "project-b-article",
        (),
        project_uuid=PROJECT_A,
    )
    with pytest.raises(ClassificationInputValidationError, match="internal workspace"):
        service.create_match_run(
            project_uuid=PROJECT_A,
            thread_parse_run_ids=(thread_b,),
            article_parse_run_ids=(article_b,),
        )
    assert service_b.store.workspace_id != service.store.workspace_id


def test_snapshots_are_idempotent_immutable_and_rollback_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, source_store, parse_store = create_service(tmp_path / "workspace")
    thread_id = save_thread(
        source_store,
        parse_store,
        "immutable-thread",
        (post(1, 3, "immutable matching body with enough detail", trip="◆target"),),
    )
    article_id = save_article(
        source_store,
        parse_store,
        "immutable-article",
        (post(1, 3, "immutable matching body with enough detail", trip="◆target"),),
    )
    identity = create_identity(service)
    first_match = service.create_match_run(
        project_uuid=PROJECT_A,
        thread_parse_run_ids=(thread_id,),
        article_parse_run_ids=(article_id,),
    )
    same_match = service.create_match_run(
        project_uuid=PROJECT_A,
        thread_parse_run_ids=(thread_id,),
        article_parse_run_ids=(article_id,),
    )
    assert first_match.run_id == same_match.run_id
    assert first_match.reused is False
    assert same_match.reused is True
    changed_article = save_article(
        source_store, parse_store, "changed-input-article", ()
    )
    changed_match = service.create_match_run(
        project_uuid=PROJECT_A,
        thread_parse_run_ids=(thread_id,),
        article_parse_run_ids=(changed_article,),
    )
    assert changed_match.run_id != first_match.run_id
    assert service.get_match_run(
        PROJECT_A, first_match.run_id
    ).article_parse_run_ids == (article_id,)

    first_classification = service.create_classification_run(
        project_uuid=PROJECT_A,
        author_identity_id=identity.identity_id,
        matching_run_id=first_match.run_id,
        article_coverage="complete",
    )
    same_classification = service.create_classification_run(
        project_uuid=PROJECT_A,
        author_identity_id=identity.identity_id,
        matching_run_id=first_match.run_id,
        article_coverage="complete",
    )
    changed_classification = service.create_classification_run(
        project_uuid=PROJECT_A,
        author_identity_id=identity.identity_id,
        matching_run_id=first_match.run_id,
        article_coverage="partial",
    )
    assert first_classification.run_id == same_classification.run_id
    assert same_classification.reused is True
    assert changed_classification.run_id != first_classification.run_id
    assert (
        service.get_classification_run(
            PROJECT_A, first_classification.run_id
        ).article_coverage
        == "complete"
    )
    assert service.store.count_runs("classification") == 2

    original_insert = service.store._insert_match_items

    def fail_match_insert(connection, run_id, items):
        raise RuntimeError("injected match save failure")

    monkeypatch.setattr(service.store, "_insert_match_items", fail_match_insert)
    other_article = save_article(
        source_store,
        parse_store,
        "rollback-article",
        (post(1, 4, "rollback matching body with sufficient detail"),),
    )
    with pytest.raises(RuntimeError, match="injected match"):
        service.create_match_run(
            project_uuid=PROJECT_A,
            thread_parse_run_ids=(thread_id,),
            article_parse_run_ids=(other_article,),
        )
    monkeypatch.setattr(service.store, "_insert_match_items", original_insert)
    assert service.store.count_runs("matching") == 2
    assert service.store.count_runs("classification") == 2

    original_classification_insert = service.store._insert_classification_items

    def fail_classification_insert(connection, run_id, matching_run_id, plan):
        raise RuntimeError("injected classification save failure")

    monkeypatch.setattr(
        service.store, "_insert_classification_items", fail_classification_insert
    )
    with pytest.raises(RuntimeError, match="injected classification"):
        service.create_classification_run(
            project_uuid=PROJECT_A,
            author_identity_id=identity.identity_id,
            matching_run_id=changed_match.run_id,
            article_coverage="unknown",
        )
    monkeypatch.setattr(
        service.store, "_insert_classification_items", original_classification_insert
    )
    assert service.store.count_runs("classification") == 2
