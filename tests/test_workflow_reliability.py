"""Regression scenarios from the v0.11 workstation review. All targets are disposable."""

import asyncio
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from devdoctor import cleanup, cleanup_audit, coverage, diagnosis, review
from devdoctor.memory import discovery, serde
from devdoctor.planning import preview_data
from devdoctor.ports import RealShell
from devdoctor.storage.filesystem import FilesystemStorage
from devdoctor.storage.sqlite import SQLiteStorage
from devdoctor.subprocess_stream import OUTPUT_LIMIT, OutputTail
from devdoctor.types import AdviceAction, CleanupOpts, CommandAction, DeletePathAction, ShellResult
from devdoctor.web import routes_clean
from devdoctor.web.cleanup_runner import EVENT_CAPACITY, CleanupRunner
from tests.conftest import FakeShell
from tests.test_agent_interfaces import client, invoke
from tests.test_cleanup import _e, _report


def test_review_tracks_the_reported_finding_across_larger_rows(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()

    def scan(*args):
        return _report(
            _e("cache", "big", 10, actions=(AdviceAction("keep"),)),
            _e("cache", "other", 9, actions=(AdviceAction("keep"),)),
            replace(_e("cache", "wanted", 2, actions=(DeletePathAction(cache),)), path=cache),
        )

    monkeypatch.setattr(diagnosis.discovery, "scan", scan)
    monkeypatch.setattr(routes_clean, "_review_scan", scan)
    shell = FakeShell()
    found = invoke(shell, "diagnose")["findings"][0]
    ref = found["review_id"]
    assert len(ref) == 64 and found["volume"] == "workspace"
    body = {"providers": ["cache"], "review_ids": [ref]}
    with client(shell) as api:
        resp = api.post("/api/clean/reviews", json=body)
        assert resp.status_code == 201 and resp.json()["review_ids"] == [ref]
        url = "/api/clean/reviews/" + resp.json()["token"]
        assert [r["id"] for r in api.get(url).json()["entries"]] == ["wanted"]
        conn = Mock()
        monkeypatch.setattr(review.http.client, "HTTPConnection", Mock(return_value=conn))
        command = ("review", "--port", "8731", "--provider", "cache", "--review-id", ref)
        conn.getresponse.return_value = Mock(status=201, read=Mock(return_value=resp.content))
        assert invoke(shell, *command)["url"].endswith(resp.json()["token"])
        assert json.loads(conn.request.call_args.args[2]) == body
        conn.getresponse.return_value.read.return_value = json.dumps({"token": "a" * 32})
        assert "verify" in str(invoke(shell, *command, code=1))
        cache.rename(tmp_path / "original")
        cache.mkdir()
        assert api.post("/api/clean/reviews", json=body).status_code == 409
        conn.getresponse.return_value.status = 409
        assert "changed" in str(invoke(shell, *command, code=1))
        assert api.app.state.runner_registry.active() is None


def test_recheck_group_after_parent_redirection(tmp_path):
    for name in ("first", "second"):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "file").touch()
    parent = tmp_path / "current"
    parent.symlink_to(tmp_path / "first")

    def entry():
        return _e(
            "cache",
            "group",
            5,
            actions=(
                DeletePathAction(tmp_path / "first"),
                DeletePathAction(parent / "file", False),
            ),
        )

    def plan(row):
        return preview_data(_report(row), yes_safe=True, allow_dangerous=False)["plan_id"]

    old = entry()
    parent.unlink()
    parent.symlink_to(tmp_path / "second")
    assert plan(entry()) != plan(old)
    assert cleanup._verify_entry(None, old).kind.value == "changed"
    assert (tmp_path / "second/file").exists()
    assert (tmp_path / "first/file").exists()


def test_target_changed_between_group_actions(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.touch()
    row = _e(
        "cache", "group", 1, actions=(CommandAction(("fake",)), DeletePathAction(target, False))
    )
    steps = cleanup._run_actions(row)
    assert next(steps).argv == ("fake",)
    target.rename(tmp_path / "previous")
    target.touch()
    with pytest.raises(StopIteration) as done:
        steps.send(ShellResult(0, "", ""))
    assert "changed" in done.value.value[0]
    monkeypatch.setattr(Path, "lstat", Mock(side_effect=PermissionError))
    assert DeletePathAction(target).changed()


def test_volume_scope_excludes_unrelated_and_unknown_entries(tmp_path, monkeypatch):
    local = tmp_path / "local"
    remote = tmp_path / "other"
    for directory in (local, remote):
        directory.mkdir()
        (directory / "cache").touch()
    local_entry = replace(_e("cache", "a", 2), path=local / "cache")
    remote_entry = replace(_e("cache", "b", 19), path=remote / "cache")
    unknown = replace(_e("cache", "c", 8), path=None)
    original = Path.stat

    def stat(path, *args, **kwargs):
        if path.is_relative_to(remote):
            return SimpleNamespace(st_dev=-7, st_mode=0)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    rows = [local_entry, remote_entry, unknown, replace(local_entry, path=tmp_path / "gone")]
    result = coverage.summarise(rows, tmp_path, disk_usage=lambda _: (20, 8, 12))
    assert result.classified_bytes == 2 and result.ratio == 0.25

    def measure(entries):
        sample = cleanup_audit.Measurement()
        sample.start(cleanup.preview(_report(*entries), CleanupOpts(yes_safe=True)).plan)
        return sample

    for selected in (
        [unknown],
        [local_entry, remote_entry],
        [rows[-1]],
        [replace(remote_entry, path=remote)],
    ):
        sample = measure(selected)
        assert sample.before is None and sample.finish() is None
    sample = measure([remote_entry])
    assert sample.before is not None
    sample.device = 1000000000
    assert sample.finish() is None
    sample = measure([local_entry])
    local.rename(tmp_path / "moved")
    assert sample.finish() is not None
    monkeypatch.setattr(cleanup_audit.shutil, "disk_usage", Mock(side_effect=OSError))
    assert sample.finish() is None


def test_noisy_real_command_keeps_only_tail():
    code = "import sys;print('a'*2000000);print('b'*2000000+'end',file=sys.stderr);sys.exit(4)"
    result = cleanup.run_step(RealShell(), (sys.executable, "-c", code))
    assert result.returncode == 4 and result.stderr.endswith("end\n")
    for output in (result.stdout, result.stderr):
        assert output.startswith("[earlier output truncated]") and len(output) < OUTPUT_LIMIT + 40
    steps = cleanup._run_actions(_e("cache", "large", 1))
    next(steps)
    with pytest.raises(StopIteration) as stopped:
        steps.send(result)
    message = stopped.value.value[0]
    assert message.endswith("end") and len(message) < cleanup.MAX_ERROR_CHARS + 40
    tail = OutputTail()
    tail.append("x" * (OUTPUT_LIMIT + 1))
    assert tail.length == OUTPUT_LIMIT


async def test_slow_subscriber_cannot_block_terminal_event():
    runner = CleanupRunner(report=_report(), opts=CleanupOpts())
    for _ in range(3 * EVENT_CAPACITY):
        await runner._emit({"event": "execute_progress", "data": {"chunk": "text"}})
    async with asyncio.timeout(1):
        await runner._emit({"event": "prompt"})
        await runner._emit({"event": "done"})
    events = [runner.events.get_nowait()["event"] for _ in range(runner.events.qsize())]
    assert len(events) == EVENT_CAPACITY and events[-2:] == ["prompt", "done"]
    runner.subscribed.set()
    request = Mock()
    request.app.state.runner_registry.active.return_value = runner
    with pytest.raises(HTTPException) as exc:
        await routes_clean.events(runner.id, request)
    assert exc.value.status_code == 409


@pytest.mark.parametrize("backend", ["sqlite", "filesystem"])
def test_lookup_one_job_without_bulk_history(tmp_path, backend, monkeypatch):
    store = (
        FilesystemStorage(data_dir=tmp_path)
        if backend == "filesystem"
        else SQLiteStorage(tmp_path / "test.db")
    )
    monkeypatch.setattr(store, "read_audit_events", Mock(side_effect=AssertionError))
    assert store.find_cleanup("missing") is None
    for i in range(2):
        store.append_audit_event({"job_id": "old", "type": "cleanup", "at": "2026", "n": i})
    if backend == "filesystem":
        with store.audit_path().open("ab") as f:
            f.write(b"\xff\n42\n")
        store.audit_path().rename(tmp_path / "audit.1.jsonl")
    else:
        with store._connect() as conn:
            conn.execute(
                "INSERT INTO audit_events(at,type,payload_json) VALUES('2027','cleanup','{')"
            )
    store.append_audit_event({"job_id": "old", "type": "other"})
    store.append_audit_event({"job_id": "new", "type": "cleanup"})
    assert store.find_cleanup("old")["n"] == 1
    assert store.find_cleanup("missing") is None


def test_unavailable_memory_probes_leave_report_usable(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    shell = Mock()
    shell.run.side_effect = [
        ShellResult(0, "1024", ""),
        FileNotFoundError(),
        PermissionError(),
        subprocess.TimeoutExpired("ps", 5),
    ]
    report = discovery.scan_memory(shell)
    assert report.system.total_bytes == 1024 and report.system.pressure == "unknown"
    assert serde.report_from_dict(serde.report_to_dict(report)) == report
    assert report.unavailable_probes == ["vm_stat", "sysctl", "ps"]
    assert all(call.kwargs["timeout"] == 5 for call in shell.run.call_args_list)
    shell.run.side_effect = FileNotFoundError()
    with client(shell) as api:
        data = api.get("/api/memory").raise_for_status().json()
        assert data["unavailable_probes"] == ["sysctl", "vm_stat", "ps"]
        assert data["system"]["pressure"] == "unknown"
        plan = api.post("/api/memory/plan", json={"workload_id": "llm-7b"})
        assert plan.status_code == 503
        assert "memory availability" in plan.json()["detail"]
    result = invoke(shell, "memory", "plan", "--workload-id", "llm-7b", code=1)
    assert "memory availability" in result["error"]["message"]
