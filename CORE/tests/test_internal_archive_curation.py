"""C3 curation decisions, manual matching, and frozen snapshot tests."""

from __future__ import annotations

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

from novel_core._internal_archive_curation_models import (
    CurationDecisionOperation,
    CurationEvidenceRef,
    CurationInputValidationError,
    CurationRevisionConflictError,
    CurationStoreNotInitializedError,
    ManualMatchDecisionOperation,
    SemanticResultSelection,
)
from novel_core.internal_archive_classification import (
    InternalArchiveClassificationService,
)
from novel_core.internal_archive_curation import InternalArchiveCurationService
from novel_core.internal_archive_semantic_tasks import (
    InternalArchiveSemanticTaskService,
)


def _fixture(root: Path, *, project_uuid: str = PROJECT_A):
    classification, source, parse = create_service(root)
    thread = save_thread(
        source,
        parse,
        f"c3-thread-{project_uuid[-1]}",
        tuple(
            post(
                index,
                100 + index,
                f"distinctive body for C3 fixture post number {index}",
                trip="◆target",
            )
            for index in range(1, 6)
        ),
        thread_key=f"c3-thread-{project_uuid[-1]}",
        project_uuid=project_uuid,
    )
    article = save_article(
        source,
        parse,
        f"c3-article-{project_uuid[-1]}",
        (
            post(
                1,
                102,
                "distinctive body for C3 fixture post number 2",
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
    classified = classification.create_classification_run(
        project_uuid=project_uuid,
        author_identity_id=identity.identity_id,
        matching_run_id=matching.run_id,
        article_coverage="complete",
    )
    semantic = InternalArchiveSemanticTaskService.initialize(root)
    tasks = semantic.create_tasks(
        project_uuid=project_uuid,
        classification_run_id=classified.run_id,
        subject_keys=tuple(item.subject_key for item in classified.posts),
        context_window=0,
    )
    work_values = ("target", "unrelated", "unknown", "target", "other_work")
    submissions: list[dict[str, object]] = []
    for index, task in enumerate(tasks):
        detail = semantic.get_task(project_uuid, classified.run_id, task.task_id)
        context = detail.context[0]
        submissions.append(
            {
                "task_id": task.task_id,
                "task_fingerprint": task.task_fingerprint,
                "work_belonging": work_values[index],
                "work_reason": f"fixture work reason {index}",
                "post_kind": "main",
                "kind_reason": f"fixture kind reason {index}",
                "evidence_refs": [
                    {
                        "parse_run_id": context.parse_run_id,
                        "post_ordinal": context.post_ordinal,
                    }
                ],
                "actor_label": "fixture-agent",
                "agent_profile": task.agent_profile,
            }
        )
    receipts = semantic.submit_results(
        project_uuid=project_uuid,
        classification_run_id=classified.run_id,
        results=tuple(submissions),
    )
    selections = tuple(
        SemanticResultSelection(item.task_id, result.result_id, result.revision)
        for item, result in zip(tasks, receipts, strict=True)
    )
    return root, classified, tasks, selections


def _evidence(candidate) -> CurationEvidenceRef:
    return candidate.observations[0]


def test_curation_store_requires_explicit_init_and_enables_foreign_keys(
    tmp_path: Path,
) -> None:
    root, _, _, _ = _fixture(tmp_path / "workspace")
    database = root / "post-curation.sqlite3"
    with pytest.raises(CurationStoreNotInitializedError):
        InternalArchiveCurationService.open(root)
    assert database.exists() is False

    service = InternalArchiveCurationService.initialize(root)
    with closing(service.store._connect()) as connection:
        assert int(connection.execute("PRAGMA user_version").fetchone()[0]) == 1
        assert int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) == 1


def test_proposals_are_separate_from_explicit_decisions_and_upstream_is_read_only(
    tmp_path: Path,
) -> None:
    root, classified, _, selections = _fixture(tmp_path / "workspace")
    upstream_names = (
        "source-store.sqlite3",
        "post-parse.sqlite3",
        "post-classification.sqlite3",
        "post-semantic-tasks.sqlite3",
    )
    baseline = {name: (root / name).read_bytes() for name in upstream_names}
    service = InternalArchiveCurationService.initialize(root)
    run = service.create(
        project_uuid=PROJECT_A,
        classification_run_id=classified.run_id,
        semantic_results=selections[:3],
    )
    page = service.list_candidates(run.curation_id)
    first, second, third = page.items[:3]

    assert first.proposal == "adopt"
    assert first.semantic_result_revision == selections[0].revision
    assert first.decision == "undecided"
    assert second.proposal == "exclude"
    assert second.decision == "undecided"
    assert third.proposal == "hold"
    assert third.decision == "undecided"
    assert page.counts.undecided == 5
    assert {name: (root / name).read_bytes() for name in upstream_names} == baseline


def test_all_decision_states_batch_idempotence_and_snapshot_immutability(
    tmp_path: Path,
) -> None:
    root, classified, _, selections = _fixture(tmp_path / "workspace")
    service = InternalArchiveCurationService.initialize(root)
    run = service.create(
        project_uuid=PROJECT_A,
        classification_run_id=classified.run_id,
        semantic_results=selections,
    )
    candidates = service.list_candidates(run.curation_id).items
    first_batch = (
        CurationDecisionOperation(
            candidates[0].subject_key,
            "adopt",
            "accepted with source evidence",
            (_evidence(candidates[0]),),
        ),
        CurationDecisionOperation(
            candidates[1].subject_key,
            "adopt",
            "second accepted source",
            (_evidence(candidates[1]),),
        ),
        CurationDecisionOperation(
            candidates[2].subject_key,
            "exclude",
            "outside selected story",
            (_evidence(candidates[2]),),
        ),
        CurationDecisionOperation(
            candidates[3].subject_key,
            "hold",
            "needs a human comparison",
            (_evidence(candidates[3]),),
        ),
    )
    applied = service.apply_decisions(
        curation_id=run.curation_id,
        expected_revision=0,
        actor_label="curator",
        operations=first_batch,
    )
    replay = service.apply_decisions(
        curation_id=run.curation_id,
        expected_revision=0,
        actor_label="curator",
        operations=first_batch,
    )
    assert applied.revision == replay.revision == 1
    assert replay.reused is True

    initial_page = service.list_candidates(run.curation_id)
    assert initial_page.counts.adopt == 2
    assert initial_page.counts.exclude == 1
    assert initial_page.counts.hold == 1
    assert initial_page.counts.undecided == 1
    frozen = service.create_snapshot(
        curation_id=run.curation_id,
        expected_revision=1,
        ordered_subject_keys=(candidates[1].subject_key, candidates[0].subject_key),
    )
    assert frozen.complete is False
    assert frozen.counts.hold == 1
    assert frozen.counts.undecided == 1
    assert [item.subject_key for item in frozen.items] == [
        candidates[1].subject_key,
        candidates[0].subject_key,
    ]
    assert all(item.decision_revision == 1 for item in frozen.items)
    assert all(item.observations for item in frozen.items)

    changed = service.apply_decisions(
        curation_id=run.curation_id,
        expected_revision=1,
        actor_label="curator",
        operations=(
            CurationDecisionOperation(
                candidates[3].subject_key,
                "exclude",
                "review completed",
                (_evidence(candidates[3]),),
            ),
            CurationDecisionOperation(
                candidates[4].subject_key,
                "exclude",
                "review completed",
                (_evidence(candidates[4]),),
            ),
        ),
    )
    assert changed.revision == 2
    replayed_snapshot = service.create_snapshot(
        curation_id=run.curation_id,
        expected_revision=1,
        ordered_subject_keys=(candidates[1].subject_key, candidates[0].subject_key),
    )
    assert replayed_snapshot.snapshot_id == frozen.snapshot_id
    assert replayed_snapshot.reused is True
    assert service.get_snapshot(frozen.snapshot_id) == frozen

    complete = service.create_snapshot(
        curation_id=run.curation_id,
        expected_revision=2,
        ordered_subject_keys=(candidates[0].subject_key, candidates[1].subject_key),
    )
    assert complete.complete is True
    assert complete.counts.undecided == 0
    assert [item.ordinal for item in complete.items] == [1, 2]
    assert complete.items[0].decision_reason == "accepted with source evidence"

    with pytest.raises(CurationRevisionConflictError):
        service.apply_decisions(
            curation_id=run.curation_id,
            expected_revision=1,
            actor_label="curator",
            operations=(
                CurationDecisionOperation(
                    candidates[0].subject_key,
                    "exclude",
                    "changed after snapshot",
                    (_evidence(candidates[0]),),
                ),
            ),
        )
    assert service.get_snapshot(frozen.snapshot_id).items[0].decision_reason == (
        "second accepted source"
    )


def test_manual_match_history_is_separate_and_keeps_i3_priority_rules(
    tmp_path: Path,
) -> None:
    root, classified, _, selections = _fixture(tmp_path / "workspace")
    service = InternalArchiveCurationService.initialize(root)
    run = service.create(
        project_uuid=PROJECT_A,
        classification_run_id=classified.run_id,
        semantic_results=selections,
    )
    listing = classified.listings[0]
    candidate = listing.candidates[0]
    listing_ref = CurationEvidenceRef(
        listing.article_parse_run_id, listing.article_post_ordinal
    )
    with pytest.raises(
        CurationInputValidationError, match="actor must be agent or human"
    ):
        service.apply_manual_match_decisions(
            curation_id=run.curation_id,
            expected_revision=0,
            actor_label="curator",
            operations=(
                ManualMatchDecisionOperation(
                    listing.article_parse_run_id,
                    listing.article_post_ordinal,
                    candidate.candidate_ordinal,
                    candidate.subject_key,
                    "hold",
                    "actor check fixture",
                    (listing_ref,),
                ),
            ),
        )
    initial = service.manual_match_resolution(
        run.curation_id,
        listing.article_parse_run_id,
        listing.article_post_ordinal,
    )
    assert initial.state == "linked"
    operation = ManualMatchDecisionOperation(
        listing.article_parse_run_id,
        listing.article_post_ordinal,
        candidate.candidate_ordinal,
        candidate.subject_key,
        "hold",
        "ambiguous supporting evidence",
        (listing_ref,),
    )
    hold = service.apply_manual_match_decisions(
        curation_id=run.curation_id,
        expected_revision=0,
        actor_label="human",
        operations=(operation,),
    )
    held = service.manual_match_resolution(
        run.curation_id,
        listing.article_parse_run_id,
        listing.article_post_ordinal,
    )
    assert held.state == "held"
    assert held.reason == "active_manual_hold"
    assert service.list_candidates(run.curation_id).items[1].decision == "undecided"

    reject = ManualMatchDecisionOperation(
        listing.article_parse_run_id,
        listing.article_post_ordinal,
        candidate.candidate_ordinal,
        candidate.subject_key,
        "reject",
        "candidate did not match after review",
        (listing_ref,),
    )
    result = service.apply_manual_match_decisions(
        curation_id=run.curation_id,
        expected_revision=hold.revision,
        actor_label="human",
        operations=(reject,),
    )
    assert result.revision == 2
    assert (
        service.manual_match_resolution(
            run.curation_id,
            listing.article_parse_run_id,
            listing.article_post_ordinal,
        ).state
        == "unmatched"
    )
    historical = service.manual_match_resolution(
        run.curation_id,
        listing.article_parse_run_id,
        listing.article_post_ordinal,
        manual_revision=1,
    )
    assert historical.state == "held"
    assert historical.reason == "active_manual_hold"
    with pytest.raises(CurationInputValidationError, match="history"):
        service.manual_match_resolution(
            run.curation_id,
            listing.article_parse_run_id,
            listing.article_post_ordinal,
            manual_revision=3,
        )
    history = service.manual_match_history(
        run.curation_id,
        listing.article_parse_run_id,
        listing.article_post_ordinal,
    )
    assert [item.decision for item in history] == ["hold", "reject"]
    assert [item.revision for item in history] == [1, 2]


def test_ambiguous_manual_adopt_does_not_override_mechanical_conflict(
    tmp_path: Path,
) -> None:
    root = tmp_path / "ambiguous"
    classification, source, parse = create_service(root)
    body = "the same distinctive passage appears in two candidate threads"
    first_thread = save_thread(
        source,
        parse,
        "c3-ambiguous-first",
        (post(1, 401, body, trip="◆target"),),
        thread_key="c3-ambiguous-first",
    )
    second_thread = save_thread(
        source,
        parse,
        "c3-ambiguous-second",
        (post(1, 401, body, trip="◆target"),),
        thread_key="c3-ambiguous-second",
    )
    article = save_article(
        source,
        parse,
        "c3-ambiguous-article",
        (post(1, 401, body, trip="◆target"),),
    )
    identity = create_identity(classification)
    matching = classification.create_match_run(
        project_uuid=PROJECT_A,
        thread_parse_run_ids=(first_thread, second_thread),
        article_parse_run_ids=(article,),
    )
    classified = classification.create_classification_run(
        project_uuid=PROJECT_A,
        author_identity_id=identity.identity_id,
        matching_run_id=matching.run_id,
        article_coverage="complete",
    )
    InternalArchiveSemanticTaskService.initialize(root)
    service = InternalArchiveCurationService.initialize(root)
    run = service.create(
        project_uuid=PROJECT_A,
        classification_run_id=classified.run_id,
    )
    listing = classified.listings[0]
    assert len(listing.candidates) == 2
    assert {item.mechanical_status for item in listing.candidates} == {"ambiguous"}
    initial = service.manual_match_resolution(
        run.curation_id,
        listing.article_parse_run_id,
        listing.article_post_ordinal,
    )
    assert initial.state == "held"

    first = listing.candidates[0]
    listing_ref = CurationEvidenceRef(
        listing.article_parse_run_id, listing.article_post_ordinal
    )
    service.apply_manual_match_decisions(
        curation_id=run.curation_id,
        expected_revision=0,
        actor_label="human",
        operations=(
            ManualMatchDecisionOperation(
                listing.article_parse_run_id,
                listing.article_post_ordinal,
                first.candidate_ordinal,
                first.subject_key,
                "adopt",
                "candidate was inspected manually",
                (listing_ref,),
            ),
        ),
    )
    after_adopt = service.manual_match_resolution(
        run.curation_id,
        listing.article_parse_run_id,
        listing.article_post_ordinal,
    )
    assert after_adopt.state == "held"
    assert after_adopt.reason == "no_unique_clean_match"

    second = listing.candidates[1]
    service.apply_manual_match_decisions(
        curation_id=run.curation_id,
        expected_revision=1,
        actor_label="human",
        operations=(
            ManualMatchDecisionOperation(
                listing.article_parse_run_id,
                listing.article_post_ordinal,
                second.candidate_ordinal,
                second.subject_key,
                "hold",
                "second candidate needs review",
                (listing_ref,),
            ),
        ),
    )
    after_hold = service.manual_match_resolution(
        run.curation_id,
        listing.article_parse_run_id,
        listing.article_post_ordinal,
    )
    assert after_hold.state == "held"
    assert after_hold.reason == "active_manual_hold"


def test_scope_membership_and_evidence_are_validated(tmp_path: Path) -> None:
    root, classified, tasks, selections = _fixture(tmp_path / "workspace")
    service = InternalArchiveCurationService.initialize(root)
    run = service.create(
        project_uuid=PROJECT_A,
        classification_run_id=classified.run_id,
        semantic_results=selections,
    )
    candidates = service.list_candidates(run.curation_id).items
    with pytest.raises(CurationInputValidationError, match="project and workspace"):
        service.create(
            project_uuid=PROJECT_B,
            classification_run_id=classified.run_id,
        )
    with pytest.raises(CurationInputValidationError, match="classification run"):
        service.create(
            project_uuid=PROJECT_A,
            classification_run_id="f" * 64,
        )
    with pytest.raises(CurationInputValidationError, match="result ID and revision"):
        service.create(
            project_uuid=PROJECT_A,
            classification_run_id=classified.run_id,
            semantic_results=(
                SemanticResultSelection(
                    selections[0].task_id,
                    selections[1].result_id,
                    selections[1].revision,
                ),
            ),
        )
    classification, source, parse = create_service(root)
    other_thread = save_thread(
        source,
        parse,
        "c3-other-project-thread",
        (post(1, 701, "project B semantic body", trip="◆target"),),
        thread_key="c3-other-project-thread",
        project_uuid=PROJECT_B,
    )
    other_article = save_article(
        source,
        parse,
        "c3-other-project-article",
        (post(1, 701, "project B semantic body", trip="◆target"),),
        project_uuid=PROJECT_B,
    )
    other_identity = create_identity(classification, project_uuid=PROJECT_B)
    other_matching = classification.create_match_run(
        project_uuid=PROJECT_B,
        thread_parse_run_ids=(other_thread,),
        article_parse_run_ids=(other_article,),
    )
    other_classified = classification.create_classification_run(
        project_uuid=PROJECT_B,
        author_identity_id=other_identity.identity_id,
        matching_run_id=other_matching.run_id,
        article_coverage="complete",
    )
    semantic = InternalArchiveSemanticTaskService.open(root)
    other_task = semantic.create_tasks(
        project_uuid=PROJECT_B,
        classification_run_id=other_classified.run_id,
        subject_keys=(other_classified.posts[0].subject_key,),
        context_window=0,
    )[0]
    other_context = semantic.get_task(
        PROJECT_B, other_classified.run_id, other_task.task_id
    ).context[0]
    other_result = semantic.submit_results(
        project_uuid=PROJECT_B,
        classification_run_id=other_classified.run_id,
        results=(
            {
                "task_id": other_task.task_id,
                "task_fingerprint": other_task.task_fingerprint,
                "work_belonging": "target",
                "work_reason": "project B result",
                "post_kind": "main",
                "kind_reason": "project B kind",
                "evidence_refs": [
                    {
                        "parse_run_id": other_context.parse_run_id,
                        "post_ordinal": other_context.post_ordinal,
                    }
                ],
                "actor_label": "fixture-agent",
                "agent_profile": other_task.agent_profile,
            },
        ),
    )[0]
    with pytest.raises(CurationInputValidationError, match="another project, run"):
        service.create(
            project_uuid=PROJECT_A,
            classification_run_id=classified.run_id,
            semantic_results=(
                SemanticResultSelection(
                    other_task.task_id, other_result.result_id, other_result.revision
                ),
            ),
        )
    with pytest.raises(CurationInputValidationError, match="curation subject"):
        service.apply_decisions(
            curation_id=run.curation_id,
            expected_revision=0,
            actor_label="curator",
            operations=(
                CurationDecisionOperation(
                    other_classified.posts[0].subject_key,
                    "exclude",
                    "cross-run subject",
                ),
            ),
        )
    with pytest.raises(CurationInputValidationError, match="at most one"):
        duplicate_profile_task = InternalArchiveSemanticTaskService.open(
            root
        ).create_tasks(
            project_uuid=PROJECT_A,
            classification_run_id=classified.run_id,
            subject_keys=(classified.posts[0].subject_key,),
            context_window=1,
            agent_profile="another-profile",
        )[0]
        detail = InternalArchiveSemanticTaskService.open(root).get_task(
            PROJECT_A, classified.run_id, duplicate_profile_task.task_id
        )
        evidence = detail.context[0]
        result = InternalArchiveSemanticTaskService.open(root).submit_results(
            project_uuid=PROJECT_A,
            classification_run_id=classified.run_id,
            results=(
                {
                    "task_id": duplicate_profile_task.task_id,
                    "task_fingerprint": duplicate_profile_task.task_fingerprint,
                    "work_belonging": "target",
                    "work_reason": "fixture work reason",
                    "post_kind": "main",
                    "kind_reason": "fixture kind reason",
                    "evidence_refs": [
                        {
                            "parse_run_id": evidence.parse_run_id,
                            "post_ordinal": evidence.post_ordinal,
                        }
                    ],
                    "actor_label": "fixture-agent",
                    "agent_profile": duplicate_profile_task.agent_profile,
                },
            ),
        )[0]
        service.create(
            project_uuid=PROJECT_A,
            classification_run_id=classified.run_id,
            semantic_results=(
                selections[0],
                SemanticResultSelection(
                    duplicate_profile_task.task_id, result.result_id, result.revision
                ),
            ),
        )
    listing = classified.listings[0]
    member = listing.candidates[0]
    with pytest.raises(CurationInputValidationError, match="evidence"):
        service.apply_manual_match_decisions(
            curation_id=run.curation_id,
            expected_revision=0,
            actor_label="human",
            operations=(
                ManualMatchDecisionOperation(
                    listing.article_parse_run_id,
                    listing.article_post_ordinal,
                    member.candidate_ordinal,
                    member.subject_key,
                    "adopt",
                    "wrong source evidence",
                    (CurationEvidenceRef("f" * 64, 999),),
                ),
            ),
        )
    other = candidates[-1]
    with pytest.raises(CurationInputValidationError, match="does not belong"):
        service.apply_manual_match_decisions(
            curation_id=run.curation_id,
            expected_revision=0,
            actor_label="human",
            operations=(
                ManualMatchDecisionOperation(
                    listing.article_parse_run_id,
                    listing.article_post_ordinal,
                    member.candidate_ordinal,
                    other.subject_key,
                    "adopt",
                    "wrong subject for candidate ordinal",
                    (
                        CurationEvidenceRef(
                            listing.article_parse_run_id, listing.article_post_ordinal
                        ),
                    ),
                ),
            ),
        )
    assert len(tasks) == len(classified.posts)


def test_decision_batch_rolls_back_when_a_later_subject_is_out_of_scope(
    tmp_path: Path,
) -> None:
    root, classified, _, selections = _fixture(tmp_path / "workspace")
    service = InternalArchiveCurationService.initialize(root)
    run = service.create(
        project_uuid=PROJECT_A,
        classification_run_id=classified.run_id,
        semantic_results=selections,
    )
    candidates = service.list_candidates(run.curation_id).items
    with pytest.raises(CurationInputValidationError, match="outside this curation"):
        service.store.apply_decisions(
            curation_id=run.curation_id,
            expected_revision=0,
            request_fingerprint="a" * 64,
            actor_label="curator",
            operations=(
                CurationDecisionOperation(
                    candidates[0].subject_key,
                    "adopt",
                    "valid first operation",
                    (_evidence(candidates[0]),),
                ),
                CurationDecisionOperation(
                    "missing-subject",
                    "exclude",
                    "invalid second operation",
                ),
            ),
        )
    after = service.list_candidates(run.curation_id)
    assert after.current_revision == 0
    assert after.counts.undecided == len(classified.posts)
    assert all(item.decision == "undecided" for item in after.items)


def test_snapshot_completeness_includes_c2a_coverage(tmp_path: Path) -> None:
    root, classified, _, _ = _fixture(tmp_path / "workspace")
    classification = InternalArchiveClassificationService.open(root)
    partial = classification.create_classification_run(
        project_uuid=PROJECT_A,
        author_identity_id=classified.author_identity_id,
        matching_run_id=classified.matching_run_id,
        article_coverage="partial",
    )
    service = InternalArchiveCurationService.initialize(root)
    run = service.create(
        project_uuid=PROJECT_A,
        classification_run_id=partial.run_id,
    )
    candidates = service.list_candidates(run.curation_id).items
    service.apply_decisions(
        curation_id=run.curation_id,
        expected_revision=0,
        actor_label="curator",
        operations=tuple(
            CurationDecisionOperation(
                item.subject_key,
                "adopt",
                "explicitly reviewed partial source",
                (_evidence(item),),
            )
            for item in candidates
        ),
    )
    snapshot = service.create_snapshot(
        curation_id=run.curation_id,
        expected_revision=1,
        ordered_subject_keys=tuple(item.subject_key for item in candidates),
    )
    assert snapshot.counts.adopt == len(candidates)
    assert snapshot.article_coverage == "partial"
    assert snapshot.complete is False
