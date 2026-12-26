from __future__ import annotations

from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator


class IntegratedProjectCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    novel_slug: str | None = None
    archive_root_path: Path | None = None
    archive_project_uuid: UUID | None = None

    @model_validator(mode="after")
    def validate_references(self) -> IntegratedProjectCreateRequest:
        has_archive_path = self.archive_root_path is not None
        has_archive_uuid = self.archive_project_uuid is not None
        if has_archive_path != has_archive_uuid:
            raise ValueError(
                "archive_root_path and archive_project_uuid must be supplied together"
            )
        if self.novel_slug is None and not has_archive_path:
            raise ValueError("at least one project reference is required")
        return self


class IntegratedProjectAttachNovelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    novel_slug: str


class IntegratedProjectAttachArchiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    archive_root_path: Path
    archive_project_uuid: UUID


class ArchiveWorkspaceMoveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    archive_root_path: Path


class IntegratedProjectResponse(BaseModel):
    integrated_project_id: UUID
    novel_slug: str | None
    archive_workspace_id: UUID | None
    archive_project_uuid: UUID | None
    created_at: str
    updated_at: str


class IntegratedProjectListResponse(BaseModel):
    projects: list[IntegratedProjectResponse]


class ArchiveWorkspaceMoveResponse(BaseModel):
    archive_workspace_id: UUID
