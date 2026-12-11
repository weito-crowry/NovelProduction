from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO, cast

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

_ERROR_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_-]{0,63}$", re.ASCII)


def _safe_error_code(value: Any) -> int | str | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and _ERROR_CODE_PATTERN.fullmatch(value):
        return value
    return None


def _payload(result: Any) -> dict[str, Any] | None:
    structured = getattr(result, "structuredContent", None)
    if structured is None:
        structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        return structured

    for item in getattr(result, "content", ()):
        text = getattr(item, "text", None)
        if not isinstance(text, str):
            continue
        try:
            value = json.loads(text)
        except TypeError, json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


def _error_code_from_payload(payload: dict[str, Any] | None) -> int | str | None:
    if not payload:
        return None
    error = payload.get("error")
    if not isinstance(error, dict):
        return None
    return _safe_error_code(error.get("code"))


def _error_code_from_exception(error: Exception) -> int | str | None:
    for nested in _exception_leaves(error):
        protocol_error = getattr(nested, "error", None)
        if protocol_error is not None:
            code = _safe_error_code(getattr(protocol_error, "code", None))
            if code is not None:
                return code
    return None


def _exception_leaves(error: BaseException) -> list[BaseException]:
    if isinstance(error, BaseExceptionGroup):
        return [leaf for child in error.exceptions for leaf in _exception_leaves(child)]
    return [error]


def _is_timeout(error: BaseException) -> bool:
    return any(isinstance(nested, TimeoutError) for nested in _exception_leaves(error))


def _is_tool_error(result: Any) -> bool:
    value = getattr(result, "isError", None)
    if value is None:
        value = getattr(result, "is_error", False)
    return value is True


async def probe_stdio(
    *,
    api_url: str,
    timeout_seconds: float,
    command: str | None = None,
    args: Sequence[str] | None = None,
    cwd: str | Path | None = None,
) -> dict[str, Any]:
    """Probe a separate local MCP stdio child and return only safe metadata."""
    phase = "launch"
    tool_count = 0
    if timeout_seconds <= 0:
        return {
            "outcome": "unavailable",
            "phase": phase,
            "exception_type": "ValueError",
        }

    server_command = command or sys.executable
    server_args = (
        list(args)
        if args is not None
        else ["-m", "novel_mcp.mcp_server", "--api-url", api_url]
    )
    parameters = StdioServerParameters(
        command=server_command,
        args=server_args,
        cwd=str(cwd) if cwd is not None else None,
    )

    try:
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as errlog:
            async with stdio_client(parameters, errlog=cast(TextIO, errlog)) as (
                read,
                write,
            ):
                async with ClientSession(
                    read,
                    write,
                    read_timeout_seconds=timeout_seconds,
                ) as session:
                    phase = "initialize"
                    await asyncio.wait_for(
                        session.initialize(), timeout=timeout_seconds
                    )

                    phase = "tools/list"
                    listed = await asyncio.wait_for(
                        session.list_tools(), timeout=timeout_seconds
                    )
                    tools = getattr(listed, "tools", ())
                    tool_count = len(tools)
                    if not any(
                        getattr(tool, "name", None) == "project_list" for tool in tools
                    ):
                        return {
                            "outcome": "tool_missing",
                            "phase": phase,
                            "tool_count": tool_count,
                        }

                    phase = "project_list"
                    result = await asyncio.wait_for(
                        session.call_tool("project_list", {}),
                        timeout=timeout_seconds,
                    )

                    payload = _payload(result)
                    if _is_tool_error(result) or (
                        isinstance(payload, dict) and payload.get("ok") is False
                    ):
                        response: dict[str, Any] = {
                            "outcome": "tool_error",
                            "phase": phase,
                            "tool_count": tool_count,
                        }
                        error_code = _error_code_from_payload(payload)
                        if error_code is not None:
                            response["error_code"] = error_code
                        return response

                    if not isinstance(payload, dict) or payload.get("ok") is not True:
                        return {
                            "outcome": "invalid_result",
                            "phase": phase,
                            "tool_count": tool_count,
                        }

        return {
            "outcome": "ok",
            "phase": "complete",
            "tool_count": tool_count,
        }
    except Exception as error:
        if _is_timeout(error):
            return {
                "outcome": "timeout",
                "phase": phase,
                "tool_count": tool_count,
                "timeout_seconds": timeout_seconds,
            }
        response = {
            "outcome": "jsonrpc_error"
            if phase == "project_list" and _error_code_from_exception(error) is not None
            else "unavailable"
            if phase == "launch"
            else "error",
            "phase": phase,
            "tool_count": tool_count,
            "exception_type": type(error).__name__,
        }
        error_code = _error_code_from_exception(error)
        if error_code is not None:
            response["error_code"] = error_code
        return response


async def _run_cli(api_url: str, timeout_seconds: float) -> dict[str, Any]:
    return await probe_stdio(api_url=api_url, timeout_seconds=timeout_seconds)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run a bounded local read-only NovelProduction MCP probe."
    )
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--timeout-seconds", type=float, default=5.0)
    args = parser.parse_args(argv)
    result = asyncio.run(_run_cli(args.api_url, args.timeout_seconds))
    print(json.dumps(result, separators=(",", ":")))
    return 0 if result["outcome"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
