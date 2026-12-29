"""Read-only C1/C3 access and input validation for episode restoration."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import UUID

from novel_core._internal_archive_classification_models import (
    ClassificationObservationRef,
)
from novel_core._internal_archive_curation_inputs import CurationInputReader
from novel_core._internal_archive_curation_models import (
    CurationEvidenceRef,
    CurationInputValidationError,
    CurationSnapshot,
)
from novel_core._internal_archive_curation_schema import validate_schema
from novel_core._internal_archive_episode_restore_models import (
    EpisodeArticleSelection,
    EpisodeDefinition,
    EpisodeItemSelection,
    EpisodeRestoreInputError,
    EpisodeRestorePlan,
)
from novel_core._internal_archive_post_parse_models import PostParseRunResult
from novel_core.internal_archive_curation import InternalArchiveCurationService
from novel_core.internal_archive_curation_store import InternalArchiveCurationStore
from novel_core.internal_archive_parsing.models import PostObservation
from novel_core.internal_archive_post_parse_store import (
    InternalArchivePostParseStore,
)


class _ReadOnlyCurationStore(InternalArchiveCurationStore):
    """Use query-only SQLite for every upstream C3 read in this service."""

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            f"{self.database_path.as_uri()}?mode=ro", uri=True, timeout=5.0
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection


class _ReadOnlyPostParseStore(InternalArchivePostParseStore):
    """Use query-only SQLite while loading selected C1 observation bodies."""

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            f"{self.database_path.as_uri()}?mode=ro", uri=True, timeout=5.0
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection


def _open_readers(
    workspace_root: Path,
) -> tuple[
    Path,
    str,
    CurationInputReader,
    InternalArchiveCurationService,
]:
    try:
        reader = CurationInputReader.open(workspace_root)
    except (CurationInputValidationError, OSError, RuntimeError) as error:
        raise EpisodeRestoreInputError(
            "B1, C1, C2-A, and C2-B read-only stores are required"
        ) from error
    root = reader.root
    store = _ReadOnlyCurationStore(root, reader.workspace_id)
    database_path = store.database_path
    if not database_path.is_file() or database_path.is_symlink():
        raise EpisodeRestoreInputError("the C3 curation store is not initialized")
    try:
        with closing(store._connect()) as connection:
            row = connection.execute(
                "SELECT workspace_id FROM curation_workspace_metadata "
                "WHERE singleton = 1"
            ).fetchone()
            if row is None or str(row["workspace_id"]) != reader.workspace_id:
                raise EpisodeRestoreInputError(
                    "the C3 store belongs to another internal workspace"
                )
            validate_schema(connection)
    except EpisodeRestoreInputError:
        raise
    except sqlite3.DatabaseError as error:
        raise EpisodeRestoreInputError(
            "the C3 store could not be opened read-only"
        ) from error
    return (
        root,
        reader.workspace_id,
        reader,
        InternalArchiveCurationService(reader, store),
    )


def _validate_plan_types(plan: EpisodeRestorePlan) -> None:
    if not isinstance(plan, EpisodeRestorePlan):
        raise EpisodeRestoreInputError("restore plan must be an EpisodeRestorePlan")
    try:
        canonical_project = str(UUID(plan.project_uuid))
    except (ValueError, TypeError, AttributeError) as error:
        raise EpisodeRestoreInputError(
            "project_uuid must be a canonical UUID"
        ) from error
    if canonical_project != plan.project_uuid:
        raise EpisodeRestoreInputError("project_uuid must be a canonical UUID")
    if not _is_sha256(plan.curation_id):
        raise EpisodeRestoreInputError("curation_id must be a lowercase SHA-256")
    if (
        not isinstance(plan.snapshot_id, int)
        or isinstance(plan.snapshot_id, bool)
        or plan.snapshot_id <= 0
    ):
        raise EpisodeRestoreInputError("snapshot_id must be a positive integer")
    if (
        not isinstance(plan.manual_match_revision, int)
        or isinstance(plan.manual_match_revision, bool)
        or plan.manual_match_revision < 0
    ):
        raise EpisodeRestoreInputError(
            "manual_match_revision must be a non-negative integer"
        )
    if not isinstance(plan.episodes, tuple) or not isinstance(plan.items, tuple):
        raise EpisodeRestoreInputError("episodes and items must be tuples")
    episode_keys: set[str] = set()
    orders: set[int] = set()
    unknown_order_seen = False
    previous_order = 0
    for episode in plan.episodes:
        if not isinstance(episode, EpisodeDefinition):
            raise EpisodeRestoreInputError("episodes must use EpisodeDefinition values")
        if not episode.episode_key or len(episode.episode_key) > 200:
            raise EpisodeRestoreInputError(
                "episode_key must contain 1 to 200 characters"
            )
        if episode.episode_key in episode_keys:
            raise EpisodeRestoreInputError("episode_key values must be unique")
        episode_keys.add(episode.episode_key)
        if not isinstance(episode.order_state, str) or episode.order_state not in {
            "confirmed",
            "provisional",
            "unknown",
        }:
            raise EpisodeRestoreInputError("episode order_state is invalid")
        if episode.order_state == "unknown":
            if episode.episode_order is not None:
                raise EpisodeRestoreInputError(
                    "unknown episode order requires episode_order=None"
                )
            unknown_order_seen = True
        else:
            if unknown_order_seen:
                raise EpisodeRestoreInputError(
                    "episodes with unknown order must follow ordered episodes"
                )
            if (
                not isinstance(episode.episode_order, int)
                or isinstance(episode.episode_order, bool)
                or episode.episode_order <= previous_order
            ):
                raise EpisodeRestoreInputError(
                    "confirmed and provisional episode orders must increase"
                )
            previous_order = episode.episode_order
            if episode.episode_order in orders:
                raise EpisodeRestoreInputError("episode_order values must be unique")
            orders.add(episode.episode_order)
        if not isinstance(episode.title_state, str) or episode.title_state not in {
            "specified",
            "undecided",
        }:
            raise EpisodeRestoreInputError("episode title_state is invalid")
        if episode.title_state == "undecided" and episode.title is not None:
            raise EpisodeRestoreInputError("undecided episode title must be None")
        if episode.title_state == "specified" and not isinstance(episode.title, str):
            raise EpisodeRestoreInputError("specified episode title must be text")
        if not isinstance(episode.subject_keys, tuple) or not isinstance(
            episode.article_refs, tuple
        ):
            raise EpisodeRestoreInputError(
                "episode subject_keys and article_refs must be tuples"
            )
        if any(not isinstance(key, str) or not key for key in episode.subject_keys):
            raise EpisodeRestoreInputError(
                "episode subject keys must be non-empty strings"
            )
        seen_article_refs: set[tuple[str, int]] = set()
        for article in episode.article_refs:
            _validate_article_selection(article)
            key = (article.ref.parse_run_id, article.ref.post_ordinal)
            if key in seen_article_refs:
                raise EpisodeRestoreInputError(
                    "episode article references must be unique"
                )
            seen_article_refs.add(key)
    for item in plan.items:
        _validate_item_selection(item)


def _validate_article_selection(article: EpisodeArticleSelection) -> None:
    if not isinstance(article, EpisodeArticleSelection):
        raise EpisodeRestoreInputError(
            "article_refs must use EpisodeArticleSelection values"
        )
    _validate_ref(article.ref)
    if not isinstance(article.order_state, str) or article.order_state not in {
        "confirmed",
        "provisional",
        "unknown",
    }:
        raise EpisodeRestoreInputError("article order_state is invalid")
    if (
        not isinstance(article.order_evidence, str)
        or not article.order_evidence.strip()
    ):
        raise EpisodeRestoreInputError("article order_evidence must be explicit")
    if len(article.order_evidence) > 150:
        raise EpisodeRestoreInputError("article order_evidence exceeds 150 characters")


def _validate_item_selection(item: EpisodeItemSelection) -> None:
    if not isinstance(item, EpisodeItemSelection):
        raise EpisodeRestoreInputError("items must use EpisodeItemSelection values")
    if not isinstance(item.subject_key, str) or not item.subject_key:
        raise EpisodeRestoreInputError("subject_key must be a non-empty string")
    _validate_ref(item.observation)
    if not isinstance(item.role, str) or item.role not in {
        "candidate",
        "main",
        "title",
        "bonus",
        "reference",
        "correction",
        "setting",
        "notice",
        "chat",
        "reader",
        "duplicate",
        "other",
        "unassigned",
    }:
        raise EpisodeRestoreInputError("role is outside the AAArchive curation enum")
    if not isinstance(item.section, str) or item.section not in {
        "main",
        "supplement",
        "none",
    }:
        raise EpisodeRestoreInputError("section is outside the AAArchive curation enum")
    if not isinstance(item.body_inclusion, str) or item.body_inclusion not in {
        "included",
        "excluded",
        "undecided",
    }:
        raise EpisodeRestoreInputError("body_inclusion must be explicit")
    if (
        not isinstance(item.reason, str)
        or not item.reason.strip()
        or len(item.reason) > 2_000
    ):
        raise EpisodeRestoreInputError(
            "body inclusion reason must contain 1 to 2000 characters"
        )


def _validate_ref(ref: CurationEvidenceRef) -> None:
    if not isinstance(ref, CurationEvidenceRef):
        raise EpisodeRestoreInputError(
            "observation references must use CurationEvidenceRef"
        )
    if not _is_sha256(ref.parse_run_id):
        raise EpisodeRestoreInputError("parse_run_id must be a lowercase SHA-256")
    if (
        not isinstance(ref.post_ordinal, int)
        or isinstance(ref.post_ordinal, bool)
        or ref.post_ordinal <= 0
    ):
        raise EpisodeRestoreInputError("post_ordinal must be a positive integer")


def _find_post(posts: tuple[PostObservation, ...], ordinal: int) -> PostObservation:
    for post in posts:
        if post.ordinal == ordinal:
            return post
    raise EpisodeRestoreInputError("C1 observation ordinal was not found")


def _page_title(run: PostParseRunResult) -> str | None:
    if run.page.title is not None:
        return run.page.title
    return None if run.page.article is None else run.page.article.title


def _ref_pairs(
    refs: tuple[CurationEvidenceRef, ...] | tuple[ClassificationObservationRef, ...],
) -> set[tuple[str, int]]:
    return {(ref.parse_run_id, ref.post_ordinal) for ref in refs}


def _configuration_json_value(
    plan: EpisodeRestorePlan,
    snapshot: CurationSnapshot,
    selected_posts: dict[str, PostObservation],
    article_records: dict[tuple[str, int], dict[str, object]],
    semantic_results: dict[str, object],
) -> dict[str, object]:
    return {
        "contract": "core-episode-restore-v1",
        "project_uuid": plan.project_uuid,
        "curation_id": plan.curation_id,
        "snapshot_id": plan.snapshot_id,
        "snapshot_fingerprint": snapshot.fingerprint,
        "curation_revision": snapshot.curation_revision,
        "manual_match_revision": plan.manual_match_revision,
        "snapshot_complete": snapshot.complete,
        "snapshot_counts": {
            "adopt": snapshot.counts.adopt,
            "exclude": snapshot.counts.exclude,
            "hold": snapshot.counts.hold,
            "undecided": snapshot.counts.undecided,
        },
        "snapshot_items": [
            {
                "ordinal": item.ordinal,
                "subject_key": item.subject_key,
                "decision_revision": item.decision_revision,
                "decision_reason": item.decision_reason,
                "decision_evidence_refs": [
                    {
                        "parse_run_id": ref.parse_run_id,
                        "post_ordinal": ref.post_ordinal,
                    }
                    for ref in item.decision_evidence_refs
                ],
                "observations": [
                    {
                        "parse_run_id": ref.parse_run_id,
                        "post_ordinal": ref.post_ordinal,
                    }
                    for ref in item.observations
                ],
                "semantic_task_id": item.semantic_task_id,
                "semantic_result_id": item.semantic_result_id,
                "semantic_result_revision": item.semantic_result_revision,
                "semantic_result_fingerprint": item.semantic_result_fingerprint,
            }
            for item in snapshot.items
        ],
        "episodes": [
            {
                "episode_key": episode.episode_key,
                "episode_order": episode.episode_order,
                "order_state": episode.order_state,
                "title": episode.title,
                "title_state": episode.title_state,
                "subject_keys": list(episode.subject_keys),
                "article_refs": [
                    {
                        "parse_run_id": article.ref.parse_run_id,
                        "post_ordinal": article.ref.post_ordinal,
                        "order_state": article.order_state,
                        "order_evidence": article.order_evidence,
                        "resolved_subject_key": article_records[
                            (article.ref.parse_run_id, article.ref.post_ordinal)
                        ]["subject_key"],
                        "resolution_reason": article_records[
                            (article.ref.parse_run_id, article.ref.post_ordinal)
                        ]["resolution_reason"],
                    }
                    for article in episode.article_refs
                ],
            }
            for episode in plan.episodes
        ],
        "items": [
            {
                "subject_key": item.subject_key,
                "observation": {
                    "parse_run_id": item.observation.parse_run_id,
                    "post_ordinal": item.observation.post_ordinal,
                },
                "role": item.role,
                "section": item.section,
                "body_inclusion": item.body_inclusion,
                "reason": item.reason,
                "body_state": _body_state(selected_posts[item.subject_key]),
                "body_sha256": _sha256_text_or_none(
                    selected_posts[item.subject_key].body
                ),
                "semantic_result_fingerprint": getattr(
                    semantic_results.get(item.subject_key), "result_fingerprint", None
                ),
            }
            for item in plan.items
        ],
    }


def _sha256_json(value: object) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_text_or_none(value: str | None) -> str | None:
    return None if value is None else hashlib.sha256(value.encode("utf-8")).hexdigest()


def _body_state(post: PostObservation) -> str:
    if post.body_state is not None:
        return post.body_state
    if post.deleted:
        return "deleted"
    if post.body_missing:
        return "missing"
    if post.body is None:
        return "unknown"
    return "empty" if post.body == "" else "present"


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _is_sha256(value: object) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    return all(character in "0123456789abcdef" for character in value)
