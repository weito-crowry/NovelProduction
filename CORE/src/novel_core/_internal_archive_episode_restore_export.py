"""Build and page AAArchive NovelExport v1 compatible episode documents."""

from __future__ import annotations

import hashlib
import json
from typing import cast

from novel_core._internal_archive_curation_models import CurationSnapshot
from novel_core._internal_archive_episode_restore_models import (
    EpisodeRestorePlan,
)
from novel_core.internal_archive_parsing.models import PostObservation

NOVEL_EXPORT_FORMAT = "aaarchive.novel-export"
NOVEL_EXPORT_SCHEMA_VERSION = 1
MAX_NOVEL_RESPONSE_BYTES = 60 * 1024


def compact_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def encode_episode_document(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def build_episode_documents(
    plan: EpisodeRestorePlan,
    snapshot: CurationSnapshot,
    selected_posts: dict[str, PostObservation],
    article_records: dict[tuple[str, int], dict[str, object]],
    semantic_results: dict[str, object],
) -> tuple[dict[str, object], ...]:
    snapshot_items = {item.subject_key: item for item in snapshot.items}
    selections = {item.subject_key: item for item in plan.items}
    documents: list[dict[str, object]] = []
    body_undecided = sum(
        1 for selection in plan.items if selection.body_inclusion == "undecided"
    )
    missing_or_deleted_included = sum(
        1
        for subject_key, post in selected_posts.items()
        if selections[subject_key].body_inclusion == "included"
        and _body_state(post) in {"missing", "deleted", "unknown"}
    )
    title_undecided = sum(
        1 for episode in plan.episodes if episode.title_state == "undecided"
    )
    uncertain_order = sum(
        1 for episode in plan.episodes if episode.order_state != "confirmed"
    )
    complete = (
        snapshot.complete
        and body_undecided == 0
        and missing_or_deleted_included == 0
        and title_undecided == 0
        and uncertain_order == 0
    )

    for episode_index, episode in enumerate(plan.episodes, start=1):
        selected_article_records = [
            article_records[(article.ref.parse_run_id, article.ref.post_ordinal)]
            for article in episode.article_refs
        ]
        article_documents = [
            {
                "parse_id": article.ref.parse_run_id,
                "ordinal": article.ref.post_ordinal,
                "order_state": article.order_state,
                "order_evidence": {"reason": article.order_evidence},
                "title": record["title"],
                "post_ordinal": article.ref.post_ordinal,
                "manual_resolution": {
                    "manual_match_revision": plan.manual_match_revision,
                    "subject_key": record["subject_key"],
                    "reason": record["resolution_reason"],
                },
            }
            for article, record in zip(
                episode.article_refs, selected_article_records, strict=True
            )
        ]
        first_article = (
            selected_article_records[0] if selected_article_records else None
        )
        item_order_by_subject = {
            subject_key: ordinal
            for ordinal, subject_key in enumerate(episode.subject_keys)
        }
        article_by_subject: dict[str, dict[str, object]] = {}
        for record in selected_article_records:
            article_by_subject.setdefault(str(record["subject_key"]), record)

        main_items: list[dict[str, object]] = []
        supplement_items: list[dict[str, object]] = []
        diagnostics: list[dict[str, object]] = []
        counts = {
            "total_items": len(episode.subject_keys),
            "included": 0,
            "exported_included": 0,
            "excluded": 0,
            "pending": 0,
            "held": 0,
            "stale": 0,
            "unknown_order": int(episode.order_state == "unknown"),
        }
        for subject_key in episode.subject_keys:
            selection = selections[subject_key]
            snapshot_item = snapshot_items[subject_key]
            post = selected_posts[subject_key]
            body_state = _body_state(post)
            source_digest = _body_sha256(post.body) if post.body is not None else None
            article_record = article_by_subject.get(subject_key)
            source = {
                "article_parse_id": (
                    article_record["parse_run_id"]
                    if article_record is not None
                    else None
                ),
                "article_ordinal": (
                    article_record["post_ordinal"]
                    if article_record is not None
                    else None
                ),
                "post_parse_id": selection.observation.parse_run_id,
                "post_ordinal": selection.observation.post_ordinal,
                "post_observation_id": None,
                "original_post_id": None,
                "original_post_number": post.original_number,
                "datetime_iso": post.datetime_iso,
                "datetime_raw": post.datetime_raw,
            }
            reason_codes: list[str] = []
            if selection.body_inclusion == "included":
                counts["included"] += 1
            elif selection.body_inclusion == "excluded":
                counts["excluded"] += 1
                reason_codes.append("excluded")
            else:
                counts["pending"] += 1
                reason_codes.append("pending")
            if selection.section == "none":
                reason_codes.append("no_novel_section")
            body_unavailable = body_state in {"missing", "deleted", "unknown"}
            if body_unavailable:
                counts["stale"] += 1
                reason_codes.append("body_" + body_state)
            if (
                selection.body_inclusion != "included"
                or selection.section not in {"main", "supplement"}
                or body_unavailable
            ):
                diagnostics.append(
                    {
                        "item_id": snapshot_item.ordinal,
                        "acceptance": _acceptance(selection.body_inclusion),
                        "section": selection.section,
                        "role": selection.role,
                        "reason": selection.reason,
                        "reason_code": None,
                        "eligibility": "candidate",
                        "resolution_status": "resolved",
                        "stale": body_unavailable,
                        "diagnostic_reasons": reason_codes,
                        "source": {
                            "article_parse_id": source["article_parse_id"],
                            "article_ordinal": source["article_ordinal"],
                            "post_parse_id": source["post_parse_id"],
                            "post_ordinal": source["post_ordinal"],
                            "post_observation_id": None,
                            "source_sha256": source_digest,
                        },
                        "relation_ids": [],
                    }
                )
                continue

            body = cast(str, post.body)
            digest = cast(str, source_digest)
            segment = {
                "ordinal": 1,
                "start_cp": 0,
                "end_cp": len(body),
                "effective_start_cp": 0,
                "effective_end_cp": len(body),
                "source_sha256": digest,
                "effective_text": body,
                "effective_sha256": digest,
            }
            semantic_result = semantic_results.get(subject_key)
            semantic_work = getattr(semantic_result, "work_belonging", "unknown")
            semantic_kind = getattr(semantic_result, "post_kind", "unknown")
            item = {
                "item_id": snapshot_item.ordinal,
                "episode_id": episode_index,
                "section": selection.section,
                "role": selection.role,
                "item_order": item_order_by_subject[subject_key],
                "reason": selection.reason,
                "classification_post_id": None,
                "semantic_result_ids": (
                    [snapshot_item.semantic_result_id]
                    if snapshot_item.semantic_result_id is not None
                    else []
                ),
                "semantic_work_belonging": semantic_work,
                "semantic_post_kind": semantic_kind,
                "source": source,
                "body": {
                    "source_sha256": digest,
                    "effective_text": body,
                    "effective_sha256": digest,
                    "segments": [segment],
                },
                "relations": [],
            }
            if selection.section == "main":
                main_items.append(item)
            else:
                supplement_items.append(item)
            counts["exported_included"] += 1

        documents.append(
            {
                "format": NOVEL_EXPORT_FORMAT,
                "schema_version": NOVEL_EXPORT_SCHEMA_VERSION,
                "project_id": plan.project_uuid,
                "curation_run_id": plan.curation_id,
                "revision": snapshot.curation_revision,
                "completeness": {
                    "source_status": snapshot.classification_status,
                    "article_coverage": snapshot.article_coverage,
                    "snapshot_complete": snapshot.complete,
                    "complete": complete,
                    "snapshot_counts": {
                        "adopt": snapshot.counts.adopt,
                        "exclude": snapshot.counts.exclude,
                        "hold": snapshot.counts.hold,
                        "undecided": snapshot.counts.undecided,
                    },
                    "body_inclusion_undecided": body_undecided,
                    "missing_or_deleted_included": missing_or_deleted_included,
                    "title_undecided": title_undecided,
                    "uncertain_episode_order": uncertain_order,
                },
                "episode": {
                    "id": episode_index,
                    "episode_order": episode.episode_order,
                    "order_state": episode.order_state,
                    "title": episode.title,
                    "source_article_parse_id": (
                        first_article["parse_run_id"]
                        if first_article is not None
                        else None
                    ),
                    "source_article_title": (
                        first_article["title"] if first_article is not None else None
                    ),
                    "articles": article_documents,
                },
                "counts": counts,
                "relation_status_counts": {
                    "applied": 0,
                    "rejected": 0,
                    "pending": 0,
                },
                "main_items": main_items,
                "supplement_items": supplement_items,
                "diagnostics": diagnostics,
            }
        )
    return tuple(documents)


def page_document(
    document: dict[str, object],
    *,
    item_offset: int,
    body_offset: int,
    item_limit: int,
    byte_budget: int,
) -> dict[str, object]:
    if (
        not isinstance(item_offset, int)
        or isinstance(item_offset, bool)
        or item_offset < 0
    ):
        raise ValueError("item_offset must be a non-negative integer")
    if (
        not isinstance(body_offset, int)
        or isinstance(body_offset, bool)
        or body_offset < 0
    ):
        raise ValueError("body_offset must be a non-negative integer")
    if (
        not isinstance(item_limit, int)
        or isinstance(item_limit, bool)
        or not 1 <= item_limit <= 100
    ):
        raise ValueError("item_limit must be between 1 and 100")
    if (
        not isinstance(byte_budget, int)
        or isinstance(byte_budget, bool)
        or not 1_024 <= byte_budget <= MAX_NOVEL_RESPONSE_BYTES
    ):
        raise ValueError(
            f"byte_budget must be between 1024 and {MAX_NOVEL_RESPONSE_BYTES}"
        )
    included = cast(list[dict[str, object]], document["main_items"]) + cast(
        list[dict[str, object]], document["supplement_items"]
    )
    if item_offset > len(included):
        raise ValueError("item_offset is past the end of the episode")
    if item_offset == len(included) and body_offset:
        raise ValueError("body_offset requires an item at item_offset")
    result: dict[str, object] = {
        "format": document["format"],
        "schema_version": document["schema_version"],
        "project_id": document["project_id"],
        "curation_run_id": document["curation_run_id"],
        "revision": document["revision"],
        "completeness": document["completeness"],
        "episode": document["episode"],
        "counts": document["counts"],
        "relation_status_counts": document["relation_status_counts"],
        "total_items": len(included),
        "item_offset": item_offset,
        "body_offset": body_offset,
        "item_limit": item_limit,
        "byte_budget": byte_budget,
        "items": [],
        "next_cursor": None,
    }
    response_limit = min(byte_budget, MAX_NOVEL_RESPONSE_BYTES)
    page_items = cast(list[dict[str, object]], result["items"])
    current_item = item_offset
    current_body = body_offset
    while current_item < len(included) and len(page_items) < item_limit:
        item = included[current_item]
        body = cast(dict[str, object], item["body"])
        text_value = str(body["effective_text"])
        if current_body > len(text_value):
            raise ValueError("body_offset is past the end of the item")
        available = len(text_value) - current_body
        low, high = 0, available
        while low < high:
            middle = (low + high + 1) // 2
            candidate_item = _page_item(item, current_body, middle, len(text_value))
            candidate = dict(result)
            candidate["items"] = [*page_items, candidate_item]
            candidate["next_cursor"] = _next_cursor(
                current_item, current_body, middle, len(text_value), len(included)
            )
            if len(compact_json(candidate).encode("utf-8")) <= response_limit:
                low = middle
            else:
                high = middle - 1
        entry = _page_item(item, current_body, low, len(text_value))
        if available and low == 0:
            if page_items:
                result["next_cursor"] = {
                    "item_offset": current_item,
                    "body_offset": current_body,
                }
                break
            raise ValueError("one novel item exceeds the response byte budget")
        page_items.append(entry)
        cursor = _next_cursor(
            current_item, current_body, low, len(text_value), len(included)
        )
        result["next_cursor"] = cursor
        if cursor is not None and int(cursor["item_offset"]) == current_item:
            break
        current_item += 1
        current_body = 0
    if current_item >= len(included):
        result["next_cursor"] = None
    if len(compact_json(result).encode("utf-8")) > response_limit:
        raise ValueError("episode page metadata exceeds the response byte budget")
    return result


def _page_item(
    item: dict[str, object],
    body_offset: int,
    returned_chars: int,
    total_chars: int,
) -> dict[str, object]:
    body = cast(dict[str, object], item["body"])
    text_value = str(body["effective_text"])
    end = body_offset + returned_chars
    span_map = [
        {
            "ordinal": segment["ordinal"],
            "source_start_cp": segment["start_cp"],
            "source_end_cp": segment["end_cp"],
            "effective_start_cp": segment["effective_start_cp"],
            "effective_end_cp": segment["effective_end_cp"],
            "source_sha256": segment["source_sha256"],
            "effective_sha256": segment["effective_sha256"],
        }
        for segment in cast(list[dict[str, object]], body["segments"])
    ]
    result = {key: value for key, value in item.items() if key != "body"}
    result["source_sha256"] = body["source_sha256"]
    result["effective_sha256"] = body["effective_sha256"]
    result["span_map"] = span_map
    result["body_chunk"] = {
        "offset": body_offset,
        "returned_chars": returned_chars,
        "total_chars": total_chars,
        "next_offset": end if end < total_chars else None,
        "complete": end >= total_chars,
        "sha256": body["effective_sha256"],
        "text": text_value[body_offset:end],
    }
    return result


def _next_cursor(
    item_offset: int,
    body_offset: int,
    returned_chars: int,
    item_chars: int,
    total_items: int,
) -> dict[str, int] | None:
    next_body = body_offset + returned_chars
    if next_body < item_chars:
        return {"item_offset": item_offset, "body_offset": next_body}
    if item_offset + 1 < total_items:
        return {"item_offset": item_offset + 1, "body_offset": 0}
    return None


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


def _body_sha256(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _acceptance(value: str) -> str:
    return {"included": "included", "excluded": "excluded", "undecided": "pending"}[
        value
    ]
