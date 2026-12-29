"""Restore explicit episode projections from an immutable C3 snapshot."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from novel_core._internal_archive_curation_inputs import CurationInputReader
from novel_core._internal_archive_curation_models import CurationSnapshot
from novel_core._internal_archive_episode_restore_export import (
    build_episode_documents,
    encode_episode_document,
    page_document,
)
from novel_core._internal_archive_episode_restore_models import (
    EpisodeRestoreInputError,
    EpisodeRestorePlan,
    EpisodeRestoreReceipt,
    EpisodeRestoreRevisionRecord,
)
from novel_core._internal_archive_episode_restore_validation import (
    _body_state,
    _canonical_json,
    _configuration_json_value,
    _find_post,
    _open_readers,
    _page_title,
    _ReadOnlyPostParseStore,
    _ref_pairs,
    _sha256_json,
    _validate_plan_types,
)
from novel_core._internal_archive_post_parse_models import PostParseRunResult
from novel_core._internal_archive_semantic_models import MAX_SEMANTIC_PAGE_SIZE
from novel_core.internal_archive_curation import InternalArchiveCurationService
from novel_core.internal_archive_episode_restore_store import (
    InternalArchiveEpisodeRestoreStore,
)
from novel_core.internal_archive_parsing.models import PostObservation


class InternalArchiveEpisodeRestoreService:
    """Validate an explicit C3-to-episode plan and append immutable revisions."""

    def __init__(
        self,
        workspace_root: Path,
        workspace_id: str,
        reader: CurationInputReader,
        curation: InternalArchiveCurationService,
        parse_store: _ReadOnlyPostParseStore,
        store: InternalArchiveEpisodeRestoreStore,
    ) -> None:
        if (
            reader.workspace_id != workspace_id
            or curation.store.workspace_id != workspace_id
        ):
            raise EpisodeRestoreInputError(
                "upstream and restore stores must share one internal workspace"
            )
        self.root = workspace_root
        self.workspace_id = workspace_id
        self.reader = reader
        self.curation = curation
        self.parse_store = parse_store
        self.store = store

    @classmethod
    def initialize(cls, workspace_root: Path) -> InternalArchiveEpisodeRestoreService:
        root, workspace_id, reader, curation = _open_readers(workspace_root)
        parse_store = _ReadOnlyPostParseStore(root, workspace_id)
        store = InternalArchiveEpisodeRestoreStore.initialize(root, workspace_id)
        return cls(root, workspace_id, reader, curation, parse_store, store)

    @classmethod
    def open(cls, workspace_root: Path) -> InternalArchiveEpisodeRestoreService:
        root, workspace_id, reader, curation = _open_readers(workspace_root)
        parse_store = _ReadOnlyPostParseStore(root, workspace_id)
        store = InternalArchiveEpisodeRestoreStore.open(root, workspace_id)
        return cls(root, workspace_id, reader, curation, parse_store, store)

    def restore(self, plan: EpisodeRestorePlan) -> EpisodeRestoreReceipt:
        _validate_plan_types(plan)
        receipt = self.curation.store.get_receipt(plan.curation_id)
        if receipt.workspace_id != self.workspace_id:
            raise EpisodeRestoreInputError("C3 snapshot belongs to another workspace")
        if receipt.project_uuid != plan.project_uuid:
            raise EpisodeRestoreInputError("C3 snapshot belongs to another project")
        if plan.manual_match_revision > receipt.manual_revision:
            raise EpisodeRestoreInputError(
                "manual match revision is outside the C3 history"
            )

        snapshot = self.curation.get_snapshot(plan.snapshot_id)
        if snapshot.curation_id != plan.curation_id:
            raise EpisodeRestoreInputError(
                "C3 snapshot belongs to another curation run"
            )
        if snapshot.classification_run_id != receipt.classification_run_id:
            raise EpisodeRestoreInputError("C3 snapshot run identity is inconsistent")
        classification = self.reader.get_classification_run(
            plan.project_uuid, snapshot.classification_run_id
        )
        if classification.workspace_id != self.workspace_id:
            raise EpisodeRestoreInputError(
                "classification snapshot belongs to another workspace"
            )
        if (
            classification.status != receipt.classification_status
            or classification.article_coverage != receipt.article_coverage
        ):
            raise EpisodeRestoreInputError(
                "C3 completeness metadata does not match its C2-A run"
            )
        classification_posts = {item.subject_key: item for item in classification.posts}
        expected_subjects = tuple(item.subject_key for item in snapshot.items)
        selected_subjects = tuple(item.subject_key for item in plan.items)
        episode_subjects = tuple(
            subject_key
            for episode in plan.episodes
            for subject_key in episode.subject_keys
        )
        if selected_subjects != expected_subjects:
            raise EpisodeRestoreInputError(
                "item selections must cover adopted snapshot subjects in snapshot order"
            )
        if episode_subjects != expected_subjects:
            raise EpisodeRestoreInputError(
                "episode assignments must preserve adopted snapshot subject order"
            )
        if len(set(episode_subjects)) != len(episode_subjects):
            raise EpisodeRestoreInputError(
                "an adopted subject may belong to only one restored episode"
            )
        for item in snapshot.items:
            classified = classification_posts.get(item.subject_key)
            if classified is None or _ref_pairs(item.observations) != _ref_pairs(
                classified.observations
            ):
                raise EpisodeRestoreInputError(
                    "C3 subject observations do not match the selected C2-A run"
                )

        article_listing_refs = {
            (listing.article_parse_run_id, listing.article_post_ordinal)
            for listing in classification.listings
        }
        selected_observation_refs = [
            (item.observation.parse_run_id, item.observation.post_ordinal)
            for item in plan.items
        ]
        article_refs = [
            (article.ref.parse_run_id, article.ref.post_ordinal)
            for episode in plan.episodes
            for article in episode.article_refs
        ]
        if any(ref not in article_listing_refs for ref in article_refs):
            raise EpisodeRestoreInputError(
                "episode article reference is outside the selected C2-A run"
            )
        availability = self.reader.context_reader.validate_snapshot_references(
            plan.project_uuid,
            selected_observation_refs,
            article_refs,
            [],
        )
        if not all(
            availability.get(ref, False)
            for ref in (*selected_observation_refs, *article_refs)
        ):
            raise EpisodeRestoreInputError(
                "a selected C1 observation is missing from its parse run"
            )

        selected_posts: dict[str, PostObservation] = {}
        observation_runs: dict[str, PostParseRunResult] = {}
        for selection, snapshot_item in zip(plan.items, snapshot.items, strict=True):
            if selection.observation not in snapshot_item.observations:
                raise EpisodeRestoreInputError(
                    "selected C1 observation is not a member of its adopted subject"
                )
            classified = classification_posts[selection.subject_key]
            if (
                selection.observation.parse_run_id,
                selection.observation.post_ordinal,
            ) not in {
                (item.parse_run_id, item.post_ordinal)
                for item in classified.observations
            }:
                raise EpisodeRestoreInputError(
                    "selected C1 observation is outside the C2-A subject"
                )
            run = observation_runs.get(selection.observation.parse_run_id)
            if run is None:
                run = self.parse_store.get_run(selection.observation.parse_run_id)
                if run is None or run.record.workspace_id != self.workspace_id:
                    raise EpisodeRestoreInputError(
                        "selected C1 parse run belongs to another workspace"
                    )
                observation_runs[selection.observation.parse_run_id] = run
            if run.record.page_kind != "thread":
                raise EpisodeRestoreInputError(
                    "adopted subject body must come from a C1 thread observation"
                )
            post = _find_post(run.page.posts, selection.observation.post_ordinal)
            if selection.body_inclusion == "included" and (
                post.body is None
                or post.deleted
                or post.body_missing
                or _body_state(post) not in {"present", "empty"}
            ):
                raise EpisodeRestoreInputError(
                    "included body must be present in the selected C1 observation"
                )
            if selection.body_inclusion == "included" and selection.section == "none":
                raise EpisodeRestoreInputError(
                    "included body requires the main or supplement section"
                )
            selected_posts[selection.subject_key] = post

        article_records: dict[tuple[str, int], dict[str, object]] = {}
        article_runs: dict[str, PostParseRunResult] = {}
        for episode in plan.episodes:
            for article in episode.article_refs:
                key = (article.ref.parse_run_id, article.ref.post_ordinal)
                run = article_runs.get(article.ref.parse_run_id)
                if run is None:
                    run = self.parse_store.get_run(article.ref.parse_run_id)
                    if run is None or run.record.workspace_id != self.workspace_id:
                        raise EpisodeRestoreInputError(
                            "episode article parse run belongs to another workspace"
                        )
                    article_runs[article.ref.parse_run_id] = run
                if run.record.page_kind != "aggregator_article":
                    raise EpisodeRestoreInputError(
                        "episode article reference must use a C1 article parse run"
                    )
                _find_post(run.page.posts, article.ref.post_ordinal)
                resolution = self.curation.manual_match_resolution(
                    plan.curation_id,
                    article.ref.parse_run_id,
                    article.ref.post_ordinal,
                    manual_revision=plan.manual_match_revision,
                )
                if (
                    resolution.state != "linked"
                    or resolution.subject_key not in episode.subject_keys
                ):
                    raise EpisodeRestoreInputError(
                        "manual listing resolution must link to a subject "
                        "in its episode"
                    )
                article_records[key] = {
                    "parse_run_id": article.ref.parse_run_id,
                    "post_ordinal": article.ref.post_ordinal,
                    "subject_key": resolution.subject_key,
                    "resolution_reason": resolution.reason,
                    "title": _page_title(run),
                }

        semantic_results = self._selected_semantic_results(
            plan.project_uuid, snapshot.classification_run_id, snapshot
        )
        configuration = _configuration_json_value(
            plan,
            snapshot,
            selected_posts,
            article_records,
            semantic_results,
        )
        input_fingerprint = _sha256_json(configuration)
        restore_id = _sha256_json(
            {
                "workspace_id": self.workspace_id,
                "project_uuid": plan.project_uuid,
                "curation_id": plan.curation_id,
                "snapshot_id": plan.snapshot_id,
            }
        )
        documents = build_episode_documents(
            plan,
            snapshot,
            selected_posts,
            article_records,
            semantic_results,
        )
        return self.store.save_revision(
            restore_id=restore_id,
            input_fingerprint=input_fingerprint,
            project_uuid=plan.project_uuid,
            curation_id=plan.curation_id,
            snapshot_id=plan.snapshot_id,
            snapshot_fingerprint=snapshot.fingerprint,
            curation_revision=snapshot.curation_revision,
            manual_match_revision=plan.manual_match_revision,
            configuration_json=_canonical_json(configuration),
            documents_json=_canonical_json(list(documents)),
        )

    def get_revision(
        self, restore_id: str, revision: int
    ) -> EpisodeRestoreRevisionRecord:
        return self.store.get_revision(restore_id, revision)

    def episode_documents(
        self, restore_id: str, revision: int
    ) -> tuple[dict[str, object], ...]:
        record = self.store.get_revision(restore_id, revision)
        value = json.loads(record.documents_json)
        if not isinstance(value, list) or any(
            not isinstance(item, dict) for item in value
        ):
            raise EpisodeRestoreInputError("stored episode restore document is invalid")
        return tuple(cast(dict[str, object], item) for item in value)

    def episode_document(
        self, restore_id: str, revision: int, episode_id: int
    ) -> dict[str, object]:
        if (
            not isinstance(episode_id, int)
            or isinstance(episode_id, bool)
            or episode_id <= 0
        ):
            raise EpisodeRestoreInputError("episode_id must be a positive integer")
        for document in self.episode_documents(restore_id, revision):
            episode = cast(dict[str, object], document["episode"])
            if episode.get("id") == episode_id:
                return document
        raise EpisodeRestoreInputError("episode_id was not found in this revision")

    def encode_episode(self, restore_id: str, revision: int, episode_id: int) -> bytes:
        return encode_episode_document(
            self.episode_document(restore_id, revision, episode_id)
        )

    def episode_page(
        self,
        restore_id: str,
        revision: int,
        episode_id: int,
        *,
        item_offset: int = 0,
        body_offset: int = 0,
        item_limit: int = 50,
        byte_budget: int = 48_000,
    ) -> dict[str, object]:
        document = self.episode_document(restore_id, revision, episode_id)
        try:
            return page_document(
                document,
                item_offset=item_offset,
                body_offset=body_offset,
                item_limit=item_limit,
                byte_budget=byte_budget,
            )
        except ValueError as error:
            raise EpisodeRestoreInputError(str(error)) from error

    def _selected_semantic_results(
        self, project_uuid: str, classification_run_id: str, snapshot: CurationSnapshot
    ) -> dict[str, object]:
        selected: dict[str, object] = {}
        for item in snapshot.items:
            if item.semantic_task_id is None:
                if item.semantic_result_id is not None:
                    raise EpisodeRestoreInputError(
                        "C3 semantic result reference is incomplete"
                    )
                continue
            if (
                item.semantic_result_id is None
                or item.semantic_result_revision is None
                or item.semantic_result_fingerprint is None
            ):
                raise EpisodeRestoreInputError(
                    "C3 semantic result reference is incomplete"
                )
            total, page = self.reader.semantic_store.list_results(
                project_uuid,
                classification_run_id,
                task_id=item.semantic_task_id,
                limit=MAX_SEMANTIC_PAGE_SIZE,
                offset=0,
            )
            results = list(page)
            while len(results) < total:
                _, next_page = self.reader.semantic_store.list_results(
                    project_uuid,
                    classification_run_id,
                    task_id=item.semantic_task_id,
                    limit=MAX_SEMANTIC_PAGE_SIZE,
                    offset=len(results),
                )
                if not next_page:
                    break
                results.extend(next_page)
            match = next(
                (
                    result
                    for result in results
                    if result.result_id == item.semantic_result_id
                    and result.revision == item.semantic_result_revision
                    and result.task_id == item.semantic_task_id
                ),
                None,
            )
            if (
                match is None
                or match.subject_key != item.subject_key
                or match.result_fingerprint != item.semantic_result_fingerprint
            ):
                raise EpisodeRestoreInputError(
                    "C3 semantic result no longer matches its pinned revision"
                )
            selected[item.subject_key] = match
        return selected
