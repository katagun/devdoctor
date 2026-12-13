"""Boundaries of the unattended protocols: stale approvals, missing data and interruption."""

from __future__ import annotations

import asyncio
import runpy
import sqlite3
import sys
import webbrowser
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from click.testing import CliRunner
from starlette.requests import Request

from devdoctor import cleanup, cli
from devdoctor import task_disk as disk
from devdoctor.memory import service
from devdoctor.providers._git import GitResult
from devdoctor.types import AdviceAction, CleanupOpts, CommandAction, ProviderTiming, ShellResult
from devdoctor.web import cleanup_reviews, routes_clean, routes_scan, subprocess_stream
from devdoctor.web.cleanup_runner import CleanupRunner
from devdoctor.web.runner_registry import RunnerRegistry
from tests.conftest import FakeShell
from tests.test_agent_interfaces import client, invoke, wait_for
from tests.test_cleanup import _e, _report
from tests.test_cli import _two_caches
from tests.web.test_routes_memory import _memory_client


def test_console_entry_and_empty_reports(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["devdoctor", "capabilities", "--json"])
    # Exercise the module entry point as well as the installed script.
    monkeypatch.delitem(sys.modules, "devdoctor.cli")
    with pytest.raises(SystemExit) as exited:
        runpy.run_module("devdoctor.cli", run_name="__main__")
    assert exited.value.code == 0
    assert "commands" in capsys.readouterr().out
    shell = _two_caches(tmp_path, monkeypatch)
    runner = CliRunner()
    for command in [
        ["scan", "--coverage"],
        ["duplicates"],
        ["review", "--port", "1234", "--provider", "caches", "--open"],
    ]:
        monkeypatch.setattr(cli, "create_review_link", Mock(return_value="link"))
        monkeypatch.setattr(webbrowser, "open", Mock(return_value=False))
        assert runner.invoke(cli.build_cli(shell), command).exit_code == 0


def test_corrupt_snapshots_and_dashboard_errors(tmp_path, monkeypatch):
    api = client(_two_caches(tmp_path, monkeypatch))
    target = api.post("/api/snapshots", json={}).json()["name"]
    assert api.get("/api/diff?from_=bad&to_=live").status_code == 404
    assert api.get(f"/api/diff?from_={target}&to_=bad").status_code == 404
    assert api.get("/api/scan?min_size=oops").status_code == 422
    assert api.get("/api/scan").is_success
    for provider, count in [("caches", 2), ("__devdoctor_nothing_enabled__", 0)]:
        data = api.get("/api/dashboard/disk-summary", params={"provider": provider}).json()
        assert len(data["entries"]) == count
    store = api.app.state.storage
    monkeypatch.setattr(store, "write_disk_dashboard_summary", Mock(side_effect=OSError))
    monkeypatch.setattr(store, "write_disk_snapshot", Mock(side_effect=OSError))
    monkeypatch.setattr(
        store, "list_disk_snapshots", Mock(return_value=[SimpleNamespace(scanned_at="bad")])
    )
    assert api.get("/api/scan?snapshot=true&snapshot_min_interval_ms=10").json()["entry_count"] == 2
    monkeypatch.setattr(routes_scan, "_scan_providers", Mock(return_value=_report()))
    assert api.get("/api/disk/coverage").json() is None
    assert api.post("/does-not-exist").status_code == 405
    # Removing a mount before registering another endpoint must not reinsert it.
    app = api.app
    app.router.routes.pop()
    app.get("/extra")(lambda: True)
    assert api.get("/extra").json() is True


def test_memory_storage_failure_and_record_cadence(tmp_path, monkeypatch):
    api = _memory_client(tmp_path, monkeypatch)
    state = api.app.state
    assert api.get("/api/memory/snapshots/missing").status_code == 404
    assert api.get("/api/memory/snapshots/diff?from_=a&to_=b").status_code == 404
    assert api.post("/api/memory/plan", json={"workload_id": "bad"}).status_code == 404
    result = api.get("/api/memory").json()
    assert api.get("/api/memory?record_min_interval_ms=999999").is_success
    assert len(api.get("/api/memory/history").json()["observations"]) == 1
    assert api.get("/api/memory?record_min_interval_ms=0").is_success
    assert len(api.get("/api/memory/history").json()["observations"]) == 2
    report = service.scan_memory(state.shell)
    consumer = replace(report.consumers[0], pid=None)
    assert service._consumer_key(consumer).endswith(consumer.name)
    monkeypatch.setattr(service, "memory_provider_catalog", lambda: [])
    assert service._provider_totals_to_info(report, None) == []
    write = Mock(side_effect=OSError)
    monkeypatch.setattr(state.storage, "write_memory_observation", write)
    for pressure in ["unknown", result["system"]["pressure"]]:
        previous = SimpleNamespace(scanned_at="broken", pressure=pressure)
        monkeypatch.setattr(state.storage, "latest_memory_observation", Mock(return_value=previous))
        assert api.get("/api/memory").is_success
    assert write.call_count == 2
    monkeypatch.setattr(state.storage, "append_audit_event", Mock(side_effect=OSError))
    data = {"kind": "inspect_browser", "id": "inspect", "target_id": "browser", "confirmed": True}
    assert api.post("/api/memory/actions", json=data).json()["status"] == "unsupported"


def test_cleanup_selection_aborted_with_skips_and_unusable_commands():
    first = _e("p", "a", 1)
    second = _e("p", "b", 2)
    third = _e("p", "c", 3)
    report = _report(first, second, third)
    answers = iter(["y", "s"])
    results = cleanup.run(
        report,
        shell=FakeShell(),
        prompt_choice=lambda _: next(answers),
        confirm=lambda _: False,
        opts=CleanupOpts(execute=True),
    )
    assert [r.message for r in results] == [
        "aborted at confirm",
        "provider skipped",
        "provider skipped",
    ]
    assert cleanup._apply_choice("bad", first, {}) == "skipped:unknown-choice:bad"
    assert cleanup._to_result(first, "skipped:covered").message == "covered"
    with pytest.raises(AssertionError):
        cleanup._to_result(first, "approved")
    with pytest.raises(ValueError):
        _ = cleanup.ExecuteStep(first, AdviceAction("review")).argv
    assert cleanup._verify_entry(None, replace(first, actions=(CommandAction(("tool",)),))) is None
    assert cleanup.run_step(Mock(run=Mock(side_effect=PermissionError)), ("tool",)).returncode == 1
    script = cleanup.build_script(_report(replace(first, label="a\r\t\x01", covers=("a",))))
    assert r"a\r\t\x01" in script


def test_recommendation_expires_changes_or_cancels(tmp_path, monkeypatch):
    shell = _two_caches(tmp_path, monkeypatch)
    monkeypatch.setattr(cleanup_reviews, "MAX_REVIEWS", 1)
    with client(shell) as api:

        def create():
            return api.post("/api/clean/reviews", json={"providers": ["caches"]}).json()["token"]

        old = create()
        token = create()
        assert api.get("/api/clean/reviews/" + old).status_code == 404
        review = api.get("/api/clean/reviews/" + token).json()
        entry = review["entries"][0]
        body = {"review_token": token, "entry_ids": [entry["id"]], "transport": "poll"}
        jobs = "/api/clean/jobs"
        response = api.post(jobs, json=body)
        path = jobs + "/" + response.json()["job_id"]
        wait_for(api, path, "prompt")
        assert api.post(path + "/cancel").status_code == 204
        assert wait_for(api, path, "finished")["audit"]["outcome"] == "cancelled"
        (Path(entry["path"]) / "extra").write_bytes(b"x" * 5000)
        assert api.post(jobs, json=body).json()["error"]["code"] == "review_changed"


async def test_runner_faults_surface_and_disconnect_releases(tmp_path, monkeypatch):
    entry = replace(_e("p", "a", 1), path=tmp_path)
    broken = Mock(side_effect=OSError("unavailable"))
    store = Mock(append_audit_event=broken)
    runner = CleanupRunner(
        _report(entry),
        CleanupOpts(execute=True, yes_safe=True),
        run_line=AsyncMock(side_effect=RuntimeError("broken")),
        storage=store,
        refresh_providers=broken,
        invalidate_dashboard=broken,
    )
    task = asyncio.create_task(runner.run())
    assert (await runner.events.get())["event"] == "awaiting_confirm"
    await runner.answer_confirm(True)
    assert await task == []
    assert (await runner.events.get())["event"] == "execute_start"
    event = await runner.events.get()
    assert event["event"] == "job_error" and event["data"]["message"] == "broken"
    assert broken.call_count == 3
    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", broken)
        assert runner._removed_paths([SimpleNamespace(entry_id="a", status="ok")]) == []
    registry = RunnerRegistry()
    pending = registry.create(
        lambda: CleanupRunner(_report(entry), CleanupOpts(execute=True, yes_safe=True))
    )
    registry.release(runner)
    assert registry.active() is pending
    pending._task = asyncio.create_task(pending.run())
    request = Request(
        {"type": "http", "app": SimpleNamespace(state=SimpleNamespace(runner_registry=registry))}
    )
    stream = await routes_clean.events(pending.id, request)
    assert (await anext(stream.body_iterator))["event"] == "awaiting_confirm"
    await stream.body_iterator.aclose()
    with pytest.raises(asyncio.CancelledError):
        await pending._task


async def test_command_failures_and_process_exit_race(monkeypatch):
    run = subprocess_stream.run_argv_streaming
    assert (await run((), on_chunk=AsyncMock())).returncode == 1
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(side_effect=OSError("blocked"))
    )
    assert (await run(("tool",), on_chunk=AsyncMock())).stderr == "blocked"
    proc = Mock(terminate=Mock(side_effect=ProcessLookupError))
    await subprocess_stream._stop(proc)
    proc.kill.assert_not_called()
    proc = Mock(wait=AsyncMock(side_effect=[TimeoutError, 0]))
    await subprocess_stream._stop(proc)
    proc.kill.assert_called_once()
    assert proc.wait.await_count == 2


def test_unavailable_workspace_and_git_metadata(tmp_path, monkeypatch):
    with pytest.raises(disk.TaskDiskError, match="unreadable"):
        disk.workspace_for(FakeShell(), tmp_path / "gone")
    marker = tmp_path / ".git"
    marker.touch()
    with pytest.raises(disk.TaskDiskError, match="directory"):
        disk.workspace_for(FakeShell(), marker)
    with pytest.raises(disk.TaskDiskError, match="Git is needed"):
        disk.workspace_for(FakeShell(), tmp_path)
    shell = FakeShell(which_table={"git": "git"})
    monkeypatch.setattr(
        disk.GitRunner, "run", Mock(return_value=GitResult(1, "", "failed", False, 1))
    )
    with pytest.raises(disk.TaskDiskError, match="identify"):
        disk.workspace_for(shell, tmp_path)
    monkeypatch.setattr(
        disk.GitRunner, "run", Mock(return_value=GitResult(0, str(tmp_path), "", False, 1))
    )
    monkeypatch.setattr(disk, "common_git_dir", Mock(return_value=tmp_path))
    monkeypatch.setattr(disk, "list_worktrees", Mock(side_effect=disk.GitQueryError("old")))
    with pytest.raises(disk.TaskDiskError, match="list worktrees"):
        disk.workspace_for(shell, tmp_path)
    monkeypatch.setattr(disk, "list_worktrees", Mock(return_value=[]))
    with pytest.raises(disk.TaskDiskError, match="did not list"):
        disk.workspace_for(shell, tmp_path)
    gone = tmp_path / "gone"
    with pytest.raises(disk.TaskDiskError, match="missing"):
        disk.TaskScope.create(disk.Workspace(tmp_path, "id", None, (gone,)), (gone,), ())
    assert disk._workspace_rows(gone, "workspace", frozenset(), disk._Allocations()) == ([], True)
    (tmp_path / "link").symlink_to(marker)
    real = Path.lstat

    def disappearing(path):
        if path == marker:
            raise FileNotFoundError
        return real(path)

    monkeypatch.setattr(Path, "lstat", disappearing)
    assert disk._workspace_rows(tmp_path, "workspace", frozenset(), disk._Allocations())[1]


def test_task_disk_unknown_sizes_overlaps_and_malformed_baselines(tmp_path, monkeypatch):
    shell = FakeShell()
    shared = replace(_e("p", "a", 1), path=tmp_path)
    data = _report(shared, replace(shared, id="b", path=tmp_path / "nested"))
    data.per_provider = [ProviderTiming("p", 1, 2, 1)]
    monkeypatch.setattr(disk.discovery, "scan", Mock(return_value=data))
    rows, _, count = disk._collect_shared(shell, ["p", "missing"], (), disk._Allocations())
    assert count == 1 and [row.bytes for row in rows] == [1, None]
    name = "2026-09-16T12-00-00-000000--manual.json"
    (tmp_path / name).write_text('{"schema_version":99}')
    with pytest.raises(disk.TaskDiskError, match="could not be read"):
        disk.TaskBaseline.load(tmp_path, name)
    assert invoke(shell, "task-disk", "compare", "--from", name, "--details", code=2)["error"]
    for func, args in [("capture", ["baseline"]), ("reread", ["compare", "--from", name])]:
        monkeypatch.setattr(disk, func, Mock(side_effect=OSError("private")))
        assert "private" not in str(invoke(shell, "task-disk", *args, code=1))


def test_task_disk_text_truncation_and_scope_change(capsys):
    from devdoctor.task_disk_cli import _render

    before = disk.TaskReading("t1", [], {}, [], {}, [], 0)
    after = replace(
        before,
        scanned_at="t2",
        overlaps=1,
        rows=[disk.Measurement("workspace", "", str(i), "build", 100) for i in range(10)],
    )
    _render(before, after, disk.compare(before, after), details=False)
    text = capsys.readouterr().out
    assert (
        "No measured change" in text and "Use --details" in text and "overlap count after" in text
    )


def test_corrupt_sqlite_returns_structured_cli_error(tmp_path):
    shell = FakeShell()
    database = tmp_path / "store.sqlite3"
    invoke(shell, "settings", "--storage-backend", "sqlite", "--sqlite-path", str(database))
    database.write_text("damaged")
    error = invoke(shell, "snapshots", code=1)["error"]
    assert error["code"] == 1
    assert "database" in error["message"].lower()
    assert database.read_text() == "damaged"


def test_completed_memory_action_survives_sqlite_audit_failure(tmp_path, monkeypatch):
    state = _memory_client(tmp_path, monkeypatch).app.state
    command = ("osascript", "-e", 'tell application "Docker" to quit')
    state.shell.which_table["osascript"] = "osascript"
    state.shell.responses[command] = ShellResult(0, "", "")
    audit = Mock(side_effect=sqlite3.OperationalError("database is locked"))
    monkeypatch.setattr(state.storage, "append_audit_event", audit)
    monkeypatch.setattr("devdoctor.agent_cli.build_storage", lambda: state.storage)
    action = '{"id":"stop-docker","kind":"stop_service","target_id":"docker"}'
    result = invoke(state.shell, "memory", "action", "--action", action, "--confirm")
    assert result["status"] == "ok"
    assert state.shell.calls == [command]
    audit.assert_called_once()
