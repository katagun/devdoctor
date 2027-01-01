"""Exercise the public machine contracts using only temporary stores and fake commands."""

from __future__ import annotations

import json
import socket
import urllib.request
import webbrowser
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import click
import pytest
import uvicorn
from click.testing import CliRunner
from starlette.testclient import TestClient

from devdoctor import cli
from devdoctor.types import ShellResult
from devdoctor.web import models
from devdoctor.web.app import build_app
from tests.conftest import FakeShell
from tests.test_cli import InterruptingShell, _reclaimable_fixture, _two_caches
from tests.test_task_disk import _provider
from tests.web.test_routes_memory import _memory_client


def invoke(shell, *args, code=0):
    result = CliRunner().invoke(cli.build_cli(shell), [*args, "--json"])
    assert result.exit_code == code, (args, result.output, result.exception)
    return json.loads(result.stdout)


def client(shell):
    return TestClient(build_app(shell, allowed_hosts={"testserver"}))


def test_discovery_and_structured_disk_commands(tmp_path, monkeypatch):
    shell = _two_caches(tmp_path, monkeypatch)
    api = client(shell)
    commands = invoke(shell, "capabilities")
    assert "--no-record" in commands["commands"]["memory"]["scan"]["options"]
    options = {p["name"]: p for p in commands["commands"]["clean"]["parameters"]}
    assert options["entry_ids"]["repeatable"] and options["execute"]["is_flag"]
    assert commands == api.get("/api/capabilities").json()

    def check_commands(group):
        for command in group.values():
            if "options" in command:
                assert "--json" in command["options"]
            else:
                check_commands(command)

    check_commands(commands["commands"])
    paths = api.get(commands["openapi"]).json()["paths"]
    for endpoint in paths.values():
        for op in endpoint.values():
            for code, response in op["responses"].items():
                if code == "204":
                    assert "content" not in response
                    continue
                for media, content in response["content"].items():
                    assert content["schema"]
                    if media == "text/event-stream":
                        assert "$ref" in content["schema"]
    assert invoke(shell, "providers") == api.get("/api/providers").json()
    assert invoke(shell, "disk-usage")["total_bytes"] > 0
    assert invoke(shell, "dashboard") is None
    report = api.get("/api/scan", params={"sort": "age"}).json()
    models.ReportInfo.model_validate(report)
    assert report["entries"][0]["path"].endswith("old-cache")
    assert len(invoke(shell, "dashboard", "--provider", "caches")["entries"]) == 2
    filtered = api.get("/api/disk/scan", params={"older_than": "6mo"}).json()
    assert [e["id"] for e in filtered["entries"]] == [report["entries"][0]["id"]]
    assert api.get("/api/scan?older_than=12m").status_code == 422
    assert api.get("/api/disk/duplicates?min_size=2K").json()["min_size_bytes"] == 2000
    assert api.get("/api/disk/duplicates?min_size=0").status_code == 422
    recipe = tmp_path / "plan.sh"
    data = invoke(shell, "recipe", "--provider", "caches", "-o", str(recipe))
    assert data["script"] == recipe.read_text()
    assert invoke(shell, "recipe", "--provider", "caches")["output"] is None
    assert CliRunner().invoke(cli.build_cli(shell), ["recipe", "-o", str(recipe)]).stdout == ""
    assert invoke(shell, "scan", "--min-size", "bad", code=2)["error"]["message"]


@pytest.mark.parametrize("backend", ["sqlite", "filesystem"])
def test_snapshots_and_storage_settings(tmp_path, monkeypatch, backend):
    shell = _two_caches(tmp_path, monkeypatch)
    invoke(shell, "settings", "--storage-backend", backend, "--data-dir", str(tmp_path / "data"))
    assert invoke(shell, "settings")["storage_backend"] == backend
    a = invoke(shell, "snapshot", "--note", "first")
    b = invoke(shell, "snapshot")
    assert invoke(shell, "snapshots", a["name"])["note"] == "first"
    assert invoke(shell, "snapshots", "--limit", "1")[0]["name"] == b["name"]
    assert len(invoke(shell, "snapshots", "--kind", "manual")) == 2
    assert invoke(shell, "timeline")["events"] == client(shell).get("/api/history").json()["events"]
    assert invoke(shell, "diff")["rows"]
    assert invoke(shell, "diff", "--from", a["name"], "--to", "live")["rows"]
    assert invoke(shell, "diff", "--from", a["name"], "--to", b["name"])["rows"]
    if backend == "filesystem":
        result = CliRunner().invoke(
            cli.build_cli(shell), ["diff", "--from", a["path"], "--to", b["path"]]
        )
        assert result.exit_code == 0
    assert invoke(shell, "snapshots", "missing", code=1)["error"]


def test_task_disk_cross_interface(tmp_path, monkeypatch):
    shell = FakeShell()
    root = tmp_path / "workspace"
    root.mkdir()
    _provider(tmp_path, monkeypatch, tmp_path / "pip")
    api = client(shell)
    spec = {"workspace": str(root), "shared_providers": ["pip-cache"]}
    first = api.post("/api/task-disk/baseline", json=spec).json()
    second = invoke(
        shell,
        "-v",
        "task-disk",
        "baseline",
        "--workspace",
        str(root),
        "--shared-provider",
        "pip-cache",
    )
    (root / "build").mkdir()
    (root / "build" / "x").write_bytes(b"x" * 5000)
    after = api.post("/api/task-disk/compare", json={**second, "workspace": str(root)}).json()
    result = invoke(
        shell, "task-disk", "compare", "--workspace", str(root), "--from", first["baseline"]
    )
    assert after["workspace"] == result["workspace"]
    assert after["workspace"]["known_delta_bytes"] > 0
    assert str(root) not in json.dumps(after)
    assert api.post("/api/task-disk/compare", json={**spec, "baseline": "bad"}).status_code == 400
    assert (
        api.post("/api/task-disk/baseline", json={**spec, "worktrees": [str(root)]}).status_code
        == 400
    )
    assert (
        api.post("/api/task-disk/baseline", json={**spec, "shared_providers": ["bad"]}).status_code
        == 422
    )


def test_memory_workflows_and_confirmation(tmp_path, monkeypatch):
    api = _memory_client(tmp_path, monkeypatch)
    shell = api.app.state.shell

    def memory(*args, code=0):
        return invoke(shell, "memory", *args, code=code)

    for name in ("sources", "providers", "workloads"):
        assert memory(name) == api.get("/api/memory/" + name).json()
    assert memory("scan", "--provider", "browsers")["consumers"]
    assert not memory("history")["observations"]
    memory("scan", "--record")
    assert memory("history") == api.get("/api/memory/history").json()
    assert memory("plan", "--workload-id", memory("workloads")[0]["id"])["required_bytes"]
    assert (
        memory("plan", "--custom-required-bytes", "5000", "--provider", "browsers")[
            "required_bytes"
        ]
        == 5000
    )
    assert memory("plan", code=1)["error"]
    a = memory("snapshot", "--note", "A")["name"]
    b = memory("snapshot", "--provider", "browsers")["name"]
    assert memory("snapshots", a) == api.get("/api/memory/snapshots/" + a).json()
    assert len(memory("snapshots")) == 2
    assert memory("diff", "--from", a, "--to", b)["removed_suggestion_ids"] is not None
    action = json.dumps(
        {"id": "inspect", "target_id": "browser", "kind": "inspect_browser", "confirmed": True}
    )
    assert memory("action", "--action", action, code=2)["error"]
    assert not invoke(shell, "timeline")["events"]
    assert memory("action", "--action", action, "--confirm", code=2)["status"] == "unsupported"
    shell.which_table["osascript"] = "osascript"
    shell.responses[("osascript", "-e", 'tell application "Docker" to quit')] = ShellResult(
        0, "", ""
    )
    action = json.dumps({"id": "stop-docker", "kind": "stop_service", "target_id": "docker"})
    assert memory("action", "--action", action, "--confirm")["status"] == "ok"
    assert len(invoke(shell, "timeline")["events"]) == 2


def test_approved_exact_entry_and_stale_plan(tmp_path, monkeypatch):
    cache = _reclaimable_fixture(tmp_path, monkeypatch)
    command = ("rm", "-rf", "--", str(cache))
    shell = FakeShell(responses={command: ShellResult(0, "", "")})
    entry = invoke(shell, "scan", "--provider", "sample-cache")["entries"][0]["id"]
    select = ["clean", "--entry-id", entry]
    plan = invoke(shell, *select)
    assert plan["requires_approval"] == [entry]
    assert plan["plan"][0]["actions"] == [
        {"kind": "delete_path", "path": str(cache), "recursive": True}
    ]
    assert plan == client(shell).post("/api/clean/plan", json={"entry_ids": [entry]}).json()
    assert invoke(shell, *select, "--execute", code=2)["error"]
    assert invoke(shell, *select, "--risk", "safe", code=2)["error"]
    assert invoke(shell, *select, "--approve", entry, code=2)["error"]
    assert invoke(shell, "clean", "--entry-id", "stale", code=1)["error"]
    execute = [*select, "--execute", "--yes"]
    assert invoke(shell, *execute, code=3)["outcome"] == "aborted"
    assert invoke(shell, *execute, "--plan-id", plan["plan_id"], code=2)["error"]
    assert invoke(shell, *execute, "--plan-id", "", code=2)["error"]
    assert not shell.calls
    assert client(shell).get("/api/scan").is_success
    assert invoke(shell, "dashboard") is not None
    approved = [*execute, "--approve", entry, "--plan-id", plan["plan_id"]]
    audit = invoke(shell, *approved)
    assert invoke(shell, "dashboard") is None
    assert audit["outcome"] == "ok"
    assert invoke(shell, "history", "1") == audit
    assert invoke(shell, "history")[0] == audit
    assert invoke(shell, "history", "missing", code=1)["error"]
    (cache / "more").write_bytes(b"changed" * 1000)
    assert invoke(shell, *approved, code=2)["error"]
    assert shell.calls == [command]


def test_json_interruption_and_failed_audit(tmp_path, monkeypatch):
    shell = _two_caches(tmp_path, monkeypatch)
    entry = invoke(shell, "scan", "--provider", "caches")["entries"][0]
    assert not invoke(shell, "clean", "--entry-id", entry["id"], "--yes-safe")["requires_approval"]
    args = ["clean", "--entry-id", entry["id"], "--yes-safe", "--yes", "--execute"]
    storage = cli.build_storage()
    monkeypatch.setattr(storage, "clear_disk_dashboard_summary", Mock(side_effect=OSError))
    monkeypatch.setattr(cli, "build_storage", lambda *_: storage)
    assert invoke(InterruptingShell(), *args, code=130)["outcome"] == "interrupted"
    monkeypatch.setattr("devdoctor.cli.build_storage", Mock(side_effect=OSError("unavailable")))
    shell.responses[("rm", "-rf", "--", entry["path"])] = ShellResult(1, "", "denied")
    assert invoke(shell, *args, code=2)["outcome"] == "failed"


@pytest.mark.parametrize("backend", ["sqlite", "filesystem"])
def test_poll_workflow_and_restart(tmp_path, monkeypatch, backend):
    shell = _two_caches(tmp_path, monkeypatch)
    invoke(shell, "settings", "--storage-backend", backend)
    entry = invoke(shell, "scan", "--provider", "caches")["entries"][0]["id"]
    body = {"entry_ids": [entry]}
    jobs = "/api/clean/jobs"
    calls = []

    async def run(argv, **kwargs):
        calls.append(argv)
        await kwargs["on_chunk"]("stdout", "ok")
        return ShellResult(0, "", "")

    monkeypatch.setattr("devdoctor.web.routes_clean.run_argv_streaming", run)
    with client(shell) as api:
        assert api.post("/api/clean/plan", json={"entry_ids": ["bad"]}).status_code == 400
        plan = api.post("/api/clean/plan", json=body).json()
        models.PreviewInfo.model_validate(plan)
        assert api.post(jobs, json={**body, "plan_id": "0" * 64}).status_code == 409
        response = api.post(jobs, json={**body, "plan_id": plan["plan_id"], "transport": "poll"})
        key = response.json()["job_id"]
        path = jobs + "/" + key
        pending = wait_for(api, path, "prompt")
        models.ActiveJob.model_validate(pending)
        models.JobEvent.model_validate(pending["pending"])
        assert pending["pending"]["data"]["entry_id"] == entry
        assert api.get(path + "/events").status_code == 409
        assert api.post(path + "/confirm", json={"confirmed": True}).status_code == 409
        assert (
            api.post(path + "/answer", json={"entry_id": "bad", "choice": "y"}).status_code == 409
        )
        assert (
            api.post(path + "/answer", json={"entry_id": entry, "choice": "y"}).status_code == 204
        )
        pending = wait_for(api, path, "awaiting_confirm")
        models.JobEvent.model_validate(pending["pending"])
        assert pending["pending"]["data"]["plan"] == plan["plan"]
        assert not calls
        assert api.post(path + "/confirm", json={"confirmed": True}).status_code == 204
        done = wait_for(api, path, "finished")
        models.FinishedJob.model_validate(done)
        assert done["audit"]["outcome"] == "ok"
        assert len(calls) == 1
        assert api.get(path + "/events").status_code == 404
        assert api.post(path + "/confirm", json={"confirmed": True}).status_code == 404
        assert api.post(path + "/cancel").status_code == 404
        assert (
            api.post(path + "/answer", json={"entry_id": entry, "choice": "y"}).status_code == 404
        )
    assert client(shell).get(path).json() == done
    assert invoke(shell, "history", key) == done["audit"]
    assert client(shell).get(jobs + "/unknown").status_code == 404


def wait_for(api, path, event):
    import time

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status = api.get(path).json()
        if status["state"] == event or (status.get("pending") or {}).get("event") == event:
            return status
        time.sleep(0.01)
    return pytest.fail(str(status))


def test_poll_timeout_has_no_side_effect(tmp_path, monkeypatch):
    shell = _two_caches(tmp_path, monkeypatch)
    entry = invoke(shell, "scan", "--provider", "caches")["entries"][0]
    monkeypatch.setattr("devdoctor.web.cleanup_runner.POLL_DECISION_SECONDS", 0.03)
    with client(shell) as api:
        key = api.post(
            "/api/clean/jobs",
            json={"entry_ids": [entry["id"]], "yes_safe": True, "transport": "poll"},
        ).json()["job_id"]
        assert (
            wait_for(api, "/api/clean/jobs/" + key, "finished")["audit"]["outcome"] == "cancelled"
        )
        assert Path(entry["path"]).exists()


def test_serve_describes_the_launching_cli(monkeypatch):
    shell = FakeShell()
    group = cli.build_cli(shell)
    group.add_command(click.Command("extra-command"))
    runner = CliRunner()
    expected = json.loads(runner.invoke(group, ["capabilities", "--json"]).stdout)
    start = Mock()
    monkeypatch.setattr(uvicorn, "Server", start)
    result = runner.invoke(group, ["serve", "--port", "0", "--no-browser"])
    assert result.exit_code == 0
    config = start.call_args.args[0]
    assert config.port > 0
    with TestClient(config.app, base_url=f"http://127.0.0.1:{config.port}") as api:
        assert api.get("/api/capabilities").json() == expected
    assert "extra-command" not in client(shell).get("/api/capabilities").json()["commands"]


def test_serve_startup_and_review(monkeypatch):
    import threading

    shell = FakeShell()
    start = Mock()
    monkeypatch.setattr(uvicorn, "Server", start)
    monkeypatch.setattr(threading.Thread, "start", threading.Thread.run)
    monkeypatch.setattr(urllib.request, "urlopen", Mock(side_effect=[OSError(), nullcontext()]))
    browser = Mock(return_value=True)
    monkeypatch.setattr(webbrowser, "open", browser)

    def check_socket(*, sockets):
        [listener] = sockets
        assert listener.getsockname() == ("127.0.0.1", start.call_args.args[0].port)
        with socket.socket() as other, pytest.raises(OSError):
            other.bind(listener.getsockname())

    start.return_value.run.side_effect = check_socket
    port = invoke(shell, "serve")["port"]
    browser.assert_called_once_with(f"http://127.0.0.1:{port}")
    cli._open_browser_when_ready("unused", "unused", timeout_s=0)
    assert browser.call_count == 1
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        busy = str(occupied.getsockname()[1])
        failure = invoke(shell, "serve", "--no-browser", "--port", busy, code=1)
        assert "Could not bind" in str(failure)
        start.assert_called_once()
    monkeypatch.setattr(cli, "create_review_link", lambda *args: "link")
    args = ["review", "--port", "8731", "--provider", "example", "--open"]
    assert invoke(shell, *args) == {"url": "link"}
    browser.side_effect = webbrowser.Error("oops")
    assert CliRunner().invoke(cli.build_cli(shell), args).exit_code == 0
