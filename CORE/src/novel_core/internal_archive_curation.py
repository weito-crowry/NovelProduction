"""Persist explicit curation decisions over immutable C2-A and C2-B inputs."""

from __future__ import annotations

from pathlib import Path
from typing import cast

from novel_core._internal_archive_classification_models import ClassificationRunRecord
from novel_core._internal_archive_curation_helpers import (
    candidate_seed,
    decision_identity,
    manual_identity,
    normalize_decisions,
    normalize_manual_decisions,
    positive_int,
    required_text,
    revision,
    sha256_json,
    validate_page,
)
from novel_core._internal_archive_curation_helpers import (
    curation_id as _curation_id,
)
from novel_core._internal_archive_curation_helpers import (
    project_uuid as _project_uuid,
)
from novel_core._internal_archive_curation_helpers import (
    run_id as _run_id,
)
from novel_core._internal_archive_curation_inputs import CurationInputReader
from novel_core._internal_archive_curation_models import (
    MAX_CURATION_ACTOR_CHARS,
    MAX_CURATION_PAGE_SIZE,
    CurationDecisionOperation,
    CurationDecisionReceipt,
    CurationEvidenceRef,
    CurationInputValidationError,
    CurationListingSeed,
    CurationMatchCandidateSeed,
    CurationPage,
    CurationRunReceipt,
    CurationSnapshot,
    ManualMatchDecisionOperation,
    ManualMatchDecisionRecord,
    ManualMatchReceipt,
    ManualMatchResolution,
    SemanticResultSelection,
)
from novel_core._internal_archive_semantic_models import (
    MAX_SEMANTIC_PAGE_SIZE,
    SemanticResult,
)
from novel_core.internal_archive_curation_store import InternalArchiveCurationStore


class InternalArchiveCurationService:
    """Manage immutable decisions, separate manual matching, and frozen snapshots."""

    def __init__(
        self, reader: CurationInputReader, store: InternalArchiveCurationStore
    ) -> None:
        if reader.workspace_id != store.workspace_id:
            raise CurationInputValidationError(
                "upstream and curation stores must share a workspace"
            )
        self.reader = reader
        self.store = store

    @classmethod
    def initialize(cls, workspace_root: Path) -> InternalArchiveCurationService:
        reader = CurationInputReader.open(workspace_root)
        store = InternalArchiveCurationStore.initialize(
            reader.root, reader.workspace_id
        )
        return cls(reader, store)

    @classmethod
    def open(cls, workspace_root: Path) -> InternalArchiveCurationService:
        reader = CurationInputReader.open(workspace_root)
        store = InternalArchiveCurationStore.open(reader.root, reader.workspace_id)
        return cls(reader, store)

    def create(
        self,
        *,
        project_uuid: str,
        classification_run_id: str,
        semantic_results: tuple[SemanticResultSelection, ...] = (),
    ) -> CurationRunReceipt:
        project = _project_uuid(project_uuid)
        run_id = _run_id(classification_run_id)
        classification = self.reader.get_classification_run(project, run_id)
        selected_results = self._load_selected_results(
            project, run_id, classification, semantic_results
        )
        result_by_subject = {item.subject_key: item for item in selected_results}
        posts_by_subject = {item.subject_key: item for item in classification.posts}
        seeds = tuple(
            candidate_seed(posts_by_subject[key], result_by_subject.get(key))
            for key in sorted(posts_by_subject)
        )
        listings = tuple(
            CurationListingSeed(
                listing.article_parse_run_id,
                listing.article_post_ordinal,
                listing.resolution,
                listing.reason,
                listing.subject_key,
                tuple(
                    CurationMatchCandidateSeed(
                        listing.article_parse_run_id,
                        listing.article_post_ordinal,
                        candidate.candidate_ordinal,
                        candidate.subject_key,
                        candidate.mechanical_status,
                    )
                    for candidate in listing.candidates
                ),
            )
            for listing in classification.listings
        )
        input_fingerprint = sha256_json(
            {
                "workspace_id": self.reader.workspace_id,
                "project_uuid": project,
                "classification_run_id": run_id,
                "semantic_results": [
                    {
                        "subject_key": item.subject_key,
                        "task_id": item.task_id,
                        "result_id": item.result_id,
                        "revision": item.revision,
                        "result_fingerprint": item.result_fingerprint,
                    }
                    for item in sorted(
                        selected_results, key=lambda value: value.subject_key
                    )
                ],
            }
        )
        return self.store.create_run(
            curation_id=input_fingerprint,
            project_uuid=project,
            classification_run_id=run_id,
            classification_status=classification.status,
            article_coverage=classification.article_coverage,
            input_fingerprint=input_fingerprint,
            candidates=seeds,
            listings=listings,
        )

    def list_candidates(
        self,
        curation_id: str,
        *,
        limit: int = MAX_CURATION_PAGE_SIZE,
        offset: int = 0,
    ) -> CurationPage:
        _curation_id(curation_id)
        validate_page(limit, offset)
        return self.store.list_candidates(curation_id, limit=limit, offset=offset)

    def apply_decisions(
        self,
        *,
        curation_id: str,
        expected_revision: int,
        actor_label: str,
        operations: tuple[CurationDecisionOperation, ...],
    ) -> CurationDecisionReceipt:
        curation = _curation_id(curation_id)
        revision(expected_revision)
        actor = required_text(actor_label, "actor_label", MAX_CURATION_ACTOR_CHARS)
        normalized = normalize_decisions(operations)
        for operation in normalized:
            candidate = self.store.get_candidate(curation, operation.subject_key)
            allowed_refs = set(candidate.observations) | set(
                candidate.semantic_evidence_refs
            )
            if any(item not in allowed_refs for item in operation.evidence_refs):
                raise CurationInputValidationError(
                    "curation evidence must belong to the selected subject or result"
                )
            if operation.decision == "adopt" and not operation.evidence_refs:
                raise CurationInputValidationError(
                    "adopting a candidate requires at least one C1 evidence reference"
                )
        request_fingerprint = sha256_json(
            {
                "curation_id": curation,
                "expected_revision": expected_revision,
                "actor_label": actor,
                "operations": [decision_identity(item) for item in normalized],
            }
        )
        return self.store.apply_decisions(
            curation_id=curation,
            expected_revision=expected_revision,
            request_fingerprint=request_fingerprint,
            actor_label=actor,
            operations=normalized,
        )

    def apply_manual_match_decisions(
        self,
        *,
        curation_id: str,
        expected_revision: int,
        actor_label: str,
        operations: tuple[ManualMatchDecisionOperation, ...],
    ) -> ManualMatchReceipt:
        curation = _curation_id(curation_id)
        revision(expected_revision)
        actor = required_text(actor_label, "actor_label", MAX_CURATION_ACTOR_CHARS)
        if actor not in {"agent", "human"}:
            raise CurationInputValidationError(
                "manual match actor must be agent or human"
            )
        normalized = normalize_manual_decisions(operations)
        for operation in normalized:
            candidate = self.store.get_candidate(curation, operation.subject_key)
            allowed_refs = set(candidate.observations)
            allowed_refs.add(
                CurationEvidenceRef(
                    operation.article_parse_run_id, operation.article_post_ordinal
                )
            )
            if any(item not in allowed_refs for item in operation.evidence_refs):
                raise CurationInputValidationError(
                    "manual match evidence must belong to this listing or candidate"
                )
        request_fingerprint = sha256_json(
            {
                "curation_id": curation,
                "expected_revision": expected_revision,
                "actor_label": actor,
                "operations": [manual_identity(item) for item in normalized],
            }
        )
        return self.store.apply_manual_decisions(
            curation_id=curation,
            expected_revision=expected_revision,
            request_fingerprint=request_fingerprint,
            actor_label=actor,
            operations=normalized,
        )

    def manual_match_resolution(
        self,
        curation_id: str,
        article_parse_run_id: str,
        article_post_ordinal: int,
        *,
        manual_revision: int | None = None,
    ) -> ManualMatchResolution:
        curation = _curation_id(curation_id)
        _run_id(article_parse_run_id)
        positive_int(article_post_ordinal, "article post ordinal")
        if manual_revision is not None:
            revision(manual_revision)
        return self.store.resolve_manual_match(
            curation,
            article_parse_run_id,
            article_post_ordinal,
            manual_revision=manual_revision,
        )

    def manual_match_history(
        self,
        curation_id: str,
        article_parse_run_id: str,
        article_post_ordinal: int,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[ManualMatchDecisionRecord, ...]:
        curation = _curation_id(curation_id)
        _run_id(article_parse_run_id)
        positive_int(article_post_ordinal, "article post ordinal")
        validate_page(limit, offset)
        return self.store.list_manual_decisions(
            curation,
            article_parse_run_id,
            article_post_ordinal,
            limit=limit,
            offset=offset,
        )

    def create_snapshot(
        self,
        *,
        curation_id: str,
        expected_revision: int,
        ordered_subject_keys: tuple[str, ...],
    ) -> CurationSnapshot:
        curation = _curation_id(curation_id)
        revision(expected_revision)
        if not isinstance(ordered_subject_keys, tuple) or any(
            not isinstance(item, str) or not item for item in ordered_subject_keys
        ):
            raise CurationInputValidationError(
                "ordered_subject_keys must be a tuple of non-empty subject keys"
            )
        fingerprint = sha256_json(
            {
                "curation_id": curation,
                "expected_revision": expected_revision,
                "ordered_subject_keys": ordered_subject_keys,
            }
        )
        return self.store.create_snapshot(
            curation_id=curation,
            expected_revision=expected_revision,
            fingerprint=fingerprint,
            ordered_subject_keys=ordered_subject_keys,
        )

    def get_snapshot(self, snapshot_id: int) -> CurationSnapshot:
        positive_int(snapshot_id, "snapshot ID")
        return self.store.get_snapshot(snapshot_id)

    def _load_selected_results(
        self,
        project_uuid: str,
        classification_run_id: str,
        classification: ClassificationRunRecord,
        selections: tuple[SemanticResultSelection, ...],
    ) -> tuple[SemanticResult, ...]:
        if not isinstance(selections, tuple):
            raise CurationInputValidationError("semantic_results must be a tuple")
        posts_by_subject = {item.subject_key: item for item in classification.posts}
        selected: list[SemanticResult] = []
        selected_subjects: set[str] = set()
        selected_tasks: set[int] = set()
        for selection in selections:
            if not isinstance(selection, SemanticResultSelection):
                raise CurationInputValidationError(
                    "semantic_results must use SemanticResultSelection values"
                )
            positive_int(selection.task_id, "semantic task ID")
            positive_int(selection.result_id, "semantic result ID")
            positive_int(selection.revision, "semantic result revision")
            if selection.task_id in selected_tasks:
                raise CurationInputValidationError(
                    "semantic task references must be unique"
                )
            task_row, task_context = self.reader.semantic_store.get_task(
                selection.task_id
            )
            if (
                str(task_row["project_uuid"]) != project_uuid
                or str(task_row["classification_run_id"]) != classification_run_id
                or str(task_row["workspace_id"]) != self.reader.workspace_id
            ):
                raise CurationInputValidationError(
                    "semantic task belongs to another project, run, or workspace"
                )
            total, page = self.reader.semantic_store.list_results(
                project_uuid,
                classification_run_id,
                task_id=selection.task_id,
                limit=MAX_SEMANTIC_PAGE_SIZE,
                offset=0,
            )
            results = list(page)
            while len(results) < total:
                _, next_page = self.reader.semantic_store.list_results(
                    project_uuid,
                    classification_run_id,
                    task_id=selection.task_id,
                    limit=MAX_SEMANTIC_PAGE_SIZE,
                    offset=len(results),
                )
                if not next_page:
                    break
                results.extend(next_page)
            match = next(
                (
                    item
                    for item in results
                    if item.result_id == selection.result_id
                    and item.revision == selection.revision
                    and item.task_id == selection.task_id
                ),
                None,
            )
            if match is None or match.task_fingerprint != str(
                task_row["task_fingerprint"]
            ):
                raise CurationInputValidationError(
                    "selected C2-B result ID and revision do not match the task"
                )
            if match.subject_key not in posts_by_subject:
                raise CurationInputValidationError(
                    "semantic result subject is outside the selected C2-A run"
                )
            if match.subject_key in selected_subjects:
                raise CurationInputValidationError(
                    "select at most one C2-B result revision per subject"
                )
            context_refs = {
                (str(item["parse_run_id"]), cast(int, item["post_ordinal"]))
                for item in task_context
            }
            if any(
                (str(item["parse_run_id"]), cast(int, item["post_ordinal"]))
                not in context_refs
                for item in match.evidence_refs
            ):
                raise CurationInputValidationError(
                    "selected C2-B evidence is outside its task context"
                )
            selected_tasks.add(selection.task_id)
            selected_subjects.add(match.subject_key)
            selected.append(match)
        return tuple(selected)
