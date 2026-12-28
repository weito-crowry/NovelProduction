"""Contracts for semantic tasks over immutable internal Archive snapshots."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

SemanticWorkBelonging = Literal["target", "other_work", "unrelated", "unknown"]
SemanticPostKind = Literal[
    "main",
    "title",
    "bonus",
    "correction",
    "setting",
    "notice",
    "chat",
    "reader",
    "unknown",
]
SemanticConfidence = Literal["high", "medium", "low"]
SemanticContextRelation = Literal["before", "target", "after"]

SEMANTIC_SCHEMA_VERSION = 1
SEMANTIC_RUBRIC_VERSION = "i4b-semantic-classification-1"
SEMANTIC_TASK_CONTRACT_VERSION = "i4b-semantic-task-1"
DEFAULT_SEMANTIC_AGENT_PROFILE = "external-agent-v1"
MAX_SEMANTIC_TASKS_PER_BATCH = 20
MAX_SEMANTIC_RESULTS_PER_BATCH = 20
MAX_SEMANTIC_CONTEXT_WINDOW = 5
MAX_SEMANTIC_PAGE_SIZE = 50
MAX_SEMANTIC_BODY_CHARS = 1000
MAX_SEMANTIC_REASON_CHARS = 1000

WORK_BELONGING_VALUES = frozenset({"target", "other_work", "unrelated", "unknown"})
POST_KIND_VALUES = frozenset(
    {
        "main",
        "title",
        "bonus",
        "correction",
        "setting",
        "notice",
        "chat",
        "reader",
        "unknown",
    }
)
CONFIDENCE_VALUES = frozenset({"high", "medium", "low"})


class InternalArchiveSemanticError(RuntimeError):
    """Base error for semantic task and result storage."""


class SemanticInputValidationError(InternalArchiveSemanticError):
    """A selected snapshot, task, or external result violates its contract."""


class SemanticStoreNotInitializedError(InternalArchiveSemanticError):
    """The dedicated semantic task store was not explicitly initialized."""


class SemanticStoreOwnershipError(InternalArchiveSemanticError):
    """A semantic store belongs to another internal workspace."""


class SemanticStoreSchemaError(InternalArchiveSemanticError):
    """The semantic task store has an unsupported or incomplete schema."""


@dataclass(frozen=True, slots=True)
class SemanticContextSnapshot:
    position: int
    relation: SemanticContextRelation
    parse_run_id: str
    post_ordinal: int
    missing: bool
    body_state: str
    body_sha256: str | None
    body_utf8_bytes: int | None
    body_char_count: int | None
    metadata: dict[str, object]


@dataclass(frozen=True, slots=True)
class SemanticTaskDraft:
    project_uuid: str
    classification_run_id: str
    subject_key: str
    task_fingerprint: str
    agent_profile: str
    rubric_version: str
    contract_version: str
    context_window: int
    input: dict[str, object]
    context: tuple[SemanticContextSnapshot, ...]


@dataclass(frozen=True, slots=True)
class SemanticTaskReceipt:
    task_id: int
    project_uuid: str
    classification_run_id: str
    subject_key: str
    task_fingerprint: str
    agent_profile: str
    rubric_version: str
    context_window: int
    latest_result_revision: int | None
    reused: bool


@dataclass(frozen=True, slots=True)
class SemanticContextPage:
    position: int
    relation: SemanticContextRelation
    parse_run_id: str
    post_ordinal: int
    missing: bool
    body_state: str
    body_sha256: str | None
    body_utf8_bytes: int | None
    body_char_count: int | None
    metadata: dict[str, object]
    body: str
    body_offset: int
    next_body_offset: int | None


@dataclass(frozen=True, slots=True)
class SemanticTaskDetail:
    task_id: int
    project_uuid: str
    classification_run_id: str
    subject_key: str
    task_fingerprint: str
    agent_profile: str
    rubric_version: str
    contract_version: str
    context_window: int
    input: dict[str, object]
    context: tuple[SemanticContextPage, ...]
    latest_result_revision: int | None
    created_at: str


@dataclass(frozen=True, slots=True)
class SemanticTaskSummary:
    task_id: int
    project_uuid: str
    classification_run_id: str
    subject_key: str
    task_fingerprint: str
    agent_profile: str
    rubric_version: str
    context_window: int
    actor_status: str
    listing_status: str
    latest_result_revision: int | None
    created_at: str


@dataclass(frozen=True, slots=True)
class SemanticResultDraft:
    task_id: int
    project_uuid: str
    classification_run_id: str
    task_fingerprint: str
    result_fingerprint: str
    work_belonging: SemanticWorkBelonging
    work_reason: str
    post_kind: SemanticPostKind
    kind_reason: str
    evidence_refs: tuple[dict[str, object], ...]
    confidence: SemanticConfidence | None
    hold_reason: str | None
    actor_label: str
    agent_profile: str
    provider: str | None
    model: str | None
    rubric_version: str


@dataclass(frozen=True, slots=True)
class SemanticResultReceipt:
    result_id: int
    task_id: int
    classification_run_id: str
    task_fingerprint: str
    result_fingerprint: str
    revision: int
    reused: bool


@dataclass(frozen=True, slots=True)
class SemanticResult:
    result_id: int
    task_id: int
    project_uuid: str
    classification_run_id: str
    subject_key: str
    task_fingerprint: str
    result_fingerprint: str
    revision: int
    work_belonging: SemanticWorkBelonging
    work_reason: str
    post_kind: SemanticPostKind
    kind_reason: str
    evidence_refs: tuple[dict[str, object], ...]
    confidence: SemanticConfidence | None
    hold_reason: str | None
    actor_label: str
    agent_profile: str
    provider: str | None
    model: str | None
    rubric_version: str
    created_at: str
