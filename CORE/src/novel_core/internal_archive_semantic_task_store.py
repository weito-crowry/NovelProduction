"""Versioned storage for semantic task requests and immutable result revisions."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from novel_core._internal_archive_semantic_models import (
    SemanticConfidence,
    SemanticInputValidationError,
    SemanticPostKind,
    SemanticResult,
    SemanticResultDraft,
    SemanticResultReceipt,
    SemanticStoreNotInitializedError,
    SemanticStoreOwnershipError,
    SemanticStoreSchemaError,
    SemanticTaskDraft,
    SemanticTaskReceipt,
    SemanticTaskSummary,
    SemanticWorkBelonging,
)
from novel_core._internal_archive_semantic_schema import create_schema, validate_schema

_DATABASE_NAME = "post-semantic-tasks.sqlite3"


class InternalArchiveSemanticTaskStore:
    """Persist C2-B task snapshots separately from the read-only C1/C2-A stores."""

    def __init__(self, root: Path, workspace_id: str) -> None:
        self.root = root
        self.database_path = root / _DATABASE_NAME
        self.workspace_id = workspace_id

    @classmethod
    def initialize(
        cls, workspace_root: Path, workspace_id: str
    ) -> InternalArchiveSemanticTaskStore:
        root = Path(workspace_root).expanduser().resolve(strict=True)
        database_path = root / _DATABASE_NAME
        if database_path.exists() or database_path.is_symlink():
            return cls.open(root, workspace_id)
        created = False
        try:
            with database_path.open("xb"):
                created = True
            store = cls(root, workspace_id)
            with closing(store._connect()) as connection:
                connection.execute("BEGIN EXCLUSIVE")
                create_schema(connection, workspace_id)
                connection.commit()
        except BaseException:
            if created:
                database_path.unlink(missing_ok=True)
            raise
        return cls.open(root, workspace_id)

    @classmethod
    def open(
        cls, workspace_root: Path, workspace_id: str
    ) -> InternalArchiveSemanticTaskStore:
        try:
            root = Path(workspace_root).expanduser().resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise SemanticStoreNotInitializedError(
                "the internal Archive workspace was not found"
            ) from error
        database_path = root / _DATABASE_NAME
        if not database_path.is_file() or database_path.is_symlink():
            raise SemanticStoreNotInitializedError(
                "the semantic task store was not explicitly initialized"
            )
        store = cls(root, workspace_id)
        try:
            with closing(store._connect()) as connection:
                row = connection.execute(
                    "SELECT workspace_id FROM semantic_workspace_metadata "
                    "WHERE singleton = 1"
                ).fetchone()
                if row is None or str(row["workspace_id"]) != workspace_id:
                    raise SemanticStoreOwnershipError(
                        "the semantic task store belongs to another workspace"
                    )
                validate_schema(connection)
        except SemanticStoreOwnershipError, SemanticStoreSchemaError:
            raise
        except sqlite3.DatabaseError as error:
            raise SemanticStoreSchemaError(
                "the semantic task database could not be opened"
            ) from error
        return store

    def save_tasks(
        self, drafts: tuple[SemanticTaskDraft, ...]
    ) -> tuple[SemanticTaskReceipt, ...]:
        receipts: list[SemanticTaskReceipt] = []
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            for draft in drafts:
                input_json = _json(draft.input)
                row = connection.execute(
                    "SELECT * FROM semantic_tasks WHERE task_fingerprint = ?",
                    (draft.task_fingerprint,),
                ).fetchone()
                if row is None:
                    cursor = connection.execute(
                        """INSERT INTO semantic_tasks (
                               workspace_id, project_uuid, classification_run_id,
                               subject_key, task_fingerprint, agent_profile,
                               rubric_version, contract_version, context_window,
                               input_json, created_at
                           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            self.workspace_id,
                            draft.project_uuid,
                            draft.classification_run_id,
                            draft.subject_key,
                            draft.task_fingerprint,
                            draft.agent_profile,
                            draft.rubric_version,
                            draft.contract_version,
                            draft.context_window,
                            input_json,
                            _now(),
                        ),
                    )
                    if cursor.lastrowid is None:
                        raise SemanticStoreSchemaError(
                            "semantic task insert returned no ID"
                        )
                    task_id = cursor.lastrowid
                    for item in draft.context:
                        connection.execute(
                            """INSERT INTO semantic_task_context (
                                   task_id, position, relation, parse_run_id,
                                   post_ordinal, missing, body_state, body_sha256,
                                   body_utf8_bytes, body_char_count, metadata_json
                               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                task_id,
                                item.position,
                                item.relation,
                                item.parse_run_id,
                                item.post_ordinal,
                                int(item.missing),
                                item.body_state,
                                item.body_sha256,
                                item.body_utf8_bytes,
                                item.body_char_count,
                                _json(item.metadata),
                            ),
                        )
                    reused = False
                else:
                    _assert_same_task(row, draft, input_json, self.workspace_id)
                    task_id = int(row["task_id"])
                    reused = True
                latest = connection.execute(
                    "SELECT MAX(revision) FROM semantic_results WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
                receipts.append(
                    SemanticTaskReceipt(
                        task_id,
                        draft.project_uuid,
                        draft.classification_run_id,
                        draft.subject_key,
                        draft.task_fingerprint,
                        draft.agent_profile,
                        draft.rubric_version,
                        draft.context_window,
                        None if latest is None or latest[0] is None else int(latest[0]),
                        reused,
                    )
                )
            connection.commit()
        return tuple(receipts)

    def get_task(self, task_id: int) -> tuple[sqlite3.Row, tuple[sqlite3.Row, ...]]:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM semantic_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            if row is None:
                raise SemanticInputValidationError("semantic task was not found")
            contexts = tuple(
                connection.execute(
                    """SELECT * FROM semantic_task_context WHERE task_id = ?
                       ORDER BY position""",
                    (task_id,),
                ).fetchall()
            )
        return row, contexts

    def latest_result_revision(self, task_id: int) -> int | None:
        with closing(self._connect()) as connection:
            latest = connection.execute(
                "SELECT MAX(revision) FROM semantic_results WHERE task_id = ?",
                (task_id,),
            ).fetchone()
        return None if latest is None or latest[0] is None else int(latest[0])

    def list_tasks(
        self,
        project_uuid: str,
        classification_run_id: str,
        *,
        limit: int,
        offset: int,
    ) -> tuple[int, tuple[SemanticTaskSummary, ...]]:
        with closing(self._connect()) as connection:
            total_row = connection.execute(
                """SELECT COUNT(*) FROM semantic_tasks
                   WHERE project_uuid = ? AND classification_run_id = ?""",
                (project_uuid, classification_run_id),
            ).fetchone()
            rows = connection.execute(
                """SELECT t.*,
                          (SELECT MAX(r.revision) FROM semantic_results AS r
                           WHERE r.task_id = t.task_id) AS latest_result_revision
                   FROM semantic_tasks AS t
                   WHERE t.project_uuid = ? AND t.classification_run_id = ?
                   ORDER BY t.task_id LIMIT ? OFFSET ?""",
                (project_uuid, classification_run_id, limit, offset),
            ).fetchall()
        summaries: list[SemanticTaskSummary] = []
        for row in rows:
            payload = _json_object(str(row["input_json"]))
            post = payload.get("classification_post")
            baseline = post if isinstance(post, dict) else {}
            summaries.append(
                SemanticTaskSummary(
                    int(row["task_id"]),
                    str(row["project_uuid"]),
                    str(row["classification_run_id"]),
                    str(row["subject_key"]),
                    str(row["task_fingerprint"]),
                    str(row["agent_profile"]),
                    str(row["rubric_version"]),
                    int(row["context_window"]),
                    str(baseline.get("actor_status", "unknown")),
                    str(baseline.get("listing_status", "unknown")),
                    None
                    if row["latest_result_revision"] is None
                    else int(row["latest_result_revision"]),
                    str(row["created_at"]),
                )
            )
        return (0 if total_row is None else int(total_row[0]), tuple(summaries))

    def get_task_scope(
        self,
        project_uuid: str,
        classification_run_id: str,
        task_ids: tuple[int, ...],
    ) -> dict[int, tuple[sqlite3.Row, tuple[sqlite3.Row, ...]]]:
        result: dict[int, tuple[sqlite3.Row, tuple[sqlite3.Row, ...]]] = {}
        for task_id in task_ids:
            row, contexts = self.get_task(task_id)
            if (
                str(row["project_uuid"]) != project_uuid
                or str(row["classification_run_id"]) != classification_run_id
            ):
                raise SemanticInputValidationError(
                    "semantic task belongs to another project or classification run"
                )
            result[task_id] = (row, contexts)
        return result

    def save_results(
        self, drafts: tuple[SemanticResultDraft, ...]
    ) -> tuple[SemanticResultReceipt, ...]:
        receipts: list[SemanticResultReceipt] = []
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            for draft in drafts:
                task = connection.execute(
                    "SELECT * FROM semantic_tasks WHERE task_id = ?", (draft.task_id,)
                ).fetchone()
                if task is None or (
                    str(task["project_uuid"]) != draft.project_uuid
                    or str(task["classification_run_id"]) != draft.classification_run_id
                    or str(task["task_fingerprint"]) != draft.task_fingerprint
                    or str(task["agent_profile"]) != draft.agent_profile
                    or str(task["rubric_version"]) != draft.rubric_version
                ):
                    raise SemanticInputValidationError(
                        "semantic result task identity does not match its project "
                        "and run"
                    )
                existing = connection.execute(
                    """SELECT result_id, revision FROM semantic_results
                       WHERE task_id = ? AND result_fingerprint = ?""",
                    (draft.task_id, draft.result_fingerprint),
                ).fetchone()
                if existing is not None:
                    receipts.append(
                        SemanticResultReceipt(
                            int(existing["result_id"]),
                            draft.task_id,
                            draft.classification_run_id,
                            draft.task_fingerprint,
                            draft.result_fingerprint,
                            int(existing["revision"]),
                            True,
                        )
                    )
                    continue
                revision_row = connection.execute(
                    "SELECT COALESCE(MAX(revision), 0) + 1 FROM semantic_results "
                    "WHERE task_id = ?",
                    (draft.task_id,),
                ).fetchone()
                revision = 1 if revision_row is None else int(revision_row[0])
                cursor = connection.execute(
                    """INSERT INTO semantic_results (
                           task_id, project_uuid, classification_run_id,
                           task_fingerprint, result_fingerprint, revision,
                           work_belonging, work_reason, post_kind, kind_reason,
                           evidence_json, confidence, hold_reason, actor_label,
                           agent_profile, provider, model, rubric_version, created_at
                       ) VALUES (
                           ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                       )""",
                    (
                        draft.task_id,
                        draft.project_uuid,
                        draft.classification_run_id,
                        draft.task_fingerprint,
                        draft.result_fingerprint,
                        revision,
                        draft.work_belonging,
                        draft.work_reason,
                        draft.post_kind,
                        draft.kind_reason,
                        _json(draft.evidence_refs),
                        draft.confidence,
                        draft.hold_reason,
                        draft.actor_label,
                        draft.agent_profile,
                        draft.provider,
                        draft.model,
                        draft.rubric_version,
                        _now(),
                    ),
                )
                if cursor.lastrowid is None:
                    raise SemanticStoreSchemaError(
                        "semantic result insert returned no ID"
                    )
                receipts.append(
                    SemanticResultReceipt(
                        cursor.lastrowid,
                        draft.task_id,
                        draft.classification_run_id,
                        draft.task_fingerprint,
                        draft.result_fingerprint,
                        revision,
                        False,
                    )
                )
            connection.commit()
        return tuple(receipts)

    def list_results(
        self,
        project_uuid: str,
        classification_run_id: str,
        *,
        task_id: int | None,
        limit: int,
        offset: int,
    ) -> tuple[int, tuple[SemanticResult, ...]]:
        parameters: list[object] = [project_uuid, classification_run_id]
        where = "r.project_uuid = ? AND r.classification_run_id = ?"
        if task_id is not None:
            where += " AND r.task_id = ?"
            parameters.append(task_id)
        with closing(self._connect()) as connection:
            total_row = connection.execute(
                f"SELECT COUNT(*) FROM semantic_results AS r WHERE {where}", parameters
            ).fetchone()
            rows = connection.execute(
                f"""SELECT r.*, t.subject_key FROM semantic_results AS r
                    JOIN semantic_tasks AS t ON t.task_id = r.task_id
                    WHERE {where}
                    ORDER BY r.task_id, r.revision LIMIT ? OFFSET ?""",
                [*parameters, limit, offset],
            ).fetchall()
        results = tuple(_result_from_row(row) for row in rows)
        return (0 if total_row is None else int(total_row[0]), results)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            f"{self.database_path.as_uri()}?mode=rw", uri=True, timeout=5.0
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection


def _assert_same_task(
    row: sqlite3.Row,
    draft: SemanticTaskDraft,
    input_json: str,
    workspace_id: str,
) -> None:
    if (
        str(row["workspace_id"]) != workspace_id
        or str(row["project_uuid"]) != draft.project_uuid
        or str(row["classification_run_id"]) != draft.classification_run_id
        or str(row["subject_key"]) != draft.subject_key
        or str(row["agent_profile"]) != draft.agent_profile
        or str(row["rubric_version"]) != draft.rubric_version
        or str(row["contract_version"]) != draft.contract_version
        or int(row["context_window"]) != draft.context_window
        or str(row["input_json"]) != input_json
    ):
        raise SemanticStoreSchemaError("semantic task fingerprint collision")


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _json_object(value: str) -> dict[str, object]:
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as error:
        raise SemanticStoreSchemaError("semantic task input JSON is invalid") from error
    if not isinstance(parsed, dict):
        raise SemanticStoreSchemaError("semantic task input is not an object")
    return cast(dict[str, object], parsed)


def _result_from_row(row: sqlite3.Row) -> SemanticResult:
    try:
        evidence = json.loads(str(row["evidence_json"]))
    except json.JSONDecodeError as error:
        raise SemanticStoreSchemaError(
            "semantic result evidence JSON is invalid"
        ) from error
    if not isinstance(evidence, list) or not all(
        isinstance(item, dict) for item in evidence
    ):
        raise SemanticStoreSchemaError(
            "semantic result evidence must be an object list"
        )
    return SemanticResult(
        int(row["result_id"]),
        int(row["task_id"]),
        str(row["project_uuid"]),
        str(row["classification_run_id"]),
        str(row["subject_key"]),
        str(row["task_fingerprint"]),
        str(row["result_fingerprint"]),
        int(row["revision"]),
        cast(SemanticWorkBelonging, str(row["work_belonging"])),
        str(row["work_reason"]),
        cast(SemanticPostKind, str(row["post_kind"])),
        str(row["kind_reason"]),
        tuple(cast(dict[str, object], item) for item in evidence),
        None
        if row["confidence"] is None
        else cast(SemanticConfidence, str(row["confidence"])),
        None if row["hold_reason"] is None else str(row["hold_reason"]),
        str(row["actor_label"]),
        str(row["agent_profile"]),
        None if row["provider"] is None else str(row["provider"]),
        None if row["model"] is None else str(row["model"]),
        str(row["rubric_version"]),
        str(row["created_at"]),
    )


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
