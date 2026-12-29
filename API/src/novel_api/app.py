from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from novel_api.config import ApiSettings
from novel_api.diagnostic_middleware import DiagnosticMiddleware
from novel_api.diagnostics import (
    DiagnosticHolder,
    close_logging,
    event,
    get_logger,
    start_logging,
)
from novel_api.errors import install_exception_handlers
from novel_api.integrated_project_archive_gateway import (
    create_archive_read_only_gateway,
)
from novel_api.routes import (
    canon_router,
    characters_router,
    health_router,
    information_router,
    integrated_archive_router,
    integrated_projects_router,
    narrative_router,
    projects_router,
    reader_router,
    relationships_router,
    style_analysis_router,
    timeline_router,
    work_router,
    world_router,
)
from novel_api.routes.authoring import router as authoring_router
from novel_api.routes.views import router as views_router
from novel_api.runtime_monitor import RuntimeMonitor, logger_log_dir
from novel_api.static_files import install_webui_routes
from novel_api.style_analysis.execution import execute_style_job
from novel_api.style_analysis.job_worker import StyleAnalysisWorker
from novel_api.style_analysis.model_client import build_model_client


def create_app(
    settings: ApiSettings,
    *,
    archive_workspace_roots: tuple[Path, ...] | None = None,
) -> FastAPI:
    holder: DiagnosticHolder = {}
    model_client = build_model_client(settings)
    worker = StyleAnalysisWorker(
        data_root=settings.data_root,
        executor=lambda connection, job: execute_style_job(
            connection,
            job,
            model_client=model_client,
            model_provider=settings.style_model_provider
            if model_client is not None
            else None,
            model_id=settings.style_model_id if model_client is not None else None,
        ),
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        instance = start_logging()
        holder["api"] = get_logger("api", instance)
        event(holder["api"], "api_start")
        monitor = RuntimeMonitor(
            holder["api"],
            component="api",
            log_dir=logger_log_dir(holder["api"]),
        )
        try:
            try:
                if await monitor.start():
                    holder["monitor"] = monitor
            except Exception:
                holder.pop("monitor", None)
            worker.start()
            yield
        finally:
            try:
                worker.stop()
            finally:
                try:
                    await monitor.stop()
                finally:
                    event(holder["api"], "api_stop")
                    holder.pop("monitor", None)
                    holder.pop("api", None)
                    close_logging(instance)

    app = FastAPI(lifespan=lifespan)
    app.add_middleware(DiagnosticMiddleware, holder=holder)
    app.state.settings = settings
    selected_archive_roots = settings.archive_workspace_roots
    app.state.integrated_project_archive_gateway = (
        None
        if archive_workspace_roots is None and not selected_archive_roots
        else create_archive_read_only_gateway(
            selected_archive_roots
            if archive_workspace_roots is None
            else archive_workspace_roots
        )
    )
    app.state.archive_source_file_roots = settings.archive_source_file_roots
    app.state.style_analysis_worker = worker
    install_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(projects_router)
    app.include_router(integrated_projects_router)
    app.include_router(integrated_archive_router)
    app.include_router(work_router)
    app.include_router(world_router)
    app.include_router(timeline_router)
    app.include_router(characters_router)
    app.include_router(relationships_router)
    app.include_router(canon_router)
    app.include_router(narrative_router)
    app.include_router(information_router)
    app.include_router(authoring_router)
    app.include_router(reader_router)
    app.include_router(style_analysis_router)
    app.include_router(views_router)
    if settings.webui_dist is not None:
        install_webui_routes(app, settings.webui_dist)

    if settings.dev_cors_origin == "*":
        raise ValueError("development CORS origin cannot be a wildcard")
    if settings.dev_cors_origin is not None:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[settings.dev_cors_origin],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    return app
