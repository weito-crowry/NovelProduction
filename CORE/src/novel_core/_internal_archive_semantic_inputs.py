"""Read-only projection of C1 observations and C2-A classification evidence."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import cast

from novel_core._internal_archive_semantic_context import SemanticC1ContextReader
from novel_core._internal_archive_semantic_models import (
    SemanticContextSnapshot,
    SemanticInputValidationError,
    SemanticStoreNotInitializedError,
    SemanticStoreOwnershipError,
    SemanticStoreSchemaError,
)

_SOURCE_DATABASE = "source-store.sqlite3"
_PARSE_DATABASE = "post-parse.sqlite3"
_CLASSIFICATION_DATABASE = "post-classification.sqlite3"


class SemanticTaskInputReader:
    """Resolve task input through SQLite read-only connections only."""

    def __init__(
        self,
        root: Path,
        workspace_id: str,
        source_path: Path,
        parse_path: Path,
        classification_path: Path,
    ) -> None:
        self.root = root
        self.workspace_id = workspace_id
        self.source_path = source_path
        self.parse_path = parse_path
        self.classification_path = classification_path
        self.context_reader = SemanticC1ContextReader(
            workspace_id, source_path, parse_path
        )

    @classmethod
    def open(cls, workspace_root: Path) -> SemanticTaskInputReader:
        try:
            root = Path(workspace_root).expanduser().resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise SemanticStoreNotInitializedError(
                "the internal Archive workspace was not found"
            ) from error
        if not root.is_dir():
            raise SemanticStoreNotInitializedError(
                "the internal Archive workspace was not found"
            )
        paths = tuple(
            root / name
            for name in (_SOURCE_DATABASE, _PARSE_DATABASE, _CLASSIFICATION_DATABASE)
        )
        if any(not path.is_file() or path.is_symlink() for path in paths):
            raise SemanticStoreNotInitializedError(
                "B1 source, C1 parse, and C2-A classification stores are required"
            )
        source_path, parse_path, classification_path = paths
        source_workspace = cls._workspace_id(source_path, "workspace_metadata")
        parse_workspace = cls._workspace_id(parse_path, "parse_workspace_metadata")
        classification_workspace = cls._workspace_id(
            classification_path, "classification_workspace_metadata"
        )
        if len({source_workspace, parse_workspace, classification_workspace}) != 1:
            raise SemanticStoreOwnershipError(
                "B1, C1, and C2-A stores must share an internal workspace"
            )
        cls._require_version(source_path, (3, 4), "B1 source")
        cls._require_version(parse_path, 1, "C1 parse")
        cls._require_version(classification_path, 1, "C2-A classification")
        return cls(
            root,
            source_workspace,
            source_path,
            parse_path,
            classification_path,
        )

    @staticmethod
    def _connect(path: Path) -> sqlite3.Connection:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    @classmethod
    def _workspace_id(cls, path: Path, table: str) -> str:
        with closing(cls._connect(path)) as connection:
            try:
                row = connection.execute(
                    f"SELECT workspace_id FROM {table} WHERE singleton = 1"
                ).fetchone()
            except sqlite3.DatabaseError as error:
                raise SemanticStoreSchemaError(
                    f"workspace identity is missing from {path.name}"
                ) from error
        if row is None or not isinstance(row["workspace_id"], str):
            raise SemanticStoreSchemaError(
                f"workspace identity is invalid in {path.name}"
            )
        return str(row["workspace_id"])

    @classmethod
    def _require_version(
        cls, path: Path, version: int | tuple[int, ...], label: str
    ) -> None:
        with closing(cls._connect(path)) as connection:
            row = connection.execute("PRAGMA user_version").fetchone()
        supported = (version,) if isinstance(version, int) else version
        if row is None or int(row[0]) not in supported:
            raise SemanticStoreSchemaError(f"{label} schema version is unsupported")

    def build_subject_input(
        self,
        *,
        project_uuid: str,
        classification_run_id: str,
        subject_key: str,
        context_window: int,
    ) -> tuple[dict[str, object], tuple[SemanticContextSnapshot, ...]]:
        with closing(self._connect(self.classification_path)) as connection:
            run = connection.execute(
                "SELECT * FROM classification_runs WHERE run_id = ?",
                (classification_run_id,),
            ).fetchone()
            if run is None:
                raise SemanticInputValidationError(
                    "classification run was not found in this workspace"
                )
            if str(run["workspace_id"]) != self.workspace_id:
                raise SemanticStoreOwnershipError(
                    "classification run belongs to another internal workspace"
                )
            if str(run["project_uuid"]) != project_uuid:
                raise SemanticInputValidationError(
                    "classification run belongs to another project"
                )
            subject = connection.execute(
                """SELECT * FROM classification_posts
                   WHERE run_id = ? AND subject_key = ?""",
                (classification_run_id, subject_key),
            ).fetchone()
            if subject is None:
                raise SemanticInputValidationError(
                    "subject_key was not found in the selected classification run"
                )
            observation_rows = connection.execute(
                """SELECT parse_run_id, post_ordinal, role, reason
                   FROM classification_post_observations
                   WHERE run_id = ? AND subject_key = ?
                   ORDER BY parse_run_id, post_ordinal""",
                (classification_run_id, subject_key),
            ).fetchall()
            listing_rows = connection.execute(
                """SELECT * FROM classification_listings WHERE run_id = ?
                   ORDER BY article_parse_run_id, article_post_ordinal""",
                (classification_run_id,),
            ).fetchall()
            related_listings: list[dict[str, object]] = []
            for listing in listing_rows:
                candidates = connection.execute(
                    """SELECT * FROM classification_listing_candidates
                       WHERE run_id = ? AND article_parse_run_id = ?
                         AND article_post_ordinal = ?
                       ORDER BY candidate_ordinal""",
                    (
                        classification_run_id,
                        listing["article_parse_run_id"],
                        listing["article_post_ordinal"],
                    ),
                ).fetchall()
                if str(listing["subject_key"] or "") != subject_key and not any(
                    str(candidate["subject_key"]) == subject_key
                    for candidate in candidates
                ):
                    continue
                candidate_evidence: list[dict[str, object]] = []
                for candidate in candidates:
                    matching = connection.execute(
                        """SELECT * FROM matching_candidates
                           WHERE run_id = ? AND article_parse_run_id = ?
                             AND article_post_ordinal = ? AND candidate_ordinal = ?""",
                        (
                            run["matching_run_id"],
                            listing["article_parse_run_id"],
                            listing["article_post_ordinal"],
                            candidate["candidate_ordinal"],
                        ),
                    ).fetchone()
                    candidate_evidence.append(
                        {
                            "candidate_ordinal": int(candidate["candidate_ordinal"]),
                            "subject_key": str(candidate["subject_key"]),
                            "mechanical_status": str(candidate["mechanical_status"]),
                            "matching_evidence_available": matching is not None,
                            "evidence": {}
                            if matching is None
                            else _json_value(str(matching["evidence_json"])),
                            "observations": []
                            if matching is None
                            else _json_value(str(matching["observations_json"])),
                        }
                    )
                related_listings.append(
                    {
                        "article_parse_run_id": str(listing["article_parse_run_id"]),
                        "article_post_ordinal": int(listing["article_post_ordinal"]),
                        "resolution": str(listing["resolution"]),
                        "reason": str(listing["reason"]),
                        "subject_key": None
                        if listing["subject_key"] is None
                        else str(listing["subject_key"]),
                        "selected_candidate_ordinal": listing[
                            "selected_candidate_ordinal"
                        ],
                        "candidates": candidate_evidence,
                    }
                )

        ref_availability = self.context_reader.validate_snapshot_references(
            project_uuid,
            [
                (str(item["parse_run_id"]), int(item["post_ordinal"]))
                for item in observation_rows
            ],
            [
                _reference(item["article_parse_run_id"], item["article_post_ordinal"])
                for item in related_listings
            ],
            _candidate_observation_refs(related_listings),
        )
        observations = []
        for item in observation_rows:
            reference = (str(item["parse_run_id"]), int(item["post_ordinal"]))
            observations.append(
                {
                    "parse_run_id": reference[0],
                    "post_ordinal": reference[1],
                    "role": str(item["role"]),
                    "reason": str(item["reason"]),
                    "available": ref_availability.get(reference, False),
                }
            )
        for listing in related_listings:
            listing_reference = _reference(
                listing["article_parse_run_id"], listing["article_post_ordinal"]
            )
            listing["article_available"] = ref_availability.get(
                listing_reference, False
            )
            for candidate in cast(list[dict[str, object]], listing["candidates"]):
                refs = candidate.get("observations", [])
                if not isinstance(refs, list):
                    continue
                for ref in refs:
                    if (
                        isinstance(ref, dict)
                        and "parse_run_id" in ref
                        and "post_ordinal" in ref
                    ):
                        reference = _reference(ref["parse_run_id"], ref["post_ordinal"])
                        ref["available"] = ref_availability.get(reference, False)
        context, context_gaps, parse_run = self.context_reader.read_context(
            project_uuid,
            str(subject["selected_parse_run_id"]),
            int(subject["selected_post_ordinal"]),
            context_window,
        )
        subject_snapshot: dict[str, object] = {
            "subject_key": subject_key,
            "thread_identity": _optional_json(str(subject["thread_identity_json"])),
            "original_number": subject["original_number"],
            "selected_parse_run_id": str(subject["selected_parse_run_id"]),
            "selected_post_ordinal": int(subject["selected_post_ordinal"]),
            "actor_status": str(subject["actor_status"]),
            "actor_reason": str(subject["actor_reason"]),
            "listing_status": str(subject["listing_status"]),
            "listing_reason": str(subject["listing_reason"]),
            "work_belonging": str(subject["work_belonging"]),
            "post_kind": str(subject["post_kind"]),
            "acceptance": str(subject["acceptance"]),
            "hold_reason": subject["hold_reason"],
            "observations": observations,
            "related_listings_and_candidates": related_listings,
        }
        return (
            {
                "project_uuid": project_uuid,
                "classification_run": {
                    "run_id": classification_run_id,
                    "input_fingerprint": str(run["input_fingerprint"]),
                    "rules_version": str(run["rules_version"]),
                    "status": str(run["status"]),
                    "article_coverage": str(run["article_coverage"]),
                },
                "classification_post": subject_snapshot,
                "context_window": context_gaps,
                "selected_parse": {
                    "parse_run_id": str(parse_run["run_id"]),
                    "page_kind": str(parse_run["page_kind"]),
                    "status": str(parse_run["status"]),
                    "parser_status": str(parse_run["parser_status"]),
                    "title": parse_run["title"],
                },
            },
            context,
        )

    def validate_run(self, project_uuid: str, classification_run_id: str) -> None:
        with closing(self._connect(self.classification_path)) as connection:
            row = connection.execute(
                "SELECT workspace_id, project_uuid "
                "FROM classification_runs WHERE run_id = ?",
                (classification_run_id,),
            ).fetchone()
        if row is None:
            raise SemanticInputValidationError(
                "classification run was not found in this workspace"
            )
        if str(row["workspace_id"]) != self.workspace_id:
            raise SemanticStoreOwnershipError(
                "classification run belongs to another internal workspace"
            )
        if str(row["project_uuid"]) != project_uuid:
            raise SemanticInputValidationError(
                "classification run belongs to another project"
            )


def _json_value(value: str) -> object:
    try:
        return json.loads(value)
    except json.JSONDecodeError as error:
        raise SemanticStoreSchemaError("C2-A evidence JSON is invalid") from error


def _optional_json(value: str) -> object:
    if not value:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError as error:
        raise SemanticStoreSchemaError("C2-A snapshot JSON is invalid") from error


def _candidate_observation_refs(
    listings: list[dict[str, object]],
) -> list[tuple[str, int]]:
    references: list[tuple[str, int]] = []
    for listing in listings:
        candidates = listing.get("candidates")
        if not isinstance(candidates, list):
            raise SemanticStoreSchemaError("C2-A listing candidates are invalid")
        for candidate in candidates:
            if not isinstance(candidate, dict):
                raise SemanticStoreSchemaError("C2-A listing candidate is invalid")
            observations = candidate.get("observations", [])
            if not isinstance(observations, list):
                raise SemanticStoreSchemaError(
                    "C2-A candidate observations are invalid"
                )
            for observation in observations:
                if not isinstance(observation, dict):
                    raise SemanticStoreSchemaError(
                        "C2-A candidate observation is invalid"
                    )
                if (
                    "parse_run_id" not in observation
                    or "post_ordinal" not in observation
                ):
                    raise SemanticStoreSchemaError(
                        "C2-A candidate reference is incomplete"
                    )
                references.append(
                    _reference(observation["parse_run_id"], observation["post_ordinal"])
                )
    return references


def _reference(run_id: object, ordinal: object) -> tuple[str, int]:
    if (
        not isinstance(run_id, str)
        or not isinstance(ordinal, int)
        or isinstance(ordinal, bool)
        or ordinal < 1
    ):
        raise SemanticStoreSchemaError("C2-A C1 observation reference is invalid")
    return run_id, ordinal
