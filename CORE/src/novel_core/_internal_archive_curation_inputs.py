"""Read-only C1, C2-A, and C2-B projections for curation decisions."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from novel_core._internal_archive_classification_models import ClassificationRunRecord
from novel_core._internal_archive_curation_models import CurationInputValidationError
from novel_core._internal_archive_semantic_context import SemanticC1ContextReader
from novel_core._internal_archive_semantic_inputs import SemanticTaskInputReader
from novel_core._internal_archive_semantic_models import (
    SemanticStoreNotInitializedError,
    SemanticStoreOwnershipError,
    SemanticStoreSchemaError,
)
from novel_core._internal_archive_semantic_schema import (
    validate_schema as validate_semantic_schema,
)
from novel_core.internal_archive_classification_store import (
    InternalArchiveClassificationStore,
)
from novel_core.internal_archive_semantic_task_store import (
    InternalArchiveSemanticTaskStore,
)

_SEMANTIC_DATABASE = "post-semantic-tasks.sqlite3"


class _ReadOnlyClassificationStore(InternalArchiveClassificationStore):
    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            f"{self.database_path.as_uri()}?mode=ro", uri=True, timeout=5.0
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection


class _ReadOnlySemanticTaskStore(InternalArchiveSemanticTaskStore):
    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            f"{self.database_path.as_uri()}?mode=ro", uri=True, timeout=5.0
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection


class CurationInputReader:
    """Expose upstream snapshots through mode=ro SQLite connections only."""

    def __init__(
        self,
        root: Path,
        workspace_id: str,
        classification_store: _ReadOnlyClassificationStore,
        semantic_store: _ReadOnlySemanticTaskStore,
        context_reader: SemanticC1ContextReader,
    ) -> None:
        self.root = root
        self.workspace_id = workspace_id
        self.classification_store = classification_store
        self.semantic_store = semantic_store
        self.context_reader = context_reader

    @classmethod
    def open(cls, workspace_root: Path) -> CurationInputReader:
        base = SemanticTaskInputReader.open(workspace_root)
        semantic_path = base.root / _SEMANTIC_DATABASE
        if not semantic_path.is_file() or semantic_path.is_symlink():
            raise SemanticStoreNotInitializedError(
                "B1, C1, C2-A, and C2-B stores are required for curation"
            )
        try:
            with closing(_connect_readonly(semantic_path)) as connection:
                row = connection.execute(
                    "SELECT workspace_id FROM semantic_workspace_metadata "
                    "WHERE singleton = 1"
                ).fetchone()
                if row is None or str(row["workspace_id"]) != base.workspace_id:
                    raise SemanticStoreOwnershipError(
                        "C2-B belongs to another internal workspace"
                    )
                validate_semantic_schema(connection)
        except SemanticStoreOwnershipError, SemanticStoreSchemaError:
            raise
        except sqlite3.DatabaseError as error:
            raise SemanticStoreSchemaError(
                "the C2-B semantic task database could not be opened read-only"
            ) from error
        return cls(
            base.root,
            base.workspace_id,
            _ReadOnlyClassificationStore(base.root, base.workspace_id),
            _ReadOnlySemanticTaskStore(base.root, base.workspace_id),
            base.context_reader,
        )

    def get_classification_run(
        self, project_uuid: str, classification_run_id: str
    ) -> ClassificationRunRecord:
        result = self.classification_store.get_classification_run(
            classification_run_id, project_uuid
        )
        if result is None:
            raise CurationInputValidationError(
                "classification run was not found in this project and workspace"
            )
        if result.workspace_id != self.workspace_id:
            raise CurationInputValidationError(
                "classification run belongs to another internal workspace"
            )
        return result


def _connect_readonly(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection
