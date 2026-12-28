"""Deterministic article-to-thread candidate matching over C1 parse runs."""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from typing import Final

from novel_core._internal_archive_classification_models import (
    CandidateObservation,
    MatchCandidateSnapshot,
    MatchItemSnapshot,
    MatchPlan,
    MatchRunStatus,
    MatchStatus,
)
from novel_core._internal_archive_post_parse_models import PostParseRunResult
from novel_core.internal_archive_parsing.models import PostObservation

MATCH_RULES_VERSION: Final = "c2a-post-match-1"
_MIN_INFORMATIVE_BODY_CHARS = 24


@dataclass(frozen=True, slots=True)
class _Original:
    parse_run_id: str
    post: PostObservation
    created_at: str
    parse_status: str
    thread_identity: tuple[str, str, str] | None


@dataclass(frozen=True, slots=True)
class _Subject:
    subject_key: str
    thread_identity: tuple[str, str, str] | None
    original_number: int | None
    observations: tuple[_Original, ...]


@dataclass(frozen=True, slots=True)
class _BodyFacts:
    normalized: str | None
    informative: bool


def build_match_plan(
    thread_parses: tuple[PostParseRunResult, ...],
    article_parses: tuple[PostParseRunResult, ...],
) -> MatchPlan:
    subjects = _build_subjects(thread_parses)
    subject_positions = {item.subject_key: index for index, item in enumerate(subjects)}
    number_index: dict[int, set[int]] = defaultdict(set)
    body_index: dict[str, set[int]] = defaultdict(set)
    datetime_trip_index: dict[tuple[str, str], set[int]] = defaultdict(set)
    datetime_uid_index: dict[tuple[str, str], set[int]] = defaultdict(set)
    original_facts: dict[tuple[str, int], _BodyFacts] = {}

    for subject in subjects:
        for original in subject.observations:
            position = subject_positions[subject.subject_key]
            post = original.post
            facts = _body_facts(post.body, post.body_state)
            original_facts[(original.parse_run_id, post.ordinal)] = facts
            if post.original_number is not None:
                number_index[post.original_number].add(position)
            if _body_available(post.body, post.body_state):
                body_index[post.body or ""].add(position)
                if facts.normalized is not None:
                    body_index[facts.normalized].add(position)
            if post.datetime_raw:
                if post.trip:
                    datetime_trip_index[(post.datetime_raw, post.trip)].add(position)
                if post.uid:
                    datetime_uid_index[(post.datetime_raw, post.uid)].add(position)

    items: list[MatchItemSnapshot] = []
    for article_run in article_parses:
        if article_run.page is None:
            continue
        for listed in article_run.page.posts:
            listed_facts = _body_facts(listed.body, listed.body_state)
            candidate_positions: set[int] = set()
            if listed.original_number is not None:
                candidate_positions.update(number_index.get(listed.original_number, ()))
            if _body_available(listed.body, listed.body_state):
                candidate_positions.update(body_index.get(listed.body or "", ()))
                if listed_facts.normalized is not None:
                    candidate_positions.update(
                        body_index.get(listed_facts.normalized, ())
                    )
            if listed.datetime_raw and listed.trip:
                candidate_positions.update(
                    datetime_trip_index.get((listed.datetime_raw, listed.trip), ())
                )
            if listed.datetime_raw and listed.uid:
                candidate_positions.update(
                    datetime_uid_index.get((listed.datetime_raw, listed.uid), ())
                )

            compared: list[
                tuple[_Subject, list[tuple[_Original, dict[str, object]]]]
            ] = []
            for position in sorted(candidate_positions):
                subject = subjects[position]
                rows = [
                    (
                        original,
                        _compare(
                            listed,
                            original,
                            listed_facts,
                            original_facts[
                                (original.parse_run_id, original.post.ordinal)
                            ],
                        ),
                    )
                    for original in subject.observations
                ]
                if any(_has_evidence(evidence) for _, evidence in rows):
                    compared.append((subject, rows))
            items.append(_match_item(article_run.record.run_id, listed, compared))

    parse_partial = any(
        item.record.parser_status != "succeeded"
        for item in (*thread_parses, *article_parses)
    )
    status: MatchRunStatus = (
        "partial"
        if parse_partial or any(item.mechanical_status != "matched" for item in items)
        else "succeeded"
    )
    counts = {
        name: sum(item.mechanical_status == name for item in items)
        for name in ("matched", "ambiguous", "unmatched", "conflict")
    }
    candidate_count = sum(len(item.candidates) for item in items)
    summary: dict[str, object] = {
        "thread_parse_count": len(thread_parses),
        "article_parse_count": len(article_parses),
        "original_post_count": sum(len(item.observations) for item in subjects),
        "article_post_count": len(items),
        "candidate_count": candidate_count,
        **counts,
        "rules_version": MATCH_RULES_VERSION,
    }
    return MatchPlan(status, summary, tuple(items))


def _match_item(
    article_run_id: str,
    listed: PostObservation,
    compared: list[tuple[_Subject, list[tuple[_Original, dict[str, object]]]]],
) -> MatchItemSnapshot:
    item_evidence: dict[str, object] = {
        "listed_number": listed.original_number,
        "listed_body_state": _state(listed),
        "candidate_count": len(compared),
    }
    if not compared:
        return MatchItemSnapshot(
            article_run_id,
            listed.ordinal,
            "unmatched",
            "no_match_candidates",
            item_evidence,
            (),
        )
    qualified = [
        index
        for index, (_, rows) in enumerate(compared)
        if any(_qualifies(evidence) for _, evidence in rows)
    ]
    statuses: list[MatchStatus] = []
    for _, rows in compared:
        has_conflict = any(_has_conflict(evidence) for _, evidence in rows)
        has_clean_qualification = any(
            _qualifies(evidence) and not _has_conflict(evidence) for _, evidence in rows
        )
        statuses.append(
            "conflict" if has_conflict and not has_clean_qualification else "ambiguous"
        )
    if len(qualified) == 1:
        statuses[qualified[0]] = "matched"
    elif len(qualified) > 1:
        for index in qualified:
            statuses[index] = "ambiguous"

    candidates: list[MatchCandidateSnapshot] = []
    for candidate_ordinal, ((subject, rows), status) in enumerate(
        zip(compared, statuses, strict=True), start=1
    ):
        ordered = sorted(
            rows, key=lambda pair: _observation_rank(pair[0], pair[1]), reverse=True
        )
        representative, evidence = ordered[0]
        observation_refs = tuple(
            CandidateObservation(
                original.parse_run_id,
                original.post.ordinal,
                dict(compared_evidence),
            )
            for original, compared_evidence in ordered
        )
        candidate_evidence = {
            **evidence,
            "candidate_count": len(compared),
            "subject_key": subject.subject_key,
            "observation_ids": [
                {
                    "parse_run_id": original.parse_run_id,
                    "post_ordinal": original.post.ordinal,
                }
                for original, _ in ordered
            ],
        }
        candidates.append(
            MatchCandidateSnapshot(
                candidate_ordinal,
                subject.subject_key,
                representative.parse_run_id,
                representative.post.ordinal,
                status,
                candidate_evidence,
                observation_refs,
            )
        )
    item_status: MatchStatus
    if any(item == "matched" for item in statuses):
        item_status = "matched"
        reason = "unique_qualified_candidate"
    elif any(item == "ambiguous" for item in statuses):
        item_status = "ambiguous"
        reason = "ambiguous_candidates"
    elif any(item == "conflict" for item in statuses):
        item_status = "conflict"
        reason = "conflicting_candidates"
    else:
        item_status = "unmatched"
        reason = "no_qualified_candidate"
    return MatchItemSnapshot(
        article_run_id,
        listed.ordinal,
        item_status,
        reason,
        item_evidence,
        tuple(candidates),
    )


def _build_subjects(parses: tuple[PostParseRunResult, ...]) -> tuple[_Subject, ...]:
    originals: list[_Original] = []
    for run in parses:
        if run.page is None:
            continue
        identity = run.page.thread_identity
        thread_identity = (
            None
            if identity is None
            else (identity.provider, identity.board_key, identity.thread_key)
        )
        for post in run.page.posts:
            originals.append(
                _Original(
                    run.record.run_id,
                    post,
                    run.record.created_at,
                    run.record.parser_status,
                    thread_identity,
                )
            )

    counts: dict[tuple[tuple[str, ...], int], dict[str, int]] = defaultdict(
        lambda: defaultdict(int)
    )
    for original in originals:
        if original.post.original_number is not None:
            thread_key = _thread_key(original)
            counts[(thread_key, original.post.original_number)][
                original.parse_run_id
            ] += 1
    duplicated = {
        key
        for key, by_run in counts.items()
        if any(count > 1 for count in by_run.values())
    }

    groups: dict[str, list[_Original]] = {}
    identities: dict[str, tuple[str, str, str] | None] = {}
    numbers: dict[str, int | None] = {}
    for original in originals:
        number = original.post.original_number
        number_key = (_thread_key(original), number) if number is not None else None
        if number_key is not None and number_key not in duplicated:
            subject_key = "post:" + _digest((number_key[0], number))
        else:
            subject_key = f"observation:{original.parse_run_id}:{original.post.ordinal}"
        groups.setdefault(subject_key, []).append(original)
        identities[subject_key] = original.thread_identity
        numbers[subject_key] = number
    return tuple(
        _Subject(
            key,
            identities[key],
            numbers[key],
            tuple(groups[key]),
        )
        for key in groups
    )


def _thread_key(original: _Original) -> tuple[str, ...]:
    identity = original.thread_identity
    if identity is None or not all(identity):
        return ("parse", original.parse_run_id)
    return ("thread", *identity)


def _compare(
    listed: PostObservation,
    original: _Original,
    listed_facts: _BodyFacts,
    original_facts: _BodyFacts,
) -> dict[str, object]:
    post = original.post
    number_match = (
        listed.original_number is not None
        and listed.original_number == post.original_number
    )
    trip_match = _same_nonempty(listed.trip, post.trip)
    uid_match = _same_nonempty(listed.uid, post.uid)
    datetime_match = _same_nonempty(listed.datetime_raw, post.datetime_raw)
    body_available = _body_available(
        listed.body, listed.body_state
    ) and _body_available(post.body, post.body_state)
    body_exact = body_available and listed.body == post.body
    body_normalized = (
        body_available
        and not body_exact
        and listed_facts.normalized == original_facts.normalized
    )
    conflicts: list[str] = []
    if (
        listed.original_number is not None
        and post.original_number is not None
        and listed.original_number != post.original_number
    ):
        conflicts.append("number")
    for label, left, right in (
        ("trip", listed.trip, post.trip),
        ("uid", listed.uid, post.uid),
        ("datetime", listed.datetime_raw, post.datetime_raw),
    ):
        if left not in (None, "") and right not in (None, "") and left != right:
            conflicts.append(label)
    return {
        "listed_ordinal": listed.ordinal,
        "listed_number": listed.original_number,
        "original_ordinal": post.ordinal,
        "original_number": post.original_number,
        "number_match": number_match,
        "trip_match": trip_match,
        "uid_match": uid_match,
        "datetime_match": datetime_match,
        "body_exact": body_exact,
        "body_normalized": body_normalized,
        "body_informative": listed_facts.informative,
        "listed_body_state": _state(listed),
        "original_body_state": _state(post),
        "conflicts": conflicts,
        "thread_identity": original.thread_identity,
    }


def _has_evidence(evidence: dict[str, object]) -> bool:
    if any(
        evidence[key] is True
        for key in ("number_match", "body_exact", "body_normalized")
    ):
        return True
    return evidence["datetime_match"] is True and (
        evidence["trip_match"] is True or evidence["uid_match"] is True
    )


def _has_conflict(evidence: dict[str, object]) -> bool:
    return bool(evidence["conflicts"])


def _qualifies(evidence: dict[str, object]) -> bool:
    if _has_conflict(evidence):
        return False
    body_plus_metadata = (
        evidence["body_exact"] is True
        and evidence["body_informative"] is True
        and any(
            evidence[key] is True
            for key in ("number_match", "trip_match", "uid_match", "datetime_match")
        )
    )
    metadata_pair = (
        evidence["number_match"] is True
        and (evidence["uid_match"] is True or evidence["datetime_match"] is True)
    ) or (evidence["uid_match"] is True and evidence["datetime_match"] is True)
    return body_plus_metadata or metadata_pair


def _observation_rank(
    original: _Original, evidence: dict[str, object]
) -> tuple[int, int, int, str, str, int]:
    evidence_weight = sum(
        evidence[key] is True
        for key in (
            "body_exact",
            "number_match",
            "uid_match",
            "datetime_match",
            "trip_match",
        )
    )
    return (
        int(not _has_conflict(evidence)),
        int(_qualifies(evidence)),
        evidence_weight,
        original.created_at,
        original.parse_run_id,
        original.post.ordinal,
    )


def _identity_observation_rank(
    original: _Original,
) -> tuple[int, int, int, int, str, str, int]:
    post = original.post
    return (
        int(original.parse_status == "succeeded"),
        int(_state(post) in {"present", "empty"}),
        int(bool(post.trip)),
        int(bool(post.uid)),
        original.created_at,
        original.parse_run_id,
        original.post.ordinal,
    )


def _observation_conflicts(observations: tuple[_Original, ...]) -> tuple[str, ...]:
    fields = ("trip", "name", "uid", "datetime_raw", "body_state", "body", "deleted")
    conflicts: list[str] = []
    for field in fields:
        values: set[object] = set()
        for original in observations:
            value = getattr(original.post, field)
            if value in (None, "", "unknown"):
                continue
            if field == "body" and isinstance(value, str):
                value = _normalize_body(value)
            values.add(value)
        if len(values) > 1:
            conflicts.append(field)
    return tuple(conflicts)


def _state(post: PostObservation) -> str:
    if post.body_state is not None:
        return post.body_state
    if post.deleted:
        return "deleted"
    if post.body is None:
        return "missing" if post.body_missing else "unknown"
    return "empty" if post.body == "" else "present"


def _body_available(body: str | None, body_state: str | None) -> bool:
    return (
        body is not None
        and body != ""
        and body_state
        not in {
            "empty",
            "missing",
            "deleted",
        }
    )


def _body_facts(body: str | None, body_state: str | None) -> _BodyFacts:
    if not _body_available(body, body_state):
        return _BodyFacts(None, False)
    selected = body or ""
    return _BodyFacts(
        _normalize_body(selected),
        sum(not character.isspace() for character in selected)
        >= _MIN_INFORMATIVE_BODY_CHARS,
    )


def _normalize_body(body: str) -> str:
    return unicodedata.normalize("NFC", body.replace("\r\n", "\n").replace("\r", "\n"))


def _same_nonempty(left: str | None, right: str | None) -> bool:
    return left is not None and right is not None and left != "" and left == right


def _digest(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
