from __future__ import annotations

import argparse
import asyncio
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from novel_mcp.api_client import ApiClient
from novel_mcp.config import McpSettings, resolve_settings
from novel_mcp.diagnostics import TRACE_ID, event
from novel_mcp.integrated_archive_tool_descriptions import (
    INTEGRATED_ARCHIVE_TOOL_DESCRIPTIONS,
)
from novel_mcp.integrated_archive_tools import register_integrated_archive_tools
from novel_mcp.phase1_tools import register_phase1_tools
from novel_mcp.phase2_tool_descriptions import PHASE2_TOOL_DESCRIPTIONS
from novel_mcp.phase2_tools import register_phase2_tools
from novel_mcp.phase3_tool_descriptions import PHASE3_TOOL_DESCRIPTIONS
from novel_mcp.phase3_tools import register_phase3_tools
from novel_mcp.project_tool_descriptions import PROJECT_TOOL_DESCRIPTIONS
from novel_mcp.project_tools import register_project_tools
from novel_mcp.runtime_monitor import RuntimeMonitor
from novel_mcp.style_analysis_tool_descriptions import (
    STYLE_ANALYSIS_TOOL_DESCRIPTIONS,
)
from novel_mcp.style_analysis_tools import register_style_analysis_tools
from novel_mcp.tool_descriptions import TOOL_DESCRIPTIONS
from novel_mcp.tool_support import Handler

PROJECT_TOOL_NAMES = frozenset(PROJECT_TOOL_DESCRIPTIONS)
PHASE1_TOOL_NAMES = frozenset(TOOL_DESCRIPTIONS)
PHASE2_TOOL_NAMES = frozenset(PHASE2_TOOL_DESCRIPTIONS)
PHASE3_TOOL_NAMES = frozenset(PHASE3_TOOL_DESCRIPTIONS)
STYLE_ANALYSIS_TOOL_NAMES = frozenset(STYLE_ANALYSIS_TOOL_DESCRIPTIONS)
INTEGRATED_ARCHIVE_TOOL_NAMES = frozenset(INTEGRATED_ARCHIVE_TOOL_DESCRIPTIONS)
ALL_TOOL_NAMES = (
    PROJECT_TOOL_NAMES
    | PHASE1_TOOL_NAMES
    | PHASE2_TOOL_NAMES
    | PHASE3_TOOL_NAMES
    | STYLE_ANALYSIS_TOOL_NAMES
    | INTEGRATED_ARCHIVE_TOOL_NAMES
)


class NovelMCPServer(MCPServer):
    def __init__(self, *args: Any, api_client: ApiClient, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._api_client = api_client
        self._closed = False
        self._diagnostic_logger = api_client.logger
        self._monitor: RuntimeMonitor = api_client.monitor

    async def start_monitor(self) -> bool:
        try:
            return await self._monitor.start()
        except Exception:
            return False

    async def aclose(self) -> None:
        if not self._closed:
            try:
                await self._monitor.stop()
            except Exception:
                pass
            event(self._diagnostic_logger, "mcp_stop", phase="closing")
            try:
                await self._api_client.aclose()
            finally:
                self._closed = True

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Any = None
    ) -> Any:
        trace_id = str(uuid.uuid4())
        token = TRACE_ID.set(trace_id)
        started = time.monotonic()
        registered_names = self.tool_names()
        safe_tool_name = name if name in registered_names else "unknown"
        monitor_id = self._monitor.begin(kind="tool") if self._monitor.enabled else None
        self._diagnostic_inflight = getattr(self, "_diagnostic_inflight", 0) + 1
        event(
            self._diagnostic_logger,
            "tool_start",
            tool=safe_tool_name,
            trace_id=trace_id,
            inflight=self._diagnostic_inflight,
        )
        outcome: dict[str, Any] = {"result": "success"}
        try:
            result = await super().call_tool(name, arguments, context)
            structured = getattr(result, "structured_content", None)
            if isinstance(structured, dict) and structured.get("ok") is False:
                error = structured.get("error")
                code = error.get("code") if isinstance(error, dict) else None
                known_codes = {
                    "NOT_FOUND",
                    "PROJECT_NOT_FOUND",
                    "VALIDATION_ERROR",
                    "VERSION_CONFLICT",
                    "DEPENDENCY_CONFLICT",
                    "ARCHIVE_GATEWAY_UNAVAILABLE",
                    "ARCHIVE_INITIALIZATION_REQUIRED",
                    "BACKEND_UNAVAILABLE",
                    "INTERNAL_ERROR",
                    "RESPONSE_TOO_LARGE",
                    "DATABASE_BUSY",
                    "ORDER_CONFLICT",
                }
                outcome.update(
                    result="domain_error",
                    error_code=(
                        code
                        if isinstance(code, str) and code in known_codes
                        else "UNKNOWN"
                    ),
                )
            return result
        except asyncio.CancelledError:
            outcome["result"] = "cancel"
            raise
        except Exception as exc:
            outcome.update(result="exception", exception_type=type(exc).__name__)
            raise
        finally:
            if monitor_id is not None:
                self._monitor.finish(monitor_id)
            self._diagnostic_inflight -= 1
            event(
                self._diagnostic_logger,
                "tool_end",
                tool=safe_tool_name,
                trace_id=trace_id,
                duration_ms=round((time.monotonic() - started) * 1000, 3),
                inflight=self._diagnostic_inflight,
                **outcome,
            )
            TRACE_ID.reset(token)

    def tool_names(self) -> frozenset[str]:
        return frozenset(tool.name for tool in self._tool_manager.list_tools())


Registrar = Callable[..., None]


def create_server(
    settings: McpSettings,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> NovelMCPServer:
    client = ApiClient(settings, transport=transport)
    server = NovelMCPServer("novel-production", version="0.1.0", api_client=client)
    descriptions = {
        **PROJECT_TOOL_DESCRIPTIONS,
        **TOOL_DESCRIPTIONS,
        **PHASE2_TOOL_DESCRIPTIONS,
        **PHASE3_TOOL_DESCRIPTIONS,
        **STYLE_ANALYSIS_TOOL_DESCRIPTIONS,
        **INTEGRATED_ARCHIVE_TOOL_DESCRIPTIONS,
    }

    def register(
        name: str, handler: Handler, *, read_only: bool, destructive: bool
    ) -> None:
        server.add_tool(
            handler,
            name=name,
            description=descriptions[name],
            annotations=ToolAnnotations(
                read_only_hint=read_only,
                destructive_hint=destructive,
                open_world_hint=False,
            ),
            structured_output=True,
        )

    try:
        register_project_tools(client, register)
        register_phase1_tools(client, register)
        register_phase2_tools(client, register)
        register_phase3_tools(client, register)
        register_style_analysis_tools(client, register)
        register_integrated_archive_tools(client, register)
    except Exception:
        asyncio.run(server.aclose())
        raise
    return server


def parser() -> argparse.ArgumentParser:
    value = argparse.ArgumentParser()
    value.add_argument("--api-url")
    return value


async def _run(server: NovelMCPServer) -> None:
    event(server._diagnostic_logger, "mcp_start")
    try:
        await server.start_monitor()
        await server.run_stdio_async()
    finally:
        await server.aclose()


def main(argv: list[str] | None = None) -> None:
    args = parser().parse_args(argv)
    server = create_server(resolve_settings(args.api_url))
    asyncio.run(_run(server))


if __name__ == "__main__":
    main()
