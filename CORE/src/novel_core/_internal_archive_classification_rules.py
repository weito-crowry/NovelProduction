"""Deterministic author and listing classification over matching snapshots."""

from __future__ import annotations

from collections import defaultdict
from typing import Final

from novel_core._internal_archive_classification_matching import (
    _build_subjects,
    _identity_observation_rank,
    _observation_conflicts,
    _Subject,
)
from novel_core._internal_archive_classification_models import (
    AuthorIdentityRecord,
    ClassificationObservationRef,
    ClassificationPlan,
    ClassificationPostSnapshot,
    ListingCandidateRef,
    ListingOccurrenceSnapshot,
    MatchCandidateSnapshot,
    MatchPlan,
    MatchRunStatus,
)
from novel_core._internal_archive_post_parse_models import PostParseRunResult

CLASSIFICATION_RULES_VERSION: Final = "c2a-author-listing-1"


def build_classification_plan(
    *,
    thread_parses: tuple[PostParseRunResult, ...],
    article_parses: tuple[PostParseRunResult, ...],
    matching: MatchPlan,
    identity: AuthorIdentityRecord,
    article_coverage: str,
) -> ClassificationPlan:
    subjects = _build_subjects(thread_parses)
    subject_by_key = {item.subject_key: item for item in subjects}
    actor_values: dict[
        str, tuple[str, str, str | None, tuple[ClassificationObservationRef, ...]]
    ] = {}
    for subject in subjects:
        conflicts = _observation_conflicts(subject.observations)
        selected = max(subject.observations, key=_identity_observation_rank)
        if conflicts:
            actor_status = "unknown"
            actor_reason = "conflicting_observations"
            hold_reason: str | None = "conflicting_observations"
        else:
            trips = {
                item.post.trip
                for item in subject.observations
                if item.post.trip not in (None, "")
            }
            if len(trips) > 1:
                actor_status = "unknown"
                actor_reason = "conflicting_observations"
                hold_reason = "conflicting_observations"
            elif trips:
                trip = next(iter(trips))
                if trip in identity.trip_aliases:
                    actor_status = "target_author"
                    actor_reason = "exact_trip_alias_match"
                else:
                    actor_status = "other_author"
                    actor_reason = "exact_trip_not_in_identity"
                hold_reason = None
            elif _has_cap_alias(subject, identity):
                actor_status = "target_author"
                actor_reason = "exact_scoped_cap_alias_match"
                hold_reason = None
            else:
                actor_status = "unknown"
                actor_reason = "trip_missing_uid_not_used"
                hold_reason = None
        refs = tuple(
            ClassificationObservationRef(
                item.parse_run_id,
                item.post.ordinal,
                (
                    "selected"
                    if item is selected
                    else "conflicting"
                    if conflicts
                    else "alternate"
                ),
                (
                    "best_available_observation"
                    if item is selected
                    else "observation_fields_conflict:" + ",".join(conflicts)
                    if conflicts
                    else "same_thread_and_number_observation"
                ),
            )
            for item in sorted(
                subject.observations,
                key=lambda value: (value.parse_run_id, value.post.ordinal),
            )
        )
        actor_values[subject.subject_key] = (
            actor_status,
            actor_reason,
            hold_reason,
            refs,
        )

    linked: dict[str, list[ListingOccurrenceSnapshot]] = defaultdict(list)
    uncertain: set[str] = set()
    listings: list[ListingOccurrenceSnapshot] = []
    held_count = 0
    for item in matching.items:
        matched_candidates = [
            candidate
            for candidate in item.candidates
            if candidate.mechanical_status == "matched"
        ]
        chosen: MatchCandidateSnapshot | None = None
        subject_key: str | None = None
        reason: str
        resolution: str
        if len(matched_candidates) > 1:
            resolution, reason = "held", "multiple_matched_candidates"
        elif len(matched_candidates) == 1:
            chosen = matched_candidates[0]
            subject = subject_by_key[chosen.subject_key]
            _, _, hold_reason, _ = actor_values[subject.subject_key]
            if subject.original_number is None:
                resolution, reason = "held", "stable_post_id_missing"
            elif hold_reason is not None:
                resolution, reason = "held", "conflicting_observations"
            elif _candidate_has_conflict(chosen):
                resolution, reason = "held", "evidence_conflict"
            else:
                resolution, reason = "linked", "unique_clean_matched_candidate"
                subject_key = subject.subject_key
        elif any(
            candidate.mechanical_status == "ambiguous" for candidate in item.candidates
        ):
            resolution, reason = "held", "ambiguous_candidates"
        elif any(
            candidate.mechanical_status == "conflict" for candidate in item.candidates
        ):
            resolution, reason = "held", "conflicting_candidates"
        else:
            resolution, reason = "held", "unmatched"

        candidate_refs = tuple(
            ListingCandidateRef(
                candidate.candidate_ordinal,
                candidate.subject_key,
                candidate.mechanical_status,
            )
            for candidate in item.candidates
        )
        listing = ListingOccurrenceSnapshot(
            item.article_parse_run_id,
            item.article_post_ordinal,
            resolution,  # type: ignore[arg-type]
            reason,
            subject_key,
            None if subject_key is None or chosen is None else chosen.candidate_ordinal,
            candidate_refs,
        )
        listings.append(listing)
        if subject_key is not None:
            linked[subject_key].append(listing)
        else:
            held_count += 1
            uncertain.update(candidate.subject_key for candidate in item.candidates)

    article_complete = article_coverage == "complete" and all(
        item.record.parser_status == "succeeded" for item in article_parses
    )
    posts: list[ClassificationPostSnapshot] = []
    for subject in subjects:
        actor_status, actor_reason, hold_reason, refs = actor_values[
            subject.subject_key
        ]
        if linked.get(subject.subject_key):
            listing_status = "listed"
            listing_reason = "unique_clean_match"
        elif subject.subject_key in uncertain:
            listing_status = "unknown"
            listing_reason = "listing_candidate_unresolved"
        elif article_complete:
            listing_status = "not_listed"
            listing_reason = "complete_article_coverage_no_link"
        else:
            listing_status = "unknown"
            listing_reason = (
                "article_parse_incomplete"
                if article_coverage == "complete"
                else "article_coverage_incomplete"
            )
        selected = max(subject.observations, key=_identity_observation_rank)
        posts.append(
            ClassificationPostSnapshot(
                subject.subject_key,
                subject.thread_identity,
                subject.original_number,
                selected.parse_run_id,
                selected.post.ordinal,
                actor_status,  # type: ignore[arg-type]
                actor_reason,
                listing_status,  # type: ignore[arg-type]
                listing_reason,
                "unknown",
                "unknown",
                "pending",
                hold_reason,
                refs,
            )
        )
    status: MatchRunStatus = (
        "partial"
        if article_coverage != "complete"
        or any(
            item.record.parser_status != "succeeded"
            for item in (*thread_parses, *article_parses)
        )
        or matching.status != "succeeded"
        or held_count > 0
        or any(post.hold_reason is not None for post in posts)
        else "succeeded"
    )
    actor_counts = {
        name: sum(post.actor_status == name for post in posts)
        for name in ("target_author", "other_author", "unknown")
    }
    listing_counts = {
        name: sum(post.listing_status == name for post in posts)
        for name in ("listed", "not_listed", "unknown")
    }
    linked_count = sum(len(value) for value in linked.values())
    summary: dict[str, object] = {
        "original_post_count": len(posts),
        "original_observation_count": sum(len(item.observations) for item in subjects),
        "target_author_count": actor_counts["target_author"],
        "other_author_count": actor_counts["other_author"],
        "unknown_author_count": actor_counts["unknown"],
        "listed_original_post_count": listing_counts["listed"],
        "not_listed_original_post_count": listing_counts["not_listed"],
        "unknown_listing_post_count": listing_counts["unknown"],
        "target_author_not_listed_count": sum(
            post.actor_status == "target_author" and post.listing_status == "not_listed"
            for post in posts
        ),
        "listing_occurrence_count": linked_count,
        "duplicate_listing_occurrence_count": linked_count - len(linked),
        "held_listing_count": held_count,
        "article_parse_count": len(article_parses),
        "thread_parse_count": len(thread_parses),
        "article_coverage": article_coverage,
        "held_conflicting_observation_post_count": sum(
            post.hold_reason == "conflicting_observations" for post in posts
        ),
    }
    return ClassificationPlan(status, summary, tuple(posts), tuple(listings))


def _has_cap_alias(subject: _Subject, identity: AuthorIdentityRecord) -> bool:
    if subject.thread_identity is None:
        return False
    provider, board_key, _ = subject.thread_identity
    return any(
        provider == alias.provider
        and board_key == alias.board_key
        and any(item.post.name == alias.exact_name for item in subject.observations)
        for alias in identity.cap_aliases
    )


def _candidate_has_conflict(candidate: MatchCandidateSnapshot) -> bool:
    if candidate.evidence.get("conflicts"):
        return True
    return any(item.evidence.get("conflicts") for item in candidate.observations)
