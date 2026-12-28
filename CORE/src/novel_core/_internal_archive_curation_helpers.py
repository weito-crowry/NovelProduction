"""Validation, proposal, and fingerprint helpers for C3."""

from __future__ import annotations

import hashlib
import json
import re
from typing import cast
from uuid import UUID

from novel_core._internal_archive_classification_models import (
    ClassificationPostSnapshot,
)
from novel_core._internal_archive_curation_models import (
    MAX_CURATION_DECISIONS_PER_BATCH,
    MAX_CURATION_EVIDENCE_REFS,
    MAX_CURATION_PAGE_SIZE,
    MAX_CURATION_REASON_CHARS,
    CurationCandidateSeed,
    CurationDecisionOperation,
    CurationEvidenceRef,
    CurationInputValidationError,
    CurationProposal,
    ManualMatchDecisionOperation,
    SemanticResultSelection,
)
from novel_core._internal_archive_semantic_models import SemanticResult

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_DECISIONS = frozenset({"adopt", "exclude", "hold", "undecided"})
_MANUAL_DECISIONS = frozenset({"adopt", "reject", "hold"})


def candidate_seed(
    selected_post: ClassificationPostSnapshot, result: SemanticResult | None
) -> CurationCandidateSeed:
    observations = tuple(
        CurationEvidenceRef(item.parse_run_id, item.post_ordinal)
        for item in selected_post.observations
    )
    semantic_evidence = (
        ()
        if result is None
        else tuple(
            CurationEvidenceRef(
                str(item["parse_run_id"]), cast(int, item["post_ordinal"])
            )
            for item in result.evidence_refs
        )
    )
    proposal, proposal_reason = _proposal(selected_post, result)
    return CurationCandidateSeed(
        selected_post.subject_key,
        selected_post.actor_status,
        selected_post.actor_reason,
        selected_post.listing_status,
        selected_post.listing_reason,
        proposal,
        proposal_reason,
        None if result is None else result.work_belonging,
        None if result is None else result.post_kind,
        None if result is None else result.task_id,
        None if result is None else result.result_id,
        None if result is None else result.revision,
        None if result is None else result.result_fingerprint,
        None if result is None else result.work_reason,
        None if result is None else result.kind_reason,
        None if result is None else result.hold_reason,
        semantic_evidence,
        observations,
    )


def _proposal(
    selected_post: ClassificationPostSnapshot, result: SemanticResult | None
) -> tuple[CurationProposal, str]:
    if selected_post.actor_status == "other_author":
        return (
            "exclude",
            "C2-A classified the actor as other_author; review remains explicit.",
        )
    if result is not None and result.work_belonging in {"other_work", "unrelated"}:
        return "exclude", f"C2-B proposed {result.work_belonging}: {result.work_reason}"
    if (
        selected_post.hold_reason is not None
        or selected_post.actor_status == "unknown"
        or (result is not None and result.hold_reason is not None)
    ):
        reason = selected_post.hold_reason or (
            "C2-A actor classification is unknown"
            if selected_post.actor_status == "unknown"
            else "C2-B supplied a hold reason"
        )
        if result is not None and result.hold_reason is not None:
            reason = result.hold_reason
        return "hold", reason
    if result is None:
        return "undecided", "No C2-B result revision was selected."
    if (
        result.work_belonging == "target"
        and selected_post.actor_status == "target_author"
    ):
        return "adopt", f"C2-B proposed target work: {result.work_reason}"
    if result.work_belonging == "unknown":
        return "hold", f"C2-B work belonging is unknown: {result.work_reason}"
    return (
        "undecided",
        "The available classification evidence does not propose a decision.",
    )


def normalize_decisions(
    operations: tuple[CurationDecisionOperation, ...],
) -> tuple[CurationDecisionOperation, ...]:
    if (
        not isinstance(operations, tuple)
        or not 1 <= len(operations) <= MAX_CURATION_DECISIONS_PER_BATCH
    ):
        raise CurationInputValidationError(
            f"decision batch requires 1-{MAX_CURATION_DECISIONS_PER_BATCH} operations"
        )
    normalized: list[CurationDecisionOperation] = []
    seen: set[str] = set()
    for operation in operations:
        if not isinstance(operation, CurationDecisionOperation):
            raise CurationInputValidationError("decision operation has an invalid type")
        if not operation.subject_key or operation.subject_key in seen:
            raise CurationInputValidationError(
                "decision subject keys must be non-empty and unique in a batch"
            )
        seen.add(operation.subject_key)
        if operation.decision not in _DECISIONS:
            raise CurationInputValidationError("unsupported curation decision")
        reason = required_text(operation.reason, "reason", MAX_CURATION_REASON_CHARS)
        evidence = normalize_evidence_refs(operation.evidence_refs)
        normalized.append(
            CurationDecisionOperation(
                operation.subject_key, operation.decision, reason, evidence
            )
        )
    return tuple(normalized)


def normalize_manual_decisions(
    operations: tuple[ManualMatchDecisionOperation, ...],
) -> tuple[ManualMatchDecisionOperation, ...]:
    if (
        not isinstance(operations, tuple)
        or not 1 <= len(operations) <= MAX_CURATION_DECISIONS_PER_BATCH
    ):
        raise CurationInputValidationError(
            "manual decision batch requires "
            f"1-{MAX_CURATION_DECISIONS_PER_BATCH} operations"
        )
    normalized: list[ManualMatchDecisionOperation] = []
    seen: set[tuple[str, int, int]] = set()
    for operation in operations:
        if not isinstance(operation, ManualMatchDecisionOperation):
            raise CurationInputValidationError("manual operation has an invalid type")
        run_id(operation.article_parse_run_id)
        positive_int(operation.article_post_ordinal, "article post ordinal")
        positive_int(operation.candidate_ordinal, "candidate ordinal")
        if not operation.subject_key:
            raise CurationInputValidationError("manual candidate subject is required")
        key = (
            operation.article_parse_run_id,
            operation.article_post_ordinal,
            operation.candidate_ordinal,
        )
        if key in seen:
            raise CurationInputValidationError(
                "manual match candidate must be unique in a batch"
            )
        seen.add(key)
        if operation.decision not in _MANUAL_DECISIONS:
            raise CurationInputValidationError("unsupported manual match decision")
        reason = required_text(operation.reason, "reason", MAX_CURATION_REASON_CHARS)
        evidence = normalize_evidence_refs(operation.evidence_refs)
        if not evidence:
            raise CurationInputValidationError(
                "manual match decisions require C1 evidence references"
            )
        normalized.append(
            ManualMatchDecisionOperation(
                operation.article_parse_run_id,
                operation.article_post_ordinal,
                operation.candidate_ordinal,
                operation.subject_key,
                operation.decision,
                reason,
                evidence,
            )
        )
    return tuple(normalized)


def normalize_evidence_refs(
    values: tuple[CurationEvidenceRef, ...],
) -> tuple[CurationEvidenceRef, ...]:
    if not isinstance(values, tuple) or len(values) > MAX_CURATION_EVIDENCE_REFS:
        raise CurationInputValidationError(
            f"evidence_refs must contain at most {MAX_CURATION_EVIDENCE_REFS} values"
        )
    normalized: list[CurationEvidenceRef] = []
    seen: set[tuple[str, int]] = set()
    for item in values:
        if not isinstance(item, CurationEvidenceRef) or not _SHA256.fullmatch(
            item.parse_run_id
        ):
            raise CurationInputValidationError("evidence reference is invalid")
        key = (item.parse_run_id, positive_int(item.post_ordinal, "evidence ordinal"))
        if key in seen:
            raise CurationInputValidationError("evidence references must be unique")
        seen.add(key)
        normalized.append(CurationEvidenceRef(*key))
    return tuple(normalized)


def decision_identity(operation: CurationDecisionOperation) -> dict[str, object]:
    return {
        "subject_key": operation.subject_key,
        "decision": operation.decision,
        "reason": operation.reason,
        "evidence_refs": [evidence_identity(item) for item in operation.evidence_refs],
    }


def manual_identity(operation: ManualMatchDecisionOperation) -> dict[str, object]:
    return {
        "article_parse_run_id": operation.article_parse_run_id,
        "article_post_ordinal": operation.article_post_ordinal,
        "candidate_ordinal": operation.candidate_ordinal,
        "subject_key": operation.subject_key,
        "decision": operation.decision,
        "reason": operation.reason,
        "evidence_refs": [evidence_identity(item) for item in operation.evidence_refs],
    }


def evidence_identity(item: CurationEvidenceRef) -> dict[str, object]:
    return {"parse_run_id": item.parse_run_id, "post_ordinal": item.post_ordinal}


def sha256_json(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def project_uuid(value: str) -> str:
    try:
        normalized = str(UUID(value))
    except (ValueError, AttributeError) as error:
        raise CurationInputValidationError(
            "project_uuid must be a canonical UUID"
        ) from error
    if normalized != value:
        raise CurationInputValidationError(
            "project_uuid must use canonical lowercase form"
        )
    return normalized


def run_id(value: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise CurationInputValidationError("run ID must be a lowercase SHA-256")
    return value


def curation_id(value: str) -> str:
    return run_id(value)


def required_text(value: object, name: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
        raise CurationInputValidationError(
            f"{name} must be non-empty and at most {maximum} characters"
        )
    return value.strip()


def positive_int(value: object, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise CurationInputValidationError(f"{label} must be a positive integer")
    return value


def revision(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise CurationInputValidationError("revision must be a non-negative integer")
    return value


def validate_page(limit: int, offset: int) -> None:
    if (
        not isinstance(limit, int)
        or isinstance(limit, bool)
        or not 1 <= limit <= MAX_CURATION_PAGE_SIZE
    ):
        raise CurationInputValidationError(
            f"limit must be between 1 and {MAX_CURATION_PAGE_SIZE}"
        )
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise CurationInputValidationError("offset must be a non-negative integer")


def selection_identity(value: SemanticResultSelection) -> tuple[int, int, int]:
    return value.task_id, value.result_id, value.revision
