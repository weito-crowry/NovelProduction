"""C2-B semantic task preparation and immutable result revision tests."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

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

from novel_core._internal_archive_semantic_models import SemanticInputValidationError
from novel_core.internal_archive_semantic_tasks import (
    InternalArchiveSemanticTaskService,
)


def _fixture(
    root: Path,
    *,
    posts: tuple[Any, ...] | None = None,
    project_uuid: str = PROJECT_A,
    article_posts: tuple[Any, ...] | None = None,
    thread_key: str = "semantic-thread",
) -> tuple[Path, str, tuple[str, ...]]:
    classification, source_store, parse_store = create_service(root)
    thread = save_thread(
        source_store,
        parse_store,
        f"thread-{project_uuid[-1]}-{thread_key}",
        posts
        or tuple(
            post(
                index,
                100 + index,
                f"fixture body for post {index} with enough matching content",
                trip="◆target",
            )
            for index in range(1, 10)
        ),
        thread_key=thread_key,
        project_uuid=project_uuid,
    )
    article = save_article(
        source_store,
        parse_store,
        f"article-{project_uuid[-1]}-{thread_key}",
        article_posts
        if article_posts is not None
        else (
            post(
                1,
                102,
                "fixture body for post 2 with enough matching content",
                trip="◆target",
            ),
        ),
        project_uuid=project_uuid,
    )
    identity = create_identity(classification, project_uuid=project_uuid)
    matching = classification.create_match_run(
        project_uuid=project_uuid,
        thread_parse_run_ids=(thread,),
        article_parse_run_ids=(article,),
    )
    run = classification.create_classification_run(
        project_uuid=project_uuid,
        author_identity_id=identity.identity_id,
        matching_run_id=matching.run_id,
        article_coverage="complete",
    )
    ordered_subjects = tuple(
        item.subject_key
        for item in sorted(run.posts, key=lambda item: item.selected_post_ordinal)
    )
    return root, run.run_id, ordered_subjects


def _valid_result(
    task: Any, *, work: str = "target", kind: str = "main"
) -> dict[str, object]:
    target = next(item for item in task.context if item.relation == "target")
    return {
        "task_id": task.task_id,
        "task_fingerprint": task.task_fingerprint,
        "work_belonging": work,
        "work_reason": "fixture work reason",
        "post_kind": kind,
        "kind_reason": "fixture kind reason",
        "evidence_refs": [
            {"parse_run_id": target.parse_run_id, "post_ordinal": target.post_ordinal}
        ],
        "actor_label": "fixture-agent",
        "agent_profile": task.agent_profile,
    }


def test_tasks_are_idempotent_and_context_is_ordered_and_paged(tmp_path: Path) -> None:
    root, run_id, subjects = _fixture(tmp_path / "workspace")
    baseline = {
        name: (root / name).read_bytes()
        for name in (
            "source-store.sqlite3",
            "post-parse.sqlite3",
            "post-classification.sqlite3",
        )
    }
    service = InternalArchiveSemanticTaskService.initialize(root)
    with pytest.raises(SemanticInputValidationError, match="subject_key was not found"):
        service.create_tasks(
            project_uuid=PROJECT_A,
            classification_run_id=run_id,
            subject_keys=(subjects[0], "missing-subject"),
        )
    assert service.list_tasks(PROJECT_A, run_id)[0] == 0
    task = service.create_tasks(
        project_uuid=PROJECT_A,
        classification_run_id=run_id,
        subject_keys=(subjects[1],),
    )[0]
    replay = service.create_tasks(
        project_uuid=PROJECT_A,
        classification_run_id=run_id,
        subject_keys=(subjects[1],),
    )[0]
    assert replay.task_id == task.task_id
    assert replay.reused is True
    detail = service.get_task(PROJECT_A, run_id, task.task_id)
    assert [item.post_ordinal for item in detail.context] == [1, 2, 3, 4]
    assert [item.relation for item in detail.context] == [
        "before",
        "target",
        "after",
        "after",
    ]
    assert (
        detail.context[1].body == "fixture body for post 2 with enough matching content"
    )
    assert detail.input["classification_post"]["actor_status"] == "target_author"  # type: ignore[index]
    assert detail.input["classification_post"]["listing_status"] == "listed"  # type: ignore[index]
    total, summaries = service.list_tasks(PROJECT_A, run_id, limit=1)
    assert total == 1
    assert summaries[0].task_id == task.task_id

    long_root, long_run, long_subjects = _fixture(
        tmp_path / "long-workspace",
        posts=(
            post(1, 101, "界" * 2500, trip="◆target"),
            post(2, 102, "target", trip="◆target"),
            post(3, 103, "after", trip="◆target"),
        ),
        article_posts=(),
    )
    long_service = InternalArchiveSemanticTaskService.initialize(long_root)
    long_task = long_service.create_tasks(
        project_uuid=PROJECT_A,
        classification_run_id=long_run,
        subject_keys=(long_subjects[0],),
        context_window=0,
    )[0]
    page1 = long_service.get_task(
        PROJECT_A, long_run, long_task.task_id, body_chars=1000
    )
    page2 = long_service.get_task(
        PROJECT_A, long_run, long_task.task_id, body_offset=1000, body_chars=1000
    )
    assert len(page1.context[0].body) == 1000
    assert page1.context[0].next_body_offset == 1000
    assert len(page2.context[0].body) == 1000
    assert page2.context[0].next_body_offset == 2000
    assert long_root.exists()

    changed_window = service.create_tasks(
        project_uuid=PROJECT_A,
        classification_run_id=run_id,
        subject_keys=(subjects[1],),
        context_window=1,
    )[0]
    changed_profile = service.create_tasks(
        project_uuid=PROJECT_A,
        classification_run_id=run_id,
        subject_keys=(subjects[1],),
        agent_profile="fictional-profile-v2",
    )[0]
    assert (
        len(
            {
                task.task_fingerprint,
                changed_window.task_fingerprint,
                changed_profile.task_fingerprint,
            }
        )
        == 3
    )
    assert {name: (root / name).read_bytes() for name in baseline} == baseline


def test_missing_ordinals_body_state_and_held_duplicate_observations_remain_visible(
    tmp_path: Path,
) -> None:
    root, run_id, subjects = _fixture(
        tmp_path / "gaps",
        posts=(
            post(1, 201, None, trip="◆target", body_state="missing"),
            post(3, 203, "target body", trip="◆target"),
        ),
        article_posts=(),
    )
    service = InternalArchiveSemanticTaskService.initialize(root)
    task = service.create_tasks(
        project_uuid=PROJECT_A,
        classification_run_id=run_id,
        subject_keys=(subjects[1],),
        context_window=2,
    )[0]
    detail = service.get_task(PROJECT_A, run_id, task.task_id)
    assert [item.post_ordinal for item in detail.context] == [1, 2, 3]
    assert detail.context[0].body_state == "missing"
    assert detail.context[1].missing is True
    assert detail.context[2].relation == "target"
    gap = detail.input["context_window"]
    assert isinstance(gap, dict)
    assert gap["missing_ordinal_count"] == 1
    assert gap["after_missing_count"] == 2

    held_root = tmp_path / "held"
    classification, source_store, parse_store = create_service(held_root)
    first = save_thread(
        source_store,
        parse_store,
        "held-first",
        (post(1, 301, "first conflicting body", trip="◆target"),),
        thread_key="same-thread",
    )
    second = save_thread(
        source_store,
        parse_store,
        "held-second",
        (post(1, 301, "second conflicting body", trip="◆other"),),
        thread_key="same-thread",
    )
    article = save_article(
        source_store,
        parse_store,
        "held-article",
        (post(1, 301, "first conflicting body", trip="◆target"),),
    )
    identity = create_identity(classification)
    matching = classification.create_match_run(
        project_uuid=PROJECT_A,
        thread_parse_run_ids=(first, second),
        article_parse_run_ids=(article,),
    )
    run = classification.create_classification_run(
        project_uuid=PROJECT_A,
        author_identity_id=identity.identity_id,
        matching_run_id=matching.run_id,
        article_coverage="complete",
    )
    held_subject = run.posts[0]
    assert held_subject.hold_reason == "conflicting_observations"
    held_tasks = InternalArchiveSemanticTaskService.initialize(held_root)
    held_receipt = held_tasks.create_tasks(
        project_uuid=PROJECT_A,
        classification_run_id=run.run_id,
        subject_keys=(held_subject.subject_key,),
    )[0]
    held_detail = held_tasks.get_task(PROJECT_A, run.run_id, held_receipt.task_id)
    snapshot = held_detail.input["classification_post"]
    assert isinstance(snapshot, dict)
    assert snapshot["hold_reason"] == "conflicting_observations"
    assert len(snapshot["observations"]) == 2  # type: ignore[arg-type]
    assert snapshot["actor_status"] == "unknown"
    assert snapshot["related_listings_and_candidates"]


def test_result_enums_evidence_validation_and_revision_history(tmp_path: Path) -> None:
    root, run_id, subjects = _fixture(tmp_path / "workspace")
    service = InternalArchiveSemanticTaskService.initialize(root)
    receipts = service.create_tasks(
        project_uuid=PROJECT_A,
        classification_run_id=run_id,
        subject_keys=subjects[:9],
        context_window=0,
    )
    work_values = ("target", "other_work", "unrelated", "unknown")
    kind_values = (
        "main",
        "title",
        "bonus",
        "correction",
        "setting",
        "notice",
        "chat",
        "reader",
        "unknown",
    )
    task_details = tuple(
        service.get_task(PROJECT_A, run_id, receipt.task_id) for receipt in receipts
    )
    results = tuple(
        _valid_result(
            task, work=work_values[index % len(work_values)], kind=kind_values[index]
        )
        for index, task in enumerate(task_details)
    )
    saved = service.submit_results(
        project_uuid=PROJECT_A, classification_run_id=run_id, results=results
    )
    assert len(saved) == 9
    assert all(not item.reused and item.revision == 1 for item in saved)
    first = service.submit_results(
        project_uuid=PROJECT_A,
        classification_run_id=run_id,
        results=(results[0],),
    )[0]
    assert first.result_id == saved[0].result_id
    assert first.reused is True

    changed = dict(results[0])
    changed["work_belonging"] = "other_work"
    second = service.submit_results(
        project_uuid=PROJECT_A,
        classification_run_id=run_id,
        results=(changed,),
    )[0]
    assert second.result_id != first.result_id
    assert second.revision == 2
    total, history = service.list_results(
        PROJECT_A, run_id, task_id=receipts[0].task_id
    )
    assert total == 2
    assert [item.revision for item in history] == [1, 2]  # type: ignore[attr-defined]
    assert [item.work_belonging for item in history] == ["target", "other_work"]  # type: ignore[attr-defined]

    invalid_cases: list[tuple[dict[str, object], str]] = []
    missing_evidence = dict(results[1])
    missing_evidence["evidence_refs"] = []
    invalid_cases.append((missing_evidence, "evidence_refs"))
    invalid_enum = dict(results[1])
    invalid_enum["post_kind"] = "maybe"
    invalid_cases.append((invalid_enum, "unsupported post_kind"))
    invalid_work = dict(results[1])
    invalid_work["work_belonging"] = "maybe"
    invalid_cases.append((invalid_work, "unsupported work_belonging"))
    invalid_confidence = dict(results[1])
    invalid_confidence["confidence"] = "certain"
    invalid_cases.append((invalid_confidence, "unsupported confidence"))
    foreign_ref = dict(results[1])
    foreign_ref["evidence_refs"] = [{"parse_run_id": "f" * 64, "post_ordinal": 99}]
    invalid_cases.append((foreign_ref, "outside the semantic task context"))
    unknown_field = dict(results[1])
    unknown_field["acceptance"] = "included"
    invalid_cases.append((unknown_field, "unsupported result field"))
    long_reason = dict(results[1])
    long_reason["work_reason"] = "x" * 1001
    invalid_cases.append((long_reason, "work_reason must contain"))
    wrong_type = dict(results[1])
    valid_ref = dict(wrong_type["evidence_refs"][0])  # type: ignore[index]
    valid_ref["post_ordinal"] = True
    wrong_type["evidence_refs"] = [valid_ref]
    invalid_cases.append((wrong_type, "evidence post ordinal ID"))
    missing_reason = dict(results[1])
    del missing_reason["kind_reason"]
    invalid_cases.append((missing_reason, "missing result field"))
    for invalid, message in invalid_cases:
        with pytest.raises(SemanticInputValidationError, match=message):
            service.submit_results(
                project_uuid=PROJECT_A,
                classification_run_id=run_id,
                results=(invalid,),
            )


def test_project_and_run_boundaries_and_batch_rollback(tmp_path: Path) -> None:
    root, run_a, subjects_a = _fixture(tmp_path / "workspace", project_uuid=PROJECT_A)
    _root_a2, run_a2, _subjects_a2 = _fixture(
        root,
        project_uuid=PROJECT_A,
        thread_key="project-a-second-thread",
    )
    _root_b, run_b, subjects_b = _fixture(
        root,
        project_uuid=PROJECT_B,
        thread_key="project-b-thread",
    )
    service = InternalArchiveSemanticTaskService.initialize(root)
    task_a = service.create_tasks(
        project_uuid=PROJECT_A,
        classification_run_id=run_a,
        subject_keys=(subjects_a[0],),
        context_window=0,
    )[0]
    task_b_receipts = service.create_tasks(
        project_uuid=PROJECT_B,
        classification_run_id=run_b,
        subject_keys=subjects_b[:2],
        context_window=0,
    )
    task_b, second_task_b = task_b_receipts
    with pytest.raises(SemanticInputValidationError, match="another project"):
        service.create_tasks(
            project_uuid=PROJECT_B,
            classification_run_id=run_a,
            subject_keys=(subjects_a[0],),
        )
    with pytest.raises(
        SemanticInputValidationError, match="another project or classification run"
    ):
        service.get_task(PROJECT_B, run_b, task_a.task_id)
    with pytest.raises(
        SemanticInputValidationError, match="another project or classification run"
    ):
        service.get_task(PROJECT_A, run_a2, task_a.task_id)
    valid_a = _valid_result(service.get_task(PROJECT_A, run_a, task_a.task_id))
    valid_b = _valid_result(service.get_task(PROJECT_B, run_b, task_b.task_id))
    valid_b_second = _valid_result(
        service.get_task(PROJECT_B, run_b, second_task_b.task_id)
    )
    with pytest.raises(
        SemanticInputValidationError, match="another project or classification run"
    ):
        service.submit_results(
            project_uuid=PROJECT_B,
            classification_run_id=run_b,
            results=(valid_a,),
        )

    with closing(service.store._connect()) as connection:
        connection.execute(
            f"""CREATE TRIGGER fixture_abort_second_result
                BEFORE INSERT ON semantic_results
                WHEN NEW.task_id = {second_task_b.task_id}
                BEGIN SELECT RAISE(ABORT, 'fixture batch rollback'); END"""
        )
        connection.commit()
    with pytest.raises(sqlite3.IntegrityError, match="fixture batch rollback"):
        service.submit_results(
            project_uuid=PROJECT_B,
            classification_run_id=run_b,
            results=(valid_b, valid_b_second),
        )
    total, history = service.list_results(PROJECT_B, run_b)
    assert total == 0
    assert history == ()


def test_existing_b1_c1_c2a_databases_are_read_only_and_store_is_versioned(
    tmp_path: Path,
) -> None:
    root, run_id, subjects = _fixture(tmp_path / "workspace")
    paths = tuple(
        root / name
        for name in (
            "source-store.sqlite3",
            "post-parse.sqlite3",
            "post-classification.sqlite3",
        )
    )
    before = tuple(path.read_bytes() for path in paths)
    service = InternalArchiveSemanticTaskService.initialize(root)
    assert service.store.database_path.name == "post-semantic-tasks.sqlite3"
    service.create_tasks(
        project_uuid=PROJECT_A,
        classification_run_id=run_id,
        subject_keys=(subjects[0],),
    )
    assert tuple(path.read_bytes() for path in paths) == before
    with closing(service.store._connect()) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute("UPDATE semantic_tasks SET agent_profile='changed'")
        connection.rollback()
