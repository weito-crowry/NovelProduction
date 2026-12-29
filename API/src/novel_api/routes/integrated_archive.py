"""All integrated Archive REST routers under one FastAPI boundary."""

from fastapi import APIRouter

from novel_api.routes.integrated_archive_classification import (
    router as classification_router,
)
from novel_api.routes.integrated_archive_curation import router as curation_router
from novel_api.routes.integrated_archive_snapshots import router as snapshots_router
from novel_api.routes.integrated_archive_sources import router as sources_router

router = APIRouter()
router.include_router(sources_router)
router.include_router(classification_router)
router.include_router(curation_router)
router.include_router(snapshots_router)
