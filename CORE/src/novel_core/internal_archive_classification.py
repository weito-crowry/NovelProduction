"""Explicit matching and deterministic author/listing snapshots for C1 runs."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

from novel_core._internal_archive_classification_matching import (
    MATCH_RULES_VERSION,
    build_match_plan,
)
from novel_core._internal_archive_classification_models import (
    ArticleCoverage,
    AuthorIdentityRecord,
    CapAlias,
    ClassificationInputValidationError,
    ClassificationRunRecord,
    MatchPlan,
    MatchRunRecord,
)
from novel_core._internal_archive_classification_rules import (
    CLASSIFICATION_RULES_VERSION,
    build_classification_plan,
)
from novel_core._internal_archive_post_parse_models import PostParseRunResult
from novel_core.internal_archive_classification_store import (
    InternalArchiveClassificationStore,
)
from novel_core.internal_archive_post_parse_store import InternalArchivePostParseStore
from novel_core.internal_archive_source_store import InternalArchiveSourceStore

_MAX_THREAD_PARSE_RUN_IDS = 50
_MAX_ARTICLE_PARSE_RUN_IDS = 200
_MAX_IDENTITY_ALIASES = 20
_SHA256_CHARS = 64


class InternalArchiveClassificationService:
    """Build immutable match and classification snapshots from explicit C1 runs."""

    def __init__(
        self,
        source_store: InternalArchiveSourceStore,
        parse_store: InternalArchivePostParseStore,
        classification_store: InternalArchiveClassificationStore,
    ) -> None:
        if (
            source_store.workspace_id != parse_store.workspace_id
            or source_store.workspace_id != classification_store.workspace_id
        ):
            raise ClassificationInputValidationError(
                "source, parse, and classification stores must share a workspace"
            )
        self.source_store = source_store
        self.parse_store = parse_store
        self.store = classification_store

    @classmethod
    def initialize(cls, workspace_root: Path) -> InternalArchiveClassificationService:
        source_store = InternalArchiveSourceStore.open(workspace_root)
        parse_store = InternalArchivePostParseStore.open(workspace_root)
        classification_store = InternalArchiveClassificationStore.initialize(
            workspace_root
        )
        return cls(source_store, parse_store, classification_store)

    @classmethod
    def open(cls, workspace_root: Path) -> InternalArchiveClassificationService:
        return cls(
            InternalArchiveSourceStore.open(workspace_root),
            InternalArchivePostParseStore.open(workspace_root),
            InternalArchiveClassificationStore.open(workspace_root),
        )

    def create_author_identity(
        self,
        *,
        project_uuid: str,
        label: str,
        configured_by: Literal["user", "agent"],
        evidence: str,
        trip_aliases: tuple[str, ...],
        cap_aliases: tuple[CapAlias, ...] = (),
    ) -> AuthorIdentityRecord:
        selected_project = _project_uuid(project_uuid)
        if not isinstance(label, str) or not label.strip():
            raise ClassificationInputValidationError("identity label must not be empty")
        if not isinstance(evidence, str) or not evidence.strip():
            raise ClassificationInputValidationError(
                "identity evidence must not be empty"
            )
        if configured_by not in {"user", "agent"}:
            raise ClassificationInputValidationError(
                "configured_by must be user or agent"
            )
        if not isinstance(trip_aliases, tuple):
            raise ClassificationInputValidationError("trip aliases must be a tuple")
        if any(not isinstance(item, str) or item == "" for item in trip_aliases):
            raise ClassificationInputValidationError(
                "trip aliases must be non-empty exact strings"
            )
        if len(set(trip_aliases)) != len(trip_aliases):
            raise ClassificationInputValidationError("trip aliases must be unique")
        if not isinstance(cap_aliases, tuple):
            raise ClassificationInputValidationError("cap aliases must be a tuple")
        if not trip_aliases and not cap_aliases:
            raise ClassificationInputValidationError(
                "author identity requires a trip alias or cap alias"
            )
        if len(trip_aliases) + len(cap_aliases) > _MAX_IDENTITY_ALIASES:
            raise ClassificationInputValidationError(
                f"author identity supports at most {_MAX_IDENTITY_ALIASES} aliases"
            )
        cap_keys: set[tuple[str, str, str]] = set()
        for alias in cap_aliases:
            if not isinstance(alias, CapAlias):
                raise ClassificationInputValidationError(
                    "cap aliases must use CapAlias values"
                )
            if alias.provider != "shitaraba":
                raise ClassificationInputValidationError(
                    "cap alias provider must be shitaraba"
                )
            if not alias.board_key or alias.board_key.strip() != alias.board_key:
                raise ClassificationInputValidationError(
                    "cap alias board scope must be an exact non-empty key"
                )
            if (
                not alias.exact_name
                or alias.exact_name.strip() != alias.exact_name
                or not alias.exact_name.endswith("★")
            ):
                raise ClassificationInputValidationError(
                    "cap alias must be an exact formal name ending in ★"
                )
            if not isinstance(alias.evidence, str) or not alias.evidence.strip():
                raise ClassificationInputValidationError(
                    "cap alias evidence must not be empty"
                )
            key = (alias.provider, alias.board_key, alias.exact_name)
            if key in cap_keys:
                raise ClassificationInputValidationError("cap aliases must be unique")
            cap_keys.add(key)
        config = {
            "project_uuid": selected_project,
            "label": label.strip(),
            "configured_by": configured_by,
            "evidence": evidence.strip(),
            "trip_aliases": trip_aliases,
            "cap_aliases": tuple(
                (item.provider, item.board_key, item.exact_name, item.evidence)
                for item in cap_aliases
            ),
        }
        fingerprint = _fingerprint(config)
        identity = AuthorIdentityRecord(
            fingerprint,
            selected_project,
            label.strip(),
            configured_by,
            evidence.strip(),
            trip_aliases,
            cap_aliases,
            fingerprint,
            datetime.now(UTC).isoformat(timespec="seconds"),
        )
        stored = self.store.save_author_identity(identity)
        return replace(stored, created_at=stored.created_at)

    def create_match_run(
        self,
        *,
        project_uuid: str,
        thread_parse_run_ids: tuple[str, ...],
        article_parse_run_ids: tuple[str, ...],
    ) -> MatchRunRecord:
        selected_project = _project_uuid(project_uuid)
        thread_ids = _validate_run_ids(
            thread_parse_run_ids, "thread", _MAX_THREAD_PARSE_RUN_IDS
        )
        article_ids = _validate_run_ids(
            article_parse_run_ids, "article", _MAX_ARTICLE_PARSE_RUN_IDS
        )
        if not thread_ids or not article_ids:
            raise ClassificationInputValidationError(
                "at least one thread and one article parse run are required"
            )
        thread_parses = tuple(
            self._load_parse(run_id, "thread", selected_project)
            for run_id in thread_ids
        )
        article_parses = tuple(
            self._load_parse(run_id, "aggregator_article", selected_project)
            for run_id in article_ids
        )
        plan = build_match_plan(thread_parses, article_parses)
        fingerprint = _fingerprint(
            {
                "workspace_id": self.store.workspace_id,
                "project_uuid": selected_project,
                "thread_parse_run_ids": thread_ids,
                "article_parse_run_ids": article_ids,
                "rules_version": MATCH_RULES_VERSION,
            }
        )
        return self.store.save_match_run(
            run_id=fingerprint,
            project_uuid=selected_project,
            rules_version=MATCH_RULES_VERSION,
            thread_parse_run_ids=thread_ids,
            article_parse_run_ids=article_ids,
            plan=plan,
        )

    def create_classification_run(
        self,
        *,
        project_uuid: str,
        author_identity_id: str,
        matching_run_id: str,
        article_coverage: ArticleCoverage,
    ) -> ClassificationRunRecord:
        selected_project = _project_uuid(project_uuid)
        if article_coverage not in {"complete", "partial", "unknown"}:
            raise ClassificationInputValidationError(
                "article_coverage must be complete, partial, or unknown"
            )
        identity = self.store.get_author_identity(author_identity_id, selected_project)
        if identity is None:
            raise ClassificationInputValidationError(
                "author identity was not found in this project"
            )
        matching = self.store.get_match_run(matching_run_id, selected_project)
        if matching is None:
            raise ClassificationInputValidationError(
                "matching run was not found in this project and workspace"
            )
        thread_parses = tuple(
            self._load_parse(run_id, "thread", selected_project)
            for run_id in matching.thread_parse_run_ids
        )
        article_parses = tuple(
            self._load_parse(run_id, "aggregator_article", selected_project)
            for run_id in matching.article_parse_run_ids
        )
        match_plan = MatchPlan(matching.status, matching.summary, matching.items)
        plan = build_classification_plan(
            thread_parses=thread_parses,
            article_parses=article_parses,
            matching=match_plan,
            identity=identity,
            article_coverage=article_coverage,
        )
        fingerprint = _fingerprint(
            {
                "workspace_id": self.store.workspace_id,
                "project_uuid": selected_project,
                "matching_run_id": matching.run_id,
                "author_identity_fingerprint": identity.config_fingerprint,
                "article_coverage": article_coverage,
                "rules_version": CLASSIFICATION_RULES_VERSION,
            }
        )
        return self.store.save_classification_run(
            run_id=fingerprint,
            project_uuid=selected_project,
            matching_run_id=matching.run_id,
            author_identity_id=identity.identity_id,
            rules_version=CLASSIFICATION_RULES_VERSION,
            article_coverage=article_coverage,
            plan=plan,
        )

    def get_match_run(self, project_uuid: str, run_id: str) -> MatchRunRecord:
        result = self.store.get_match_run(run_id, _project_uuid(project_uuid))
        if result is None:
            raise ClassificationInputValidationError(
                "matching run was not found in this project and workspace"
            )
        return result

    def get_classification_run(
        self, project_uuid: str, run_id: str
    ) -> ClassificationRunRecord:
        result = self.store.get_classification_run(run_id, _project_uuid(project_uuid))
        if result is None:
            raise ClassificationInputValidationError(
                "classification run was not found in this project and workspace"
            )
        return result

    def _load_parse(
        self, run_id: str, expected_page_kind: str, project_uuid: str
    ) -> PostParseRunResult:
        if not isinstance(run_id, str) or len(run_id) != _SHA256_CHARS:
            raise ClassificationInputValidationError("parse run ID is invalid")
        result = self.parse_store.get_run(run_id)
        if result is None:
            raise ClassificationInputValidationError(
                "parse run was not found in this internal workspace"
            )
        if result.record.workspace_id != self.store.workspace_id:
            raise ClassificationInputValidationError(
                "parse run belongs to another internal workspace"
            )
        if (
            result.record.page_kind != expected_page_kind
            or result.page.page_kind != expected_page_kind
        ):
            raise ClassificationInputValidationError(
                f"parse run must be {expected_page_kind}"
            )
        if result.record.parser_status not in {"succeeded", "partial"}:
            raise ClassificationInputValidationError(
                "failed parse runs cannot be selected"
            )
        if result.record.status not in {"succeeded", "partial", "empty"}:
            raise ClassificationInputValidationError(
                "parse result status is unsupported"
            )
        source_capture = self.source_store.get_capture(result.record.capture_id)
        if source_capture is None:
            raise ClassificationInputValidationError(
                "parse run source capture was not found in this workspace"
            )
        origin_project = source_capture.source.archive_project_uuid
        if origin_project is not None and origin_project != project_uuid:
            raise ClassificationInputValidationError(
                "parse run source belongs to another Archive project"
            )
        owner_project = source_capture.source.owner_project_uuid
        if owner_project is not None and owner_project != project_uuid:
            raise ClassificationInputValidationError(
                "parse run source belongs to another integrated project"
            )
        return result


def _project_uuid(value: str) -> str:
    if not isinstance(value, str):
        raise ClassificationInputValidationError("project UUID is invalid")
    try:
        selected = str(UUID(value))
    except ValueError as error:
        raise ClassificationInputValidationError("project UUID is invalid") from error
    if value != selected:
        raise ClassificationInputValidationError("project UUID is not canonical")
    return selected


def _validate_run_ids(
    values: tuple[str, ...], label: str, maximum: int
) -> tuple[str, ...]:
    if not isinstance(values, tuple):
        raise ClassificationInputValidationError(
            f"{label} parse run IDs must be a tuple"
        )
    if len(values) > maximum:
        raise ClassificationInputValidationError(
            f"{label} parse run selection exceeds {maximum}"
        )
    if any(
        not isinstance(item, str)
        or len(item) != _SHA256_CHARS
        or any(character not in "0123456789abcdef" for character in item)
        for item in values
    ):
        raise ClassificationInputValidationError(f"{label} parse run ID is invalid")
    if len(values) != len(set(values)):
        raise ClassificationInputValidationError(
            f"{label} parse run IDs must be unique"
        )
    return tuple(sorted(values))


def _fingerprint(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
