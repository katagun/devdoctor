"""Bounded CLI and MCP reports, parity with the portable skill and real stdio."""

import json
import logging
import runpy
import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest
from click.testing import CliRunner
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.memory import create_connected_server_and_client_session

from devdoctor import cli, diagnosis, mcp_server
from devdoctor import task_disk as disk
from devdoctor.config import load_app_settings
from devdoctor.types import AdviceAction, CommandAction, DiskUsage, Entry, Report, Risk
from tests.agent_pilot.workflow import PAYLOAD, PRIVATE, SKILL, Pilot
from tests.conftest import FakeShell
from tests.test_cli import _two_caches
from tests.test_task_disk import _baseline, _file, _provider


def test_diagnose_matches_portable_projection(tmp_path, monkeypatch):
    monkeypatch.delenv("DEVDOCTOR_PATHS_YAML", raising=False)
    action = CommandAction(("remove", PRIVATE))

    def entry(name, risk=Risk.SAFE, path=tmp_path, size=10, actions=(action,)):
        return Entry(
            name,
            PRIVATE,
            path,
            PRIVATE,
            size,
            None,
            risk,
            [PRIVATE],
            DiskUsage(size, None),
            actions,
        )

    report = Report(
        [
            entry("cache", size=30),
            entry("guide", actions=(AdviceAction(PRIVATE),)),
            entry("restricted", Risk.DANGEROUS),
            entry("other", path=None, size=100),
            entry("bad provider", path=tmp_path / "missing"),
            entry("second", Risk.RECLAIMABLE, size=20),
        ],
        datetime.now(UTC),
        PRIVATE,
        "darwin",
        diagnostics=[PRIVATE],
        skipped_paths=[PRIVATE],
    )
    monkeypatch.setattr(diagnosis.discovery, "scan", Mock(return_value=report))
    reporter = runpy.run_path(str(SKILL / "scripts/diagnose.py"))
    expected = reporter["summarize"](json.loads(report.to_json()), tmp_path.stat().st_dev, True)
    result = CliRunner().invoke(cli.build_cli(FakeShell()), ["diagnose", "--json"])
    assert result.exit_code == 0 and PRIVATE not in result.output
    data = json.loads(result.stdout)
    free = data["workspace_free_bytes"]
    assert free > 0
    for finding in data["findings"]:
        ref = finding.pop("review_id")
        assert (ref is not None) == (finding["kind"] == "review")
    assert data == {"schema_version": 1, "workspace_free_bytes": free, **expected}
    assert data["status"] == "partial"
    assert data["unknown_reclaim_estimate_count"] == 4
    assert [f["provider"] for f in data["findings"]] == ["cache", "second", "guide", "restricted"]
    assert diagnosis._volume(tmp_path, tmp_path.stat().st_dev + 1) == "other"
    monkeypatch.setattr(diagnosis.shutil, "disk_usage", Mock(side_effect=OSError(PRIVATE)))
    result = diagnosis.diagnose(FakeShell(), kind="review", limit=20)
    assert result["workspace_free_bytes"] is None
    assert all(row["volume"] == "unknown" for row in result["findings"])
    assert result["findings"][-1]["provider"] is None


def test_custom_catalog_and_errors_stay_local(tmp_path, monkeypatch):
    shell = _two_caches(tmp_path, monkeypatch)
    result = CliRunner().invoke(cli.build_cli(shell), ["diagnose"])
    assert result.exit_code == 0
    assert all(row["provider"] is None for row in json.loads(result.stdout)["findings"])
    assert str(tmp_path) not in result.output
    monkeypatch.setenv("DEVDOCTOR_PATHS_YAML", str(tmp_path / PRIVATE))
    failed = CliRunner().invoke(cli.build_cli(shell), ["diagnose", "--json"])
    assert json.loads(failed.stdout)["reason"] == "scan_failed"
    assert str(tmp_path) not in failed.output


async def test_read_only_server(tmp_path, monkeypatch):
    monkeypatch.delenv("DEVDOCTOR_PATHS_YAML", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "home/.cache/pip").mkdir(parents=True)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "home/.cache"))
    (tmp_path / "home/.cache/pip" / PRIVATE).write_bytes(PAYLOAD)
    shell = FakeShell()
    async with create_connected_server_and_client_session(
        mcp_server.build_server(shell)
    ) as session:
        tools = (await session.list_tools()).tools
        names = {t.name for t in tools}
        assert names == {
            "get_capabilities",
            "diagnose_disk",
            "list_findings",
            "get_provider_details",
            "compare_disk_usage",
        }
        assert all(t.annotations.readOnlyHint and not t.annotations.destructiveHint for t in tools)
        assert all(t.inputSchema["additionalProperties"] is False for t in tools)
        capabilities = (await session.call_tool("get_capabilities", {})).structuredContent
        assert set(capabilities["tools"]) == names and capabilities["read_only"]
        provider = (
            await session.call_tool("get_provider_details", {"provider": "pip-cache"})
        ).structuredContent
        assert set(provider) == {"provider", "risk", "description", "platforms"}
        assert provider["provider"] == "pip-cache"
        rows = await session.call_tool("list_findings", {"kind": "review"})
        assert rows.structuredContent["findings"][0]["provider"] == "pip-cache"
        assert PRIVATE not in str(rows)
        for tool, args in (
            ("clean", {}),
            ("diagnose_disk", {"path": "/"}),
            ("list_findings", {"kind": "invalid"}),
            ("get_provider_details", {"provider": "missing-id"}),
            ("compare_disk_usage", {"baseline": "../bad"}),
        ):
            error = await session.call_tool(tool, args)
            assert error.isError and str(tmp_path) not in str(error)
        monkeypatch.setenv("DEVDOCTOR_PATHS_YAML", str(tmp_path / PRIVATE))
        assert (await session.call_tool("get_provider_details", {"provider": "pip-cache"})).isError
        failure = await session.call_tool("diagnose_disk", {})
        assert failure.structuredContent["status"] == "unavailable" and PRIVATE not in str(failure)


async def test_mcp_compare(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    cache = tmp_path / "cache"
    _provider(tmp_path, monkeypatch, cache)
    monkeypatch.chdir(workspace)
    baseline = _baseline(workspace)
    item = _file(workspace / "build" / PRIVATE, 20000)
    async with create_connected_server_and_client_session(
        mcp_server.build_server(cli.RealShell())
    ) as session:
        result = await session.call_tool("compare_disk_usage", {"baseline": baseline})
        assert result.structuredContent["workspace"]["known_delta_bytes"] == item.stat().st_size > 0
        assert str(tmp_path) not in str(result) and PRIVATE not in str(result)
        folder = load_app_settings().data_dir / "task-snapshots"
        assert list(folder.iterdir()) == [folder / baseline]
        original = disk.scope_changes
        monkeypatch.setattr(disk, "scope_changes", lambda *_: {"overlap_count_before": PRIVATE})
        invalid = await session.call_tool("compare_disk_usage", {"baseline": baseline})
        assert invalid.isError and PRIVATE not in str(invalid)
        monkeypatch.setattr(disk, "scope_changes", original)
        monkeypatch.chdir(tmp_path)
        assert (await session.call_tool("compare_disk_usage", {"baseline": baseline})).isError


async def test_installed_mcp_stdio_and_cli(tmp_path):
    pilot = Pilot(tmp_path)
    expected = json.loads(pilot.run(["devdoctor", "diagnose", "--json"]))
    params = StdioServerParameters(
        command="/usr/bin/env",
        args=[
            "-i",
            *(f"{key}={val}" for key, val in pilot.env.items()),
            str(Path(sys.executable).with_name("devdoctor-mcp")),
        ],
        cwd=pilot.workspace,
    )
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()
        actual = await session.call_tool("diagnose_disk", {})
        pilot.check_redaction(actual.content[0].text)
        data = actual.structuredContent
        # Disk availability can change between the CLI and stdio scans.
        free = data["workspace_free_bytes"]
        assert free > 0 and expected["workspace_free_bytes"] > 0
        assert data == {**expected, "workspace_free_bytes": free}
        more = await session.call_tool("list_findings", {"kind": "review"})
        assert more.structuredContent["findings"] == data["findings"]
        assert [row["provider"] for row in data["findings"]] == ["pip-cache"]
        assert (pilot.cache / PRIVATE).read_bytes() == PAYLOAD


def test_entrypoint(monkeypatch):
    import io

    logger = logging.getLogger("devdoctor")
    monkeypatch.setattr(logger, "level", logger.level)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO()))
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO()))
    mcp_server.main()
    monkeypatch.setitem(sys.modules, "mcp.server.stdio", None)
    with pytest.raises(SystemExit, match="mcp extra"):
        mcp_server.main()
