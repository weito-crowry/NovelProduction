"""Public internal-store entry point for importing preserved legacy history."""

from __future__ import annotations

from typing import Any, cast

from novel_core._internal_archive_source_store_legacy import (
    _LegacyHistoryStore,
    import_legacy_source_history,
)
from novel_core._internal_archive_source_store_support import (
    InternalArchiveStoreError,
    LegacyFetchRecordInput,
    LegacySourceHistoryImportResult,
    LegacySourceSeedInput,
)


class _InternalArchiveSourceStoreLegacyMixin:
    _read_only: bool

    def import_legacy_source_history(
        self,
        *,
        backup_set_id: str,
        archive_project_uuid: str,
        source_database_sha256: str,
        source_seeds: tuple[LegacySourceSeedInput, ...],
        fetch_records: tuple[LegacyFetchRecordInput, ...],
        fetch_source_bindings: dict[int, int],
    ) -> LegacySourceHistoryImportResult:
        """Import immutable rows using only explicit fetch-to-seed links."""
        if self._read_only:
            raise InternalArchiveStoreError(
                "legacy history cannot be imported through a read-only store"
            )
        return import_legacy_source_history(
            cast(_LegacyHistoryStore, cast(Any, self)),
            backup_set_id=backup_set_id,
            archive_project_uuid=archive_project_uuid,
            source_database_sha256=source_database_sha256,
            source_seeds=source_seeds,
            fetch_records=fetch_records,
            fetch_source_bindings=fetch_source_bindings,
        )
