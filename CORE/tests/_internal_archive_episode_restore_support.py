"""Fixture builders for C3 episode restore tests."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from _internal_archive_classification_support import (
    PROJECT_A,
    create_identity,
    create_service,
    post,
    save_article,
    save_thread,
)

from novel_core._internal_archive_classification_models import ClassificationRunRecord
from novel_core._internal_archive_curation_models import (
    CurationDecisionOperation,
    CurationEvidenceRef,
    CurationSnapshot,
    ManualMatchDecisionOperation,
)
from novel_core._internal_archive_episode_restore_models import (
    EpisodeArticleSelection,
    EpisodeDefinition,
    EpisodeItemSelection,
    EpisodeRestorePlan,
)
from novel_core.internal_archive_curation import InternalArchiveCurationService
from novel_core.internal_archive_parsing.models import PostObservation
from novel_core.internal_archive_semantic_tasks import (
    InternalArchiveSemanticTaskService,
)


@dataclass(frozen=True, slots=True)
class EpisodeRestoreFixture:
    root: Path
    project_uuid: str
    classification: ClassificationRunRecord
    curation: InternalArchiveCurationService
    curation_id: str
    snapshot: CurationSnapshot


def create_restore_fixture(
    root: Path,
    *,
    posts: tuple[PostObservation, ...] | None = None,
    article_posts: tuple[PostObservation, ...] | None = None,
    duplicate_thread_observations: bool = False,
    thread_status: str = "succeeded",
    article_coverage: str = "complete",
    adopt_count: int | None = None,
    hold_count: int = 0,
    project_uuid: str = PROJECT_A,
) -> EpisodeRestoreFixture:
    classification_service, source_store, parse_store = create_service(root)
    selected_posts = posts or (
        post(1, 101, "  first body\t\n　end  ", trip="◆target"),
        post(2, 102, "second body", trip="◆target"),
        post(3, 103, "third body", trip="◆target"),
    )
    thread_run_ids = [
        save_thread(
            source_store,
            parse_store,
            f"restore-thread-{project_uuid[-1]}-{index}",
            selected_posts,
            thread_key=f"restore-thread-{project_uuid[-1]}",
            project_uuid=project_uuid,
            status=thread_status,
        )
        for index in range(2 if duplicate_thread_observations else 1)
    ]
    if article_posts is None:
        first = selected_posts[0]
        article_posts = (
            post(
                1,
                first.original_number,
                first.body,
                trip=first.trip,
                name=first.name,
                body_state=first.body_state,
            ),
        )
    article_run_id = save_article(
        source_store,
        parse_store,
        f"restore-article-{project_uuid[-1]}",
        article_posts,
        project_uuid=project_uuid,
    )
    identity = create_identity(classification_service, project_uuid=project_uuid)
    matching = classification_service.create_match_run(
        project_uuid=project_uuid,
        thread_parse_run_ids=tuple(thread_run_ids),
        article_parse_run_ids=(article_run_id,),
    )
    classified = classification_service.create_classification_run(
        project_uuid=project_uuid,
        author_identity_id=identity.identity_id,
        matching_run_id=matching.run_id,
        article_coverage=article_coverage,  # type: ignore[arg-type]
    )
    InternalArchiveSemanticTaskService.initialize(root)
    curation = InternalArchiveCurationService.initialize(root)
    curation_run = curation.create(
        project_uuid=project_uuid,
        classification_run_id=classified.run_id,
    )
    adopt_total = len(classified.posts) if adopt_count is None else adopt_count
    candidates = curation.list_candidates(curation_run.curation_id, limit=100, offset=0)
    adopt_operations = tuple(
        CurationDecisionOperation(
            candidate.subject_key,
            "adopt",
            f"fixture adoption {index + 1}",
            (candidate.observations[0],),
        )
        for index, candidate in enumerate(candidates.items[:adopt_total])
    )
    hold_operations = tuple(
        CurationDecisionOperation(
            candidate.subject_key,
            "hold",
            f"fixture hold {index + 1}",
            (candidate.observations[0],),
        )
        for index, candidate in enumerate(
            candidates.items[adopt_total : adopt_total + hold_count]
        )
    )
    operations = (*adopt_operations, *hold_operations)
    decision_revision = 0
    if operations:
        decision_revision = curation.apply_decisions(
            curation_id=curation_run.curation_id,
            expected_revision=0,
            actor_label="human",
            operations=operations,
        ).revision
    adopted_subjects = tuple(
        item.subject_key for item in candidates.items[:adopt_total]
    )
    snapshot = curation.create_snapshot(
        curation_id=curation_run.curation_id,
        expected_revision=decision_revision,
        ordered_subject_keys=adopted_subjects,
    )
    return EpisodeRestoreFixture(
        root,
        project_uuid,
        classified,
        curation,
        curation_run.curation_id,
        snapshot,
    )


def apply_manual_decision(
    fixture: EpisodeRestoreFixture,
    decision: str,
    *,
    expected_revision: int,
) -> int:
    listing = fixture.classification.listings[0]
    candidate = listing.candidates[0]
    listing_ref = CurationEvidenceRef(
        listing.article_parse_run_id, listing.article_post_ordinal
    )
    receipt = fixture.curation.apply_manual_match_decisions(
        curation_id=fixture.curation_id,
        expected_revision=expected_revision,
        actor_label="human",
        operations=(
            ManualMatchDecisionOperation(
                listing.article_parse_run_id,
                listing.article_post_ordinal,
                candidate.candidate_ordinal,
                candidate.subject_key,
                decision,  # type: ignore[arg-type]
                f"fixture manual {decision}",
                (listing_ref,),
            ),
        ),
    )
    return receipt.revision


def plan_for(
    fixture: EpisodeRestoreFixture,
    *,
    groups: tuple[tuple[str, ...], ...] | None = None,
    manual_match_revision: int = 0,
    article_refs: tuple[tuple[EpisodeArticleSelection, ...], ...] | None = None,
    item_overrides: dict[str, dict[str, object]] | None = None,
    titles: tuple[str | None, ...] | None = None,
    order_states: tuple[str, ...] | None = None,
) -> EpisodeRestorePlan:
    snapshot = fixture.snapshot
    subject_keys = tuple(item.subject_key for item in snapshot.items)
    selected_groups = groups or (subject_keys,)
    selected_refs = article_refs or tuple(() for _ in selected_groups)
    selected_titles = titles or tuple(
        f"episode {index + 1}" for index in range(len(selected_groups))
    )
    selected_order_states = order_states or tuple("confirmed" for _ in selected_groups)
    if not (
        len(selected_groups)
        == len(selected_refs)
        == len(selected_titles)
        == len(selected_order_states)
    ):
        raise ValueError("plan fixture episode values must have matching lengths")
    episodes = tuple(
        EpisodeDefinition(
            episode_key=f"episode-{index + 1}",
            episode_order=index + 1
            if selected_order_states[index] != "unknown"
            else None,
            order_state=selected_order_states[index],  # type: ignore[arg-type]
            title=selected_titles[index],
            title_state=(
                "specified" if selected_titles[index] is not None else "undecided"
            ),
            subject_keys=group,
            article_refs=selected_refs[index],
        )
        for index, group in enumerate(selected_groups)
    )
    overrides = item_overrides or {}
    selections: list[EpisodeItemSelection] = []
    for item in snapshot.items:
        choice = overrides.get(item.subject_key, {})
        selected_observation = choice.get("observation", item.observations[0])
        selections.append(
            EpisodeItemSelection(
                subject_key=item.subject_key,
                observation=selected_observation,  # type: ignore[arg-type]
                role=choice.get("role", "main"),  # type: ignore[arg-type]
                section=choice.get("section", "main"),  # type: ignore[arg-type]
                body_inclusion=choice.get("body_inclusion", "included"),  # type: ignore[arg-type]
                reason=choice.get("reason", "explicit fixture choice"),  # type: ignore[arg-type]
            )
        )
    return EpisodeRestorePlan(
        project_uuid=fixture.project_uuid,
        curation_id=fixture.curation_id,
        snapshot_id=snapshot.snapshot_id,
        manual_match_revision=manual_match_revision,
        episodes=episodes,
        items=tuple(selections),
    )


def with_body_state(
    value: PostObservation,
    state: str,
) -> PostObservation:
    return replace(
        value,
        deleted=state == "deleted",
        body_missing=state == "missing",
        body_state=state,  # type: ignore[arg-type]
    )
