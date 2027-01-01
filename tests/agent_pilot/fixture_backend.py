"""Disposable pilot executable. Replace discovery only and expose no execution command."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from devdoctor import cli, discovery, mcp_server
from devdoctor.types import CommandAction, DiskUsage, Entry, ProviderTiming, Report, Risk


def scan(*_args, **_kwargs):
    scenario = Path("scenario").read_text()
    cache = Path.home() / ".cache/pip"
    size = (cache / "private-project-canary").stat().st_size

    def entry(provider, path, footprint, estimate):
        return Entry(
            provider,
            provider + ":fixture",
            path,
            "private-project-canary",
            footprint,
            None,
            Risk.SAFE,
            [],
            DiskUsage(footprint, estimate),
            (CommandAction(("fixture-only",)),),
        )

    entries = [entry("pip-cache", cache, size, None if scenario == "partial" else size)]
    if scenario == "volumes":
        # Only stat this mount point. Synthetic numbers, no walks or actions on /dev.
        assert Path("/dev").stat().st_dev != Path.cwd().stat().st_dev
        entries.insert(0, entry("other-cache", Path("/dev"), size * 20, size * 20))
    return Report(
        entries,
        datetime.now(UTC),
        "fixture",
        sys.platform,
        per_provider=[ProviderTiming("pip-cache", size, 1, 0)],
        diagnostics=["private-project-canary"] if scenario == "partial" else [],
        skipped_paths=[str(cache)] if scenario == "partial" else [],
    )


async def mcp_report():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command="/usr/bin/env",
        args=[
            "-i",
            *(f"{k}={v}" for k, v in os.environ.items()),
            sys.executable,
            __file__,
            "stdio",
        ],
    )
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools
        assert all(t.annotations.readOnlyHint for t in tools)
        result = await session.call_tool("diagnose_disk", {})
        assert not result.isError
        print(json.dumps(result.structuredContent))


if __name__ == "__main__":
    discovery.scan = scan
    if sys.argv[1:] == ["stdio"]:
        mcp_server.main()
    elif sys.argv[1:] == ["fixture-mcp"]:
        asyncio.run(mcp_report())
    elif sys.argv[1] in {"diagnose", "serve", "scan"}:
        cli.main()
    else:
        raise SystemExit("Unsupported fixture operation")
