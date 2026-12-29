"""Shared error mapping and serialization for integrated Archive routers."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any
from uuid import UUID

from fastapi import HTTPException, Request
from novel_core._internal_archive_classification_models import (
    ClassificationStoreNotInitializedError,
    ClassificationStoreOwnershipError,
    ClassificationStoreSchemaError,
    InternalArchiveClassificationError,
)
from novel_core._internal_archive_curation_models import (
    CurationRecordNotFoundError,
    CurationRevisionConflictError,
    CurationStoreNotInitializedError,
    CurationStoreOwnershipError,
    CurationStoreSchemaError,
    InternalArchiveCurationError,
)
from novel_core._internal_archive_episode_restore_models import (
    EpisodeRestoreStoreNotInitializedError,
    EpisodeRestoreStoreOwnershipError,
    EpisodeRestoreStoreSchemaError,
    InternalArchiveEpisodeRestoreError,
)
from novel_core._internal_archive_post_parse_models import (
    InternalArchivePostParseError,
    PostCaptureNotFoundError,
    PostParseStoreNotInitializedError,
    PostParseStoreOwnershipError,
    PostParseStoreSchemaError,
)
from novel_core._internal_archive_semantic_models import (
    InternalArchiveSemanticError,
    SemanticStoreNotInitializedError,
    SemanticStoreOwnershipError,
    SemanticStoreSchemaError,
)
from novel_core._internal_archive_source_snapshot_models import (
    InternalArchiveSourceSnapshotError,
    SourceSnapshotNotFoundError,
)
from novel_core.errors import VersionConflictError
from novel_core.internal_archive_http_acquisition import HTTPAcquisitionError
from novel_core.internal_archive_local_file_acquisition import LocalFileAcquisitionError
from novel_core.internal_archive_source_store import (
    InternalArchiveStoreError,
    InternalArchiveStoreNotInitializedError,
    InternalArchiveStoreOwnershipError,
    InternalArchiveStoreSchemaError,
    RawArtifactNotFoundError,
)

from novel_api.integrated_archive_service import (
    ArchiveInitializationRequiredError,
    IntegratedArchiveApplicationService,
    IntegratedArchiveScopeError,
    NovelDatabaseScopeMismatchError,
    create_archive_application_service,
)
from novel_api.integrated_project_registry_service import (
    ArchiveGatewayUnavailableError,
)
from novel_api.schemas.common import ErrorEnvelope
from novel_api.serialization import serialize_value

_PREFIX = "/api/v1/integrated-projects/{integrated_project_id}/archive"
ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorEnvelope, "description": "Request or CORE validation failed"},
    404: {
        "model": ErrorEnvelope,
        "description": "Integrated project or scoped resource not found",
    },
    409: {
        "model": ErrorEnvelope,
        "description": "Stale revision or dependency conflict",
    },
    422: {"model": ErrorEnvelope, "description": "Strict request validation failed"},
    503: {
        "model": ErrorEnvelope,
        "description": "Registry, workspace, or backend unavailable",
    },
}


def application_service(
    request: Request, integrated_project_id: UUID, *, require_archive: bool = True
) -> IntegratedArchiveApplicationService:
    return create_archive_application_service(
        request.app.state.settings.data_root,
        integrated_project_id,
        archive_gateway=request.app.state.integrated_project_archive_gateway,
        archive_source_file_roots=request.app.state.archive_source_file_roots,
        require_archive=require_archive,
    )


def run[T](operation: Callable[[], T]) -> T:
    try:
        return operation()
    except HTTPException:
        raise
    except VersionConflictError as error:
        raise HTTPException(status_code=409, detail="VERSION_CONFLICT") from error
    except CurationRevisionConflictError as error:
        raise HTTPException(status_code=409, detail="VERSION_CONFLICT") from error
    except ArchiveInitializationRequiredError as error:
        raise HTTPException(
            status_code=409, detail="ARCHIVE_INITIALIZATION_REQUIRED"
        ) from error
    except ArchiveGatewayUnavailableError as error:
        raise HTTPException(
            status_code=503, detail="ARCHIVE_GATEWAY_UNAVAILABLE"
        ) from error
    except CurationRecordNotFoundError as error:
        raise HTTPException(status_code=404, detail="NOT_FOUND") from error
    except (
        InternalArchiveStoreNotInitializedError,
        PostParseStoreNotInitializedError,
        ClassificationStoreNotInitializedError,
        SemanticStoreNotInitializedError,
        CurationStoreNotInitializedError,
        EpisodeRestoreStoreNotInitializedError,
    ) as error:
        raise HTTPException(
            status_code=409, detail="ARCHIVE_INITIALIZATION_REQUIRED"
        ) from error
    except (HTTPAcquisitionError, LocalFileAcquisitionError) as error:
        raise HTTPException(status_code=400, detail="VALIDATION_ERROR") from error
    except (
        InternalArchiveStoreOwnershipError,
        InternalArchiveStoreSchemaError,
    ) as error:
        raise HTTPException(status_code=503, detail="BACKEND_UNAVAILABLE") from error
    except (
        PostParseStoreOwnershipError,
        PostParseStoreSchemaError,
        ClassificationStoreOwnershipError,
        ClassificationStoreSchemaError,
        SemanticStoreOwnershipError,
        SemanticStoreSchemaError,
        CurationStoreOwnershipError,
        CurationStoreSchemaError,
        EpisodeRestoreStoreOwnershipError,
        EpisodeRestoreStoreSchemaError,
    ) as error:
        raise HTTPException(status_code=503, detail="BACKEND_UNAVAILABLE") from error
    except IntegratedArchiveScopeError as error:
        raise HTTPException(status_code=404, detail="NOT_FOUND") from error
    except NovelDatabaseScopeMismatchError as error:
        raise HTTPException(status_code=409, detail="DEPENDENCY_CONFLICT") from error
    except (PostCaptureNotFoundError, RawArtifactNotFoundError) as error:
        raise HTTPException(status_code=404, detail="NOT_FOUND") from error
    except InternalArchiveSourceSnapshotError as error:
        status_code = 404 if isinstance(error, SourceSnapshotNotFoundError) else 400
        raise HTTPException(
            status_code=status_code,
            detail="NOT_FOUND" if status_code == 404 else "VALIDATION_ERROR",
        ) from error
    except (
        InternalArchiveStoreError,
        InternalArchivePostParseError,
        InternalArchiveClassificationError,
        InternalArchiveSemanticError,
        InternalArchiveCurationError,
        InternalArchiveEpisodeRestoreError,
        ValueError,
    ) as error:
        raise HTTPException(status_code=400, detail="VALIDATION_ERROR") from error
    except sqlite3.DatabaseError as error:
        raise HTTPException(status_code=503, detail="BACKEND_UNAVAILABLE") from error


def response(
    service: IntegratedArchiveApplicationService, result: object
) -> dict[str, object]:
    return {
        "integrated_project_id": service.scope.integrated_project_id,
        "workspace_id": service.scope.workspace_id,
        "project_uuid": service.scope.project_uuid,
        "result": serialize_value(result),
    }


def prefix() -> str:
    return _PREFIX
