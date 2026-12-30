"""Exercise the installed CLI, HTTP server and cleanup child in isolated homes."""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.test_agent_interfaces import client, invoke, wait_for
from tests.test_cli import _two_caches


def command(*args):
    return [str(Path(sys.executable).with_name("devdoctor")), *args, "--json"]


def execute():
    return command("clean", "--provider", "caches", "--execute", "--yes-safe", "--yes")


def fake_command(tmp_path, monkeypatch):
    binary = tmp_path / "bin"
    binary.mkdir()
    monkeypatch.setenv("PATH", str(binary))
    fake = binary / "rm"
    fake.write_text(f"""#!{sys.executable}
import time
from pathlib import Path
root=Path(__file__).parent.parent
with (root/'actions').open('a') as f:
    f.write('ran\\n')
for _ in range(300):
    if (root/'release').exists():
        break
    time.sleep(.05)
""")
    fake.chmod(0o700)


def test_web_excludes_other_server_and_installed_cli(tmp_path, monkeypatch):
    shell = _two_caches(tmp_path, monkeypatch)
    fake_command(tmp_path, monkeypatch)
    (tmp_path / "release").touch()
    entry = invoke(shell, "scan", "--provider", "caches")["entries"][0]
    body = {"entry_ids": [entry["id"]], "transport": "poll"}
    with client(shell) as first, client(shell) as second:
        path = "/api/clean/jobs/" + first.post("/api/clean/jobs", json=body).json()["job_id"]
        wait_for(first, path, "prompt")
        assert (
            subprocess.run(
                command("clean", "--provider", "caches"),
                capture_output=True,
                timeout=10,
                check=False,
            ).returncode
            == 0
        )
        blocked = subprocess.run(execute(), capture_output=True, timeout=10, check=False)
        assert blocked.returncode == 1
        assert "active" in json.loads(blocked.stdout)["error"]["message"]
        assert second.post("/api/clean/jobs", json=body).status_code == 409
        assert second.get("/api/history").json()["events"] == []
        assert second.get(path).status_code == 409
        assert second.get("/api/dashboard/disk-summary").json() is None
        assert invoke(shell, "dashboard") is None
        assert second.get("/api/scan?snapshot=true").is_success
        assert second.get("/api/snapshots").json() == []
        assert second.post("/api/snapshots", json={}).status_code == 409
        assert not (tmp_path / "actions").exists()
        first.post(path + "/cancel")
        wait_for(first, path, "finished")
    assert subprocess.run(execute(), capture_output=True, timeout=10, check=False).returncode == 0


@pytest.mark.parametrize("backend", ["filesystem", "sqlite"])
def test_kill_cli_while_child_runs_then_recover_once(tmp_path, monkeypatch, backend):
    shell = _two_caches(tmp_path, monkeypatch)
    invoke(shell, "settings", "--storage-backend", backend)
    fake_command(tmp_path, monkeypatch)
    with client(shell) as api:
        entry = api.get("/api/scan").json()["entries"][0]
        body = {"entry_ids": [entry["id"]], "transport": "poll"}
        with subprocess.Popen(execute(), stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                for _ in range(200):
                    if (tmp_path / "actions").exists():
                        break
                    time.sleep(0.02)
                assert (tmp_path / "actions").exists()
                assert api.post("/api/clean/jobs", json=body).status_code == 409
                proc.kill()
                proc.wait(timeout=5)
                # An orphaned command can still be deleting files.
                assert api.post("/api/clean/jobs", json=body).status_code == 409
            finally:
                (tmp_path / "release").touch()
                proc.kill()
                proc.communicate(timeout=5)
        for _ in range(200):
            events = api.get("/api/history").json()["events"]
            if events:
                break
            time.sleep(0.02)
        (event,) = events
        assert event["source"] == "cli" and event["outcome"] == "interrupted"
        assert "unknown" in event["error"]
        assert event["plan"] and event["results"] == []
        assert api.get("/api/dashboard/disk-summary").json() is None
        assert invoke(shell, "history", event["job_id"]) == event
        assert invoke(shell, "history") == [event]
        assert (tmp_path / "actions").read_text() == "ran\n"
        path = "/api/clean/jobs/" + api.post("/api/clean/jobs", json=body).json()["job_id"]
        api.post(path + "/cancel")
        wait_for(api, path, "finished")


@pytest.mark.parametrize("committed", [False, True])
def test_server_crash_during_audit(tmp_path, monkeypatch, committed):
    """Terminate an isolated web process immediately before or after audit insertion."""
    from devdoctor import recovery
    from devdoctor.config import load_app_settings

    shell = _two_caches(tmp_path, monkeypatch)
    fake_command(tmp_path, monkeypatch)
    (tmp_path / "release").touch()
    script = """
import os,sys
from tests.test_agent_interfaces import client,wait_for
from tests.conftest import FakeShell
with client(FakeShell()) as api:
    store=api.app.state.storage
    append=store.append_audit_event
    def crash(event):
        if sys.argv[1]=="True":
            append(event)
        os._exit(42)
    store.append_audit_event=crash
    entry=api.get("/api/scan?provider=caches").json()["entries"][0]
    body={"transport":"poll","entry_ids":[entry["id"]],"yes_safe":True}
    path="/api/clean/jobs/"+api.post("/api/clean/jobs",json=body).json()["job_id"]
    print(path,flush=True)
    wait_for(api,path,"awaiting_confirm")
    api.post(path+"/confirm",json={"confirmed":True})
    wait_for(api,path,"finished")
"""
    proc = subprocess.run(
        [sys.executable, "-c", script, str(committed)],
        timeout=15,
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 42, proc.stderr
    path = proc.stdout.strip()
    pending = load_app_settings().data_dir / recovery.PENDING
    assert pending.exists()
    with pending.open("a") as f:
        f.write('{"torn":')
    with client(shell) as api:
        if not committed:
            api.app.state.storage.audit_path().write_text('{"torn":')
        audit = api.get(path).json()["audit"]
        assert audit["outcome"] == ("ok" if committed else "interrupted")
        (result,) = audit["results"]
        assert result["status"] == "ok" and result["provider"] == "caches"
        assert invoke(shell, "history") == [audit]
        assert not pending.exists()
        assert (tmp_path / "actions").read_text() == "ran\n"


def test_orphan_reconciled_before_another_execution(tmp_path, monkeypatch):
    from devdoctor import coordination, recovery

    shell = _two_caches(tmp_path, monkeypatch)
    job_url = "/api/clean/jobs"
    with client(shell) as api:
        state = api.app.state
        directory = state.app_settings.data_dir
        entry = api.get("/api/scan").json()["entries"][0]
        with coordination.exclusive() as fd:
            job = recovery.Job.start(fd, directory, "cli", lambda: state.storage)
        assert api.post(job_url, json={"entry_ids": [entry["id"]]}).status_code == 409
        assert invoke(shell, "history", job.id)["outcome"] == "interrupted"
        assert shell.calls == []
        job.path.write_text("{}")
        assert api.post(job_url, json={"entry_ids": [entry["id"]]}).status_code == 503
        assert job.path.read_text() == "{}"
        assert state.runner_registry.active() is None


def test_generation_barrier_and_storage_errors(tmp_path, monkeypatch):
    import os
    from unittest.mock import Mock

    from devdoctor import coordination, recovery
    from devdoctor.storage import build_storage
    from devdoctor.types import CleanResult

    storage = build_storage()
    original = coordination.generation()
    with coordination.exclusive() as fd:
        with monkeypatch.context() as patch:
            patch.setattr(os, "pwrite", Mock(return_value=1))
            with pytest.raises(OSError, match="generation"):
                coordination.advance(fd)
        job = recovery.Job.start(fd, tmp_path, "web", lambda: storage)
        with monkeypatch.context() as patch:
            patch.setattr(Path, "open", Mock(side_effect=OSError))
            patch.setattr(Path, "unlink", Mock(side_effect=OSError))
            job.record(CleanResult("a", "ok", 0))
            job.finish()
        assert job.path.exists()
        job.finish()
        assert coordination.generation() is None
    with coordination.publishing(original) as current:
        assert not current
    with coordination.publishing(coordination.generation()) as current:
        assert current
        with pytest.raises(coordination.Busy), coordination.exclusive():
            pytest.fail("cleanup started during snapshot publication")


async def test_cancel_waits_for_journal_worker():
    import asyncio
    import threading

    from devdoctor.web.cleanup_runner import journal_io

    started, release = threading.Event(), threading.Event()

    def slow():
        started.set()
        release.wait(5)

    task = asyncio.create_task(journal_io(slow))
    try:
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_cli_cleanup_during_web_scan_cannot_restore_cache(tmp_path, monkeypatch):
    from devdoctor.web import routes_scan

    shell = _two_caches(tmp_path, monkeypatch)
    fake_command(tmp_path, monkeypatch)
    (tmp_path / "release").touch()
    original = routes_scan.discovery.scan

    def overlap(*args, **kwargs):
        report = original(*args, **kwargs)
        subprocess.run(execute(), capture_output=True, check=True, timeout=15)
        return report

    monkeypatch.setattr(routes_scan.discovery, "scan", overlap)
    with client(shell) as api:
        assert api.get("/api/scan?snapshot=true").json()["entries"]
        assert api.get("/api/dashboard/disk-summary").json() is None
        assert api.get("/api/snapshots").json() == []


def test_manual_snapshots_refuse_contention(tmp_path, monkeypatch):
    from devdoctor import coordination

    shell = _two_caches(tmp_path, monkeypatch)
    with coordination.exclusive():
        assert "Cleanup" in invoke(shell, "snapshot", code=1)["error"]["message"]
        monkeypatch.setattr(coordination, "generation", lambda: b"old")
        assert client(shell).post("/api/snapshots", json={}).status_code == 409


def test_recovery_races_and_invalid_progress(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from devdoctor import coordination, recovery
    from devdoctor.storage import build_storage

    store = build_storage()
    with coordination.exclusive() as fd:
        job = recovery.Job.start(fd, tmp_path, "cli", lambda: store)
        with monkeypatch.context() as patch:
            patch.setattr(Path, "open", Mock(side_effect=FileNotFoundError))
            assert recovery.recover(tmp_path, store) is None
    with monkeypatch.context() as patch:
        original = Path.exists

        def race(p):
            if p == job.path and original(p):
                job.finish()
                return True
            return original(p)

        patch.setattr(Path, "exists", race)
        assert recovery.recover(tmp_path, store) is None
    job.checkpoint(())
    with job.path.open("a") as stream:
        stream.write("{}\n")
    with pytest.raises(ValueError, match="Invalid pending"):
        recovery.recover(tmp_path, store)
    assert job.path.exists()
    assert not store.read_audit_events()


def test_checkpoint_write_failure_does_not_execute(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from devdoctor import recovery

    shell = _two_caches(tmp_path, monkeypatch)
    entry = invoke(shell, "scan", "--provider", "caches")["entries"][0]
    original = recovery.Job.checkpoint

    def fail(self, plan):
        if plan:
            raise OSError("full")
        original(self, plan)

    monkeypatch.setattr(recovery.Job, "checkpoint", fail)
    with client(shell) as api:
        from devdoctor.web import routes_clean

        run = Mock()
        monkeypatch.setattr(routes_clean, "run_argv_streaming", run)
        body = {"entry_ids": [entry["id"]], "transport": "poll", "yes_safe": True}
        path = "/api/clean/jobs/" + api.post("/api/clean/jobs", json=body).json()["job_id"]
        wait_for(api, path, "awaiting_confirm")
        api.post(path + "/confirm", json={"confirmed": True})
        assert wait_for(api, path, "finished")["audit"]["outcome"] == "error"
        run.assert_not_called()
    failure = invoke(
        shell, "clean", "--provider", "caches", "--execute", "--yes-safe", "--yes", code=1
    )
    assert "full" in failure["error"]["message"]
    assert not shell.calls


@pytest.mark.parametrize("backend", ["filesystem", "sqlite"])
def test_independent_servers_serialize_cadence_check(tmp_path, monkeypatch, backend):
    """Both servers discover together. Only one may consume the snapshot interval."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from devdoctor.web import routes_scan

    shell = _two_caches(tmp_path, monkeypatch)
    invoke(shell, "settings", "--storage-backend", backend)
    barrier = threading.Barrier(2, timeout=10)
    discover = routes_scan.discovery.scan

    def together(*args, **kwargs):
        report = discover(*args, **kwargs)
        barrier.wait()
        return report

    monkeypatch.setattr(routes_scan.discovery, "scan", together)
    url = "/api/scan?snapshot=true&snapshot_min_interval_ms=86400000"
    with client(shell) as first, client(shell) as second, ThreadPoolExecutor(2) as workers:
        responses = [workers.submit(api.get, url) for api in [first, second]]
        for response in responses:
            assert response.result().is_success
        assert len(first.get("/api/snapshots").json()) == 1
        assert second.get("/api/dashboard/disk-summary").json()["entry_count"] == 2


def test_unwritable_lock_cannot_start_cleanup(tmp_path, monkeypatch):
    from devdoctor import coordination

    shell = _two_caches(tmp_path, monkeypatch)
    (tmp_path / "locked").touch()
    monkeypatch.setattr(coordination, "default_data_dir", lambda: tmp_path / "locked")
    with client(shell) as api:
        entry = api.get("/api/scan").json()["entries"][0]
        assert api.post("/api/clean/jobs", json={"entry_ids": [entry["id"]]}).status_code == 503
        assert api.app.state.runner_registry.active() is None
    assert not shell.calls
