from __future__ import annotations

import time
import traceback
import uuid
from typing import Any

from novel_api.diagnostics import DiagnosticHolder, event


class DiagnosticMiddleware:
    def __init__(self, app: Any, holder: DiagnosticHolder) -> None:
        self.app = app
        self.holder = holder
        self.inflight = 0

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        logger = self.holder.get("api")
        if logger is None:
            await self.app(scope, receive, send)
            return
        started = time.monotonic()
        incoming = next(
            (
                v
                for k, v in scope.get("headers", [])
                if k.lower() == b"x-novel-trace-id"
            ),
            b"",
        ).decode("ascii", "ignore")
        try:
            trace_id = str(uuid.UUID(incoming))
        except (ValueError, AttributeError):
            trace_id = str(uuid.uuid4())
        request_id = str(uuid.uuid4())
        monitor = self.holder.get("monitor")
        if monitor is not None:
            monitor.begin(request_id, kind="request")
        method_raw = scope.get("method", "")
        method = (
            method_raw
            if method_raw
            in {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"}
            else "OTHER"
        )
        self.inflight += 1
        status = 500
        route = "unmatched"
        common = {"trace_id": trace_id, "request_id": request_id, "method": method}
        event(logger, "request_start", **common, route=route, inflight=self.inflight)

        async def send_logged(message: dict[str, Any]) -> None:
            nonlocal status, route
            if message.get("type") == "http.response.start":
                status = message["status"]
                route_obj = scope.get("route")
                template = getattr(route_obj, "path", None)
                if isinstance(template, str) and template.startswith("/"):
                    route = template
            await send(message)

        try:
            await self.app(scope, receive, send_logged)
        except BaseException as exc:
            frames = traceback.extract_tb(exc.__traceback__)[-8:]
            safe_frames = [
                {
                    "file": f.filename.replace("\\", "/").rsplit("/", 1)[-1],
                    "function": f.name,
                    "line": f.lineno,
                }
                for f in frames
            ]
            event(
                logger,
                "request_exception",
                **common,
                route=route,
                exception_type=type(exc).__name__,
                frames=safe_frames,
            )
            raise
        finally:
            if monitor is not None:
                monitor.finish(request_id)
            self.inflight -= 1
            event(
                logger,
                "request_end",
                **common,
                route=route,
                status=status,
                duration_ms=round((time.monotonic() - started) * 1000, 3),
                inflight=self.inflight,
            )
