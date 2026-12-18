"""Fault injection at the boundary between a live operation and its storage."""

import asyncio
import sqlite3
import subprocess
import sys
import threading
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock

import pytest

from devdoctor import cli
from devdoctor.dashboard import (
    build_disk_dashboard_summary,
    disk_dashboard_summary_from_dict,
    disk_dashboard_summary_to_dict,
    filter_disk_dashboard_summary,
)
from devdoctor.types import CleanupOpts, DiskUsage, Entry, Report, Risk, ShellResult
from devdoctor.web import models, routes_clean
from devdoctor.web.cleanup_runner import CleanupRunner
from devdoctor.web.subprocess_stream import run_argv_streaming
from tests.test_agent_interfaces import client, invoke, wait_for
from tests.test_cleanup import _e, _report
from tests.test_cli import _two_caches
from tests.web.test_routes_memory import _memory_client


def _full(backend):
    if backend == "sqlite":
        return sqlite3.OperationalError("database or disk is full")
    return OSError(28, "no space left")


@pytest.mark.parametrize("backend", ["sqlite", "filesystem"])
@pytest.mark.parametrize("rc", [0, 1])
def test_poll_preserves_result_without_history(tmp_path, monkeypatch, backend, rc):
    shell = _two_caches(tmp_path, monkeypatch)
    invoke(shell, "settings", "--storage-backend", backend)
    entry = invoke(shell, "scan", "--provider", "caches")["entries"][0]
    run = AsyncMock(return_value=ShellResult(rc, "", "failed" if rc else ""))
    refresh = Mock()
    monkeypatch.setattr(routes_clean, "run_argv_streaming", run)
    monkeypatch.setattr(routes_clean, "_refresh_providers", refresh)
    with client(shell) as api:
        store = api.app.state.storage
        write = Mock(side_effect=_full(backend))
        monkeypatch.setattr(store, "append_audit_event", write)
        body = {"entry_ids": [entry["id"]], "yes_safe": True}
        plan = api.post("/api/clean/plan", json=body).json()
        response = api.post(
            "/api/clean/jobs", json={**body, "plan_id": plan["plan_id"], "transport": "poll"}
        )
        path = "/api/clean/jobs/" + response.json()["job_id"]
        wait_for(api, path, "awaiting_confirm")
        assert api.post(path + "/confirm", json={"confirmed": True}).status_code == 204
        done = wait_for(api, path, "finished")
        assert done["audit"]["outcome"] == ("failed" if rc else "ok")
        assert done["audit"]["persisted"] is False
        models.FinishedJob.model_validate(done)
        assert store.read_audit_events() == []
        monkeypatch.setattr(store, "read_audit_events", Mock(side_effect=_full(backend)))
        assert api.get(path).json() == done
        assert api.get("/api/clean/jobs/older").status_code == 503
        run.assert_awaited_once()
        write.assert_called_once()
        refresh.assert_not_called()
    assert client(shell).get(path).status_code == 404


@pytest.mark.parametrize("backend", ["sqlite", "filesystem"])
def test_cli_invalidates_even_if_audit_fails(tmp_path, monkeypatch, backend):
    shell = _two_caches(tmp_path, monkeypatch)
    invoke(shell, "settings", "--storage-backend", backend)
    with client(shell) as api:
        entry = api.get("/api/scan").json()["entries"][0]
    store = cli.build_storage()
    assert store.load_disk_dashboard_summary() is not None
    monkeypatch.setattr(cli, "build_storage", lambda *_: store)
    monkeypatch.setattr(store, "append_audit_event", Mock(side_effect=_full(backend)))
    argv = ("rm", "-rf", "--", entry["path"])
    shell.responses[argv] = ShellResult(0, "", "")
    audit = invoke(shell, "clean", "--entry-id", entry["id"], "--yes-safe", "--yes", "--execute")
    assert shell.calls.count(argv) == 1
    assert store.load_disk_dashboard_summary() is None
    assert audit["outcome"] == "ok" and audit["persisted"] is False


@pytest.mark.parametrize(
    "step",
    [
        "write_disk_dashboard_summary",
        "list_disk_snapshots",
        "write_disk_snapshot",
        "prune_auto_disk_snapshots",
    ],
)
def test_disk_scan_survives_sqlite_failure(tmp_path, monkeypatch, step):
    shell = _two_caches(tmp_path, monkeypatch)
    with client(shell) as api:
        broken = Mock(side_effect=_full("sqlite"))
        monkeypatch.setattr(api.app.state.storage, step, broken)
        response = api.get("/api/scan?snapshot=true&snapshot_min_interval_ms=50")
        assert len(response.json()["entries"]) >= 2
        broken.assert_called_once()


@pytest.mark.parametrize(
    "step", ["latest_memory_observation", "write_memory_observation", "prune_memory_observations"]
)
def test_live_memory_survives_sqlite_failure(tmp_path, monkeypatch, step):
    with _memory_client(tmp_path, monkeypatch) as api:
        broken = Mock(side_effect=_full("sqlite"))
        monkeypatch.setattr(api.app.state.storage, step, broken)
        assert api.get("/api/memory").json()["system"]["total_bytes"] > 0
        broken.assert_called_once()


def test_dashboard_counts_unknowns_outside_display_limit():
    rows = [
        Entry(
            "cache",
            str(i),
            None,
            "example",
            i,
            None,
            Risk.SAFE,
            [],
            DiskUsage(i, i if i > 1 else None),
        )
        for i in range(1, 66)
    ]
    rows.append(
        Entry("other", "other", None, "other", 100, None, Risk.SAFE, [], DiskUsage(100, None))
    )
    report = Report(rows, datetime.now(UTC), "test", "linux")
    raw = disk_dashboard_summary_to_dict(build_disk_dashboard_summary(report))
    full = disk_dashboard_summary_from_dict(raw)
    filtered = filter_disk_dashboard_summary(full, frozenset({"cache"}))
    assert full.unknown_reclaimable_entries == 2
    assert filtered.entry_count == 65 and len(filtered.entries) < 65
    assert filtered.unknown_reclaimable_entries == 1
    for total in raw["provider_totals"]:
        total.pop("unknown_reclaimable_entries")
    legacy = disk_dashboard_summary_from_dict(raw)
    assert (
        filter_disk_dashboard_summary(legacy, frozenset({"other"})).unknown_reclaimable_entries == 1
    )


async def test_long_unbroken_command_output():
    chunks = []

    async def receive(stream, text):
        assert stream == "stdout"
        chunks.append(text)

    expected = "a" * 65535 + "€" * 50000
    result = await run_argv_streaming(
        (
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(b'a'*65535+'€'.encode()*50000)",
        ),
        on_chunk=receive,
        timeout=5,
    )
    assert result.returncode == 0
    assert "".join(chunks) == result.stdout == expected


async def test_cancel_before_start_still_finishes_and_is_idempotent():
    runner = CleanupRunner(_report(_e("p", "a", 1)), CleanupOpts(execute=True), polling=True)
    runner._task = asyncio.create_task(runner.run())
    await runner.cancel()
    await runner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(runner._task, timeout=2)
    assert runner.audit["outcome"] == "cancelled"
    assert runner.audit["results"] == []


@pytest.mark.parametrize(
    ("action_id", "target"), [("stop-docker", "docker"), ("stop-llm-runtime", "llm")]
)
def test_inspect_kind_cannot_stop_a_service(tmp_path, monkeypatch, action_id, target):
    import json

    api = _memory_client(tmp_path, monkeypatch)
    shell = api.app.state.shell
    shell.which_table["osascript"] = "osascript"
    shell.run = Mock(return_value=ShellResult(0, "", ""))
    action = {"id": action_id, "target_id": target, "kind": "inspect_browser", "confirmed": True}
    response = api.post("/api/memory/actions", json=action)
    assert response.json()["status"] == "unsupported"
    assert (
        invoke(shell, "memory", "action", "--action", json.dumps(action), "--confirm", code=2)[
            "status"
        ]
        == "unsupported"
    )
    shell.run.assert_not_called()


@pytest.mark.parametrize("failure", [OSError("failed"), subprocess.TimeoutExpired("test", 10)])
def test_memory_action_interruption_is_audited(tmp_path, monkeypatch, failure):
    api = _memory_client(tmp_path, monkeypatch)
    shell = api.app.state.shell
    shell.which_table["osascript"] = "osascript"
    shell.run = Mock(side_effect=failure)
    action = {"id": "stop-docker", "target_id": "docker", "kind": "stop_service", "confirmed": True}
    response = api.post("/api/memory/actions", json=action)
    assert response.json()["status"] == "error"
    assert "before retrying" in response.json()["message"]
    shell.run.assert_called_once()
    (audit,) = api.app.state.storage.read_audit_events()
    assert audit["status"] == "error"


def test_poll_distinguishes_unusable_outcome_from_missing_job(tmp_path, monkeypatch):
    shell = _two_caches(tmp_path, monkeypatch)
    entry = invoke(shell, "scan", "--provider", "caches")["entries"][0]
    monkeypatch.setattr("devdoctor.cleanup_audit.build_event", Mock(side_effect=ValueError))
    with client(shell) as api:
        response = api.post(
            "/api/clean/jobs", json={"transport": "poll", "entry_ids": [entry["id"]]}
        )
        path = "/api/clean/jobs/" + response.json()["job_id"]
        wait_for(api, path, "prompt")
        assert api.post(path + "/cancel").status_code == 204
        assert api.get(path).status_code == 503
        assert api.app.state.runner_registry.active() is None


async def test_slow_audit_does_not_block_or_get_cancelled_on_disconnect():
    started = threading.Event()
    release = threading.Event()

    def slow_write(payload):
        started.set()
        assert release.wait(5)

    store = Mock(append_audit_event=Mock(side_effect=slow_write))
    runner = CleanupRunner(_report(_e("p", "a", 1)), CleanupOpts(execute=True), storage=store)
    runner._task = asyncio.create_task(runner.run())
    await runner.events.get()
    await runner.answer_prompt("a", "n")
    try:
        assert await asyncio.to_thread(started.wait, 2)
        assert not runner._task.done()
        assert runner.events.empty()  # No completion before history is available.
        await runner.cancel()
    finally:
        release.set()
    await runner._task
    assert runner.audit.get("persisted", True)
    store.append_audit_event.assert_called_once()
    assert (await runner.events.get())["event"] == "execute_result"
    done = await runner.events.get()
    assert done["event"] == "done" and done["data"]["persisted"] is True
