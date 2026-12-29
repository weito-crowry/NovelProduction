"""Read and page C1 context through read-only SQLite connections."""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import cast

from novel_core._internal_archive_semantic_models import (
    SemanticContextRelation,
    SemanticContextSnapshot,
    SemanticInputValidationError,
    SemanticStoreOwnershipError,
)


class SemanticC1ContextReader:
    """Resolve parse-run scope and bounded context without writing to C1/B1."""

    def __init__(self, workspace_id: str, source_path: Path, parse_path: Path) -> None:
        self.workspace_id = workspace_id
        self.source_path = source_path
        self.parse_path = parse_path

    @staticmethod
    def _connect(path: Path) -> sqlite3.Connection:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def validate_snapshot_references(
        self,
        project_uuid: str,
        observations: list[tuple[str, int]],
        listing_refs: list[tuple[str, int]],
        candidate_observations: list[tuple[str, int]],
    ) -> dict[tuple[str, int], bool]:
        references = set((*observations, *listing_refs, *candidate_observations))
        run_ids = {run_id for run_id, _ordinal in references}
        runs: dict[str, sqlite3.Row | None] = {}
        for run_id in sorted(run_ids):
            with closing(self._connect(self.parse_path)) as connection:
                runs[run_id] = connection.execute(
                    "SELECT * FROM parse_runs WHERE run_id = ?", (run_id,)
                ).fetchone()
            row = runs[run_id]
            if row is None:
                continue
            if str(row["workspace_id"]) != self.workspace_id:
                raise SemanticStoreOwnershipError(
                    "classification evidence references another internal workspace"
                )
            self._validate_project_capture(int(row["capture_id"]), project_uuid)
        availability: dict[tuple[str, int], bool] = {}
        for run_id, ordinal in references:
            row = runs[run_id]
            if row is None:
                availability[(run_id, ordinal)] = False
                continue
            with closing(self._connect(self.parse_path)) as connection:
                post = connection.execute(
                    "SELECT 1 FROM parsed_posts WHERE run_id = ? AND ordinal = ?",
                    (run_id, ordinal),
                ).fetchone()
            availability[(run_id, ordinal)] = post is not None
        return availability

    def read_context(
        self,
        project_uuid: str,
        parse_run_id: str,
        target_ordinal: int,
        context_window: int,
    ) -> tuple[tuple[SemanticContextSnapshot, ...], dict[str, object], sqlite3.Row]:
        with closing(self._connect(self.parse_path)) as connection:
            parse_run = connection.execute(
                "SELECT * FROM parse_runs WHERE run_id = ?", (parse_run_id,)
            ).fetchone()
            if parse_run is None:
                raise SemanticInputValidationError(
                    "selected C1 parse run was not found in this workspace"
                )
            if str(parse_run["workspace_id"]) != self.workspace_id:
                raise SemanticStoreOwnershipError(
                    "selected C1 parse run belongs to another internal workspace"
                )
            if str(parse_run["page_kind"]) != "thread":
                raise SemanticInputValidationError(
                    "semantic task context requires a C1 thread parse run"
                )
            self._validate_project_capture(int(parse_run["capture_id"]), project_uuid)
            max_row = connection.execute(
                "SELECT MAX(ordinal) FROM parsed_posts WHERE run_id = ?",
                (parse_run_id,),
            ).fetchone()
            max_ordinal = (
                0 if max_row is None or max_row[0] is None else int(max_row[0])
            )
            start = max(1, target_ordinal - context_window)
            stop = max(
                target_ordinal, min(target_ordinal + context_window, max_ordinal)
            )
            rows = connection.execute(
                """SELECT * FROM parsed_posts
                   WHERE run_id = ? AND ordinal BETWEEN ? AND ? ORDER BY ordinal""",
                (parse_run_id, start, stop),
            ).fetchall()
            by_ordinal = {int(row["ordinal"]): row for row in rows}
            contexts: list[SemanticContextSnapshot] = []
            for position, ordinal in enumerate(range(start, stop + 1)):
                row = by_ordinal.get(ordinal)
                relation = (
                    "target"
                    if ordinal == target_ordinal
                    else "before"
                    if ordinal < target_ordinal
                    else "after"
                )
                if row is None:
                    contexts.append(
                        SemanticContextSnapshot(
                            position,
                            cast(SemanticContextRelation, relation),
                            parse_run_id,
                            ordinal,
                            True,
                            "missing_observation",
                            None,
                            None,
                            None,
                            {},
                        )
                    )
                    continue
                body = None if row["body"] is None else str(row["body"])
                encoded = None if body is None else body.encode("utf-8")
                references = connection.execute(
                    """SELECT ordinal, kind, reference_text, url,
                              target_board_key, target_thread_key, target_number
                       FROM parsed_post_references
                       WHERE run_id = ? AND post_ordinal = ? ORDER BY ordinal""",
                    (parse_run_id, ordinal),
                ).fetchall()
                metadata: dict[str, object] = {
                    "number_raw": row["number_raw"],
                    "header_raw": str(row["header_raw"]),
                    "name": row["name_raw"],
                    "trip": row["trip"],
                    "email": row["email"],
                    "datetime_raw": row["datetime_raw"],
                    "datetime_iso": row["datetime_iso"],
                    "uid": row["uid"],
                    "locator": row["locator"],
                    "deleted": bool(row["deleted"]),
                    "body_missing": bool(row["body_missing"]),
                    "references": [dict(item) for item in references],
                }
                contexts.append(
                    SemanticContextSnapshot(
                        position,
                        cast(SemanticContextRelation, relation),
                        parse_run_id,
                        ordinal,
                        False,
                        str(row["body_state"]),
                        None
                        if encoded is None
                        else hashlib.sha256(encoded).hexdigest(),
                        None if encoded is None else len(encoded),
                        None if body is None else len(body),
                        metadata,
                    )
                )
            before_boundary = max(0, context_window - (target_ordinal - 1))
            after_boundary = (
                context_window
                if target_ordinal > max_ordinal
                else max(0, context_window - (max_ordinal - target_ordinal))
            )
            gaps: dict[str, object] = {
                "before_boundary": before_boundary > 0,
                "before_missing_count": before_boundary,
                "after_boundary": after_boundary > 0,
                "after_missing_count": after_boundary,
                "missing_ordinal_count": sum(item.missing for item in contexts),
                "context_window": context_window,
            }
        return tuple(contexts), gaps, parse_run

    def read_context_body(
        self,
        *,
        project_uuid: str,
        context: SemanticContextSnapshot,
        body_offset: int,
        body_chars: int,
    ) -> tuple[str, int | None]:
        with closing(self._connect(self.parse_path)) as connection:
            row = connection.execute(
                "SELECT * FROM parsed_posts WHERE run_id = ? AND ordinal = ?",
                (context.parse_run_id, context.post_ordinal),
            ).fetchone()
            run = connection.execute(
                "SELECT capture_id, workspace_id FROM parse_runs WHERE run_id = ?",
                (context.parse_run_id,),
            ).fetchone()
        if run is None or str(run["workspace_id"]) != self.workspace_id:
            raise SemanticInputValidationError(
                "task context parse run is no longer available in this workspace"
            )
        self._validate_project_capture(int(run["capture_id"]), project_uuid)
        if context.missing:
            if row is not None:
                raise SemanticInputValidationError(
                    "task context source changed after creation"
                )
            return "", None
        if row is None:
            raise SemanticInputValidationError(
                "task context source observation is missing"
            )
        body = None if row["body"] is None else str(row["body"])
        encoded = None if body is None else body.encode("utf-8")
        digest = None if encoded is None else hashlib.sha256(encoded).hexdigest()
        byte_count = None if encoded is None else len(encoded)
        char_count = None if body is None else len(body)
        if (
            str(row["body_state"]) != context.body_state
            or digest != context.body_sha256
            or byte_count != context.body_utf8_bytes
            or char_count != context.body_char_count
        ):
            raise SemanticInputValidationError("task context source digest changed")
        full_body = "" if body is None else body
        page = full_body[body_offset : body_offset + body_chars]
        next_offset = (
            body_offset + len(page)
            if body_offset + len(page) < len(full_body)
            else None
        )
        return page, next_offset

    def _validate_project_capture(self, capture_id: int, project_uuid: str) -> None:
        with closing(self._connect(self.source_path)) as connection:
            row = connection.execute(
                """SELECT s.archive_project_uuid, s.owner_project_uuid
                   FROM source_captures AS c JOIN sources AS s
                     ON s.source_id = c.source_id
                   WHERE c.capture_id = ?""",
                (capture_id,),
            ).fetchone()
        if row is None:
            raise SemanticInputValidationError(
                "C1 parse run source capture was not found in the B1 workspace"
            )
        source_project = row["archive_project_uuid"]
        if source_project is not None and str(source_project) != project_uuid:
            raise SemanticInputValidationError(
                "C1 parse run source belongs to another project"
            )
        owner_project = row["owner_project_uuid"]
        if owner_project is not None and str(owner_project) != project_uuid:
            raise SemanticInputValidationError(
                "C1 parse run source belongs to another integrated project"
            )
