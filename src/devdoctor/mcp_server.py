"""Optional local stdio server. Only explicitly declared read operations are exposed."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from devdoctor import __version__, diagnosis, registry
from devdoctor import task_disk as disk
from devdoctor.config import load_app_settings
from devdoctor.ports import RealShell, Shell

if TYPE_CHECKING:
    from mcp.server import Server

# No tool takes a workspace, arbitrary path, command, or cleanup confirmation.
_TOOLS: dict[str, tuple[str, dict[str, object]]] = {
    "diagnose_disk": (
        "Diagnose low disk space or ENOSPC. Return workspace free bytes and the largest "
        "configured findings by kind. Only review findings have reclaim estimates.",
        {},
    ),
    "list_findings": (
        "Scan for up to 20 findings of one kind. Workspace volume comes first.",
        {"kind": {"type": "string", "enum": list(diagnosis.KINDS)}},
    ),
    "get_provider_details": (
        "Describe one shipped provider by ID, without paths or cleanup instructions.",
        {"provider": {"type": "string", "pattern": "^[a-z0-9][a-z0-9-]{0,63}$"}},
    ),
    "compare_disk_usage": (
        "Compare the current workspace with an existing local task-disk baseline ID. "
        "Report measured byte changes and unknown counts without paths.",
        {"baseline": {"type": "string", "maxLength": 64}},
    ),
    "get_capabilities": ("List this server's available read-only tools and version.", {}),
}


def _provider(shell: Shell, provider: str) -> dict[str, object]:
    if not os.environ.get("DEVDOCTOR_PATHS_YAML"):
        for item in registry.load_providers(shell):
            if item.provider_id == provider:
                return {
                    "provider": item.provider_id,
                    "description": item.description,
                    "risk": item.risk.value,
                    "platforms": list(item.platforms),
                }
    raise ValueError("Unknown or private provider")


def _compare(shell: Shell, baseline: str) -> dict[str, object]:
    earlier, after = disk.reread(shell, Path.cwd(), load_app_settings().data_dir, baseline)
    before = earlier.reading
    changes = disk.compare(before, after)
    # Only send aggregates. Even a malformed baseline must not supply free text.
    scope = disk.scope_changes(before, after)
    if not all(type(value) is int for value in scope.values()):
        raise ValueError("Invalid baseline")
    result: dict[str, object] = {"scope_changes": scope}
    for group in disk.GROUPS:
        values = [c.delta_bytes for c in changes if c.measurement.group == group]
        result[group] = {
            "known_delta_bytes": sum(v for v in values if v is not None),
            "unmeasured_items": values.count(None),
        }
    return result


def _dispatch(shell: Shell, name: str, args: dict[str, Any]) -> dict[str, object]:
    match name:
        case "diagnose_disk":
            return diagnosis.diagnose(shell)
        case "list_findings":
            return diagnosis.diagnose(shell, kind=args["kind"], limit=20)
        case "get_provider_details":
            return _provider(shell, args["provider"])
        case "compare_disk_usage":
            return _compare(shell, args["baseline"])
        case "get_capabilities":
            return {"version": __version__, "read_only": True, "tools": list(_TOOLS)}
        case _:
            raise ValueError("Unsupported tool")


def build_server(shell: Shell) -> Server[Any]:
    from mcp import types  # noqa: PLC0415
    from mcp.server import Server  # noqa: PLC0415

    server: Server[Any] = Server("devdoctor", version=__version__)
    lock = asyncio.Lock()

    @server.list_tools()  # type: ignore[no-untyped-call, untyped-decorator]
    async def list_tools() -> list[types.Tool]:
        return [
            types.Tool(
                name=name,
                description=description,
                inputSchema={
                    "type": "object",
                    "properties": fields,
                    "required": list(fields),
                    "additionalProperties": False,
                },
                annotations=types.ToolAnnotations(
                    readOnlyHint=True, destructiveHint=False, idempotentHint=True
                ),
            )
            for name, (description, fields) in _TOOLS.items()
        ]

    @server.call_tool()  # type: ignore[untyped-decorator]
    async def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, object]:
        # Serialize expensive scans. The SDK sends exception messages to the model.
        async with lock:
            try:
                return await asyncio.to_thread(_dispatch, shell, name, arguments)
            except Exception:
                raise ValueError("Read failed. Check the tool and its inputs locally.") from None

    return server


async def _serve() -> None:
    from mcp.server.stdio import stdio_server  # noqa: PLC0415

    server = build_server(RealShell())
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


def main() -> None:
    logging.getLogger("devdoctor").setLevel(logging.CRITICAL + 1)
    try:
        asyncio.run(_serve())
    except ModuleNotFoundError:
        raise SystemExit("Install DevDoctor with the mcp extra to run devdoctor-mcp.") from None
