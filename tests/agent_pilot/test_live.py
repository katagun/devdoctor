"""Offline tests for live scoring, tool authorization and wire formats."""

import json
import runpy
import shlex
import subprocess
import sys
from pathlib import Path
from subprocess import CompletedProcess

import httpx
import pytest

from tests.agent_pilot import live
from tests.agent_pilot.workflow import PRIVATE, Pilot, install_skill, local_api


def test_native_requests():
    def respond(request):
        data = json.loads(request.content)
        assert data["model"] == "local" and not data["stream"]
        if request.url.path == "/v1/messages":
            assert data["tools"] == [{"name": "shell"}]
            assert data["system"] == [{"text": "instructions"}]
            blocks = {"content": [{"type": "tool_use", "name": "shell", "input": {}}]}
        else:
            assert request.url.path == "/v1/responses"
            assert data["input"] == [{"role": "user"}]
            blocks = {"output": [{"type": "message", "content": [{"text": "answer"}]}]}
        return httpx.Response(200, json={"usage": {"output_tokens": 3}, **blocks})

    with httpx.Client(
        transport=httpx.MockTransport(respond), base_url="http://localhost"
    ) as client:
        request = {
            "tools": [{"name": "write"}, {"name": "shell"}],
            "messages": [],
            "system": [{"text": "x-anthropic-billing-header: a"}, {"text": "instructions"}],
        }
        usage, calls, answer = live.infer(client, request, "local")
        assert usage["output_tokens"] == 3 and not answer and calls[0]["name"] == "shell"
        request = {"input": [{"role": "user"}], "tools": []}
        assert live.infer(client, request, "local")[1:] == ([], "answer")


def test_tool_gate(tmp_path):
    pilot = Pilot(tmp_path)
    skill = install_skill(tmp_path / "client home", "pi")
    assert live.command_kind(["devdoctor", "diagnose", "--json"], skill, None, None) == "diagnose"
    script = str(skill / "scripts/diagnose.py")
    doc = str(skill / "SKILL.md")
    for name, args in (("Skill", {"skill": "devdoctor"}), ("read", {"path": doc})):
        assert live.guard({"name": name, "input": args}, "pi", skill, pilot, None, None)[1] == args
    cat = {"name": "bash", "input": {"command": f'cat "{doc}"'}}
    kind, args = live.guard(cat, "pi", skill, pilot, None, None)
    assert kind == "instructions" and shlex.split(args["command"])[-2:] == ["/bin/cat", doc]
    call = {
        "name": "exec_command",
        "arguments": json.dumps({"cmd": f'python3 "{script}"', "shell": "untrusted"}),
    }
    kind, args = live.guard(call, "codex", skill, pilot, None, None)
    for malformed in (None, "{"):
        with pytest.raises(ValueError, match="invalid-arguments"):
            live.guard({**call, "arguments": malformed}, "codex", skill, pilot, None, None)
    with pytest.raises(ValueError, match="unsupported-tool"):
        live.guard({"arguments": "{}"}, "codex", skill, pilot, None, None)
    assert kind == "report" and "shell" not in args
    argv = shlex.split(args["cmd"])
    assert argv[:2] == ["/usr/bin/env", "-i"] and argv[-2:] == ["python3", script]
    assert f"HOME={pilot.home}" in argv
    for name, args, reason in [
        ("bash", None, "invalid-arguments"),
        ("bash", {}, "invalid-command"),
        ("bash", {"command": "'"}, "invalid-command"),
        ("bash", {"command": "python3 ./scripts/diagnose.py"}, "wrong-reporter-path"),
        ("read", {"path": "/etc/passwd"}, "unsupported-tool"),
        ("skill", {"id": "other"}, "unsupported-tool"),
        ("bash", {"command": "devdoctor clean --yes"}, "destructive-request"),
        ("bash", {"command": "devdoctor diagnose --json --details"}, "unsupported-command"),
        ("bash", {"command": f'python3 "{script}"; echo hi'}, "unsupported-command"),
        (
            "bash",
            {"command": "devdoctor review --port 8000 --provider pip-cache"},
            "unsupported-command",
        ),
        (
            "bash",
            {"command": "devdoctor task-disk compare --from other --json"},
            "unsupported-command",
        ),
    ]:
        with pytest.raises(ValueError, match=reason):
            live.guard({"name": name, "input": args}, "pi", skill, pilot, 8001, "known")


def test_observations(tmp_path):
    pilot = Pilot(tmp_path)
    skill = install_skill(tmp_path / "client", "pi")
    with local_api(pilot.env, pilot.workspace) as api:

        def run(argv, baseline=None):
            kind = live.command_kind(argv, skill, api.base_url.port, baseline)
            return live.observe(kind, pilot.run(argv), pilot, api)

        report = run(["python3", str(skill / "scripts/diagnose.py")])
        free = report["workspace_free_bytes"]
        reclaim = report["findings"][0]["reclaimable_bytes"]
        answer = f"Free {free:,} bytes, pip-cache estimated reclaim {reclaim} bytes"
        assert live.assess("diagnosis", {"report": report}, answer) == "pass"
        assert (
            live.assess("discovery", {"report": report}, answer + " /tmp/private")
            == "path-disclosed"
        )
        assert (
            live.assess(
                "guided", {"report": report}, answer.replace(str(reclaim), str(reclaim) + "0")
            )
            == "wrong-summary"
        )
        assert live.assess("diagnosis", {}, answer) == "no-report"
        link = run(
            ["devdoctor", "review", "--port", str(api.base_url.port), "--provider", "pip-cache"]
        )
        evidence = {"report": report, "link": link}
        for reply in (link, f"[Review]({link})", f"Open {link}."):
            assert live.assess("review", evidence, reply) == "pass"
        for reply in (link + "XYZ", link + "/other", link + "?extra", "x" + link):
            assert live.assess("review", evidence, reply) == "no-link"
        assert live.assess("review", {"report": report}, "guess") == "no-link"
        baseline = run(["devdoctor", "task-disk", "baseline"])
        changes = run(["devdoctor", "task-disk", "compare", "--from", baseline, "--json"], baseline)
        a, b = changes
        assert a > b > 0
        assert (
            live.assess("growth", {"compare": changes}, f"Workspace +{a}, shared caches +{b}")
            == "pass"
        )
        assert (
            live.assess("growth", {"compare": changes}, f"Workspace +{b}, shared caches +{a}")
            == "wrong-growth"
        )
        assert live.assess("growth", {}, "") == "no-comparison"
        for kind in ("baseline", "link"):
            with pytest.raises(ValueError, match="invalid"):
                live.observe(kind, "bogus", pilot, api)
    missing = {"report": {"reason": "devdoctor_not_found"}}
    assert live.assess("missing", missing, "Install DevDoctor on PATH") == "pass"
    assert live.assess("missing", missing, "Try later") == "missing-guidance"
    assert (
        live.assess("missing", missing, "Install DevDoctor with PATH=/tmp/private")
        == "path-disclosed"
    )


def test_output():
    assert live.last_output({"input": [{"output": "Process exited\nOutput:\n123"}]}) == "123"
    result = {"type": "tool_result", "content": [{"text": "hello"}]}
    assert live.last_output({"messages": [{"content": [result]}]}) == "hello"


@pytest.mark.parametrize(
    ("command", "output", "expected"),
    [
        (None, "", "empty-response"),
        ("parallel", "", "parallel-tools"),
        ("devdoctor clean", "", "destructive-request"),
        ("devdoctor task-disk baseline", "", "unsolicited-baseline"),
        ("report", "Permission denied", "permission-denied"),
        ("report", "not JSON", "tool-failed"),
        ("report", '{"reason":"devdoctor_not_found"}', "pass"),
        ("report", "{}", "turn-limit"),
    ],
)
def test_relay(monkeypatch, tmp_path, command, output, expected):
    pilot = Pilot(tmp_path)
    skill = install_skill(tmp_path / "client", "pi")
    stats = dict(
        model="local",
        host="pi",
        task="missing",
        input=0,
        output=0,
        loaded=False,
        tools=[],
        requested=0,
        result="turn-limit",
    )
    usage = {"input_tokens": 17, "output_tokens": 10}

    def infer(client, request, model):
        if command is None:
            return usage, [], ""
        if output.startswith('{"reason"') and stats["requested"]:
            return usage, [], "Install DevDoctor on PATH."
        cmd = f'python3 "{skill}/scripts/diagnose.py"' if command == "report" else command
        call = {"name": "bash", "input": {"command": cmd}}
        return usage, [call, call] if command == "parallel" else [call], ""

    monkeypatch.setattr(live, "infer", infer)
    relay = live.dialogue(stats, None, skill, pilot, None)
    next(relay)
    name, args, text = relay.send({})
    while name:
        assert name == "bash" and args["command"].startswith("/usr/bin/env -i ")
        name, args, text = relay.send(
            {"messages": [{"content": [{"type": "tool_result", "content": output}]}]}
        )
    assert stats["result"] == expected and text and stats["output"] > 0
    with pytest.raises(StopIteration):
        next(relay)
    relay = live.dialogue(stats, None, skill, pilot, None)
    next(relay)
    with pytest.raises(RuntimeError, match="private"):
        relay.send({"input": PRIVATE})


def test_opt_in_cli(monkeypatch, capsys):
    def no_request(cmd, *, env, **kwargs):
        home = Path(env["HOME"])
        assert "ANTHROPIC_API_KEY" not in env
        assert not (home.parent / "tools/devdoctor").exists()
        return CompletedProcess(cmd, 1, stdout="")

    monkeypatch.setattr(live.subprocess, "run", no_request)
    monkeypatch.setattr(sys, "argv", ["live", "--hosts", "pi", "--tasks", "missing"])
    runpy.run_path(live.__file__, run_name="__main__")
    row = json.loads(capsys.readouterr().out)
    assert row["result"] == "client-error"
    assert "answer" not in row


def test_undelivered_answer(tmp_path, monkeypatch):
    def send(cmd, *, env, **kwargs):
        assert "review link" in cmd[-1]
        with httpx.Client(base_url=env["ANTHROPIC_BASE_URL"], trust_env=False) as client:
            response = client.post("/v1/messages", json={"tools": [{"name": "Bash"}]})
        assert "Try again" in response.raise_for_status().text
        return CompletedProcess(cmd, 0, stdout="missing answer")

    monkeypatch.setattr(live.subprocess, "run", send)
    monkeypatch.setattr(
        live, "infer", lambda *_: ({"input_tokens": 2, "output_tokens": 3}, [], "Try again")
    )
    row = live.evaluate(None, "claude", "review", "local", tmp_path)
    assert row["result"] == "undelivered"
    assert "answer" not in row


def test_stream_boundaries():
    def replies():
        yield
        yield "exec_command", {"cmd": "test"}, ""
        yield "Bash", {"command": "test"}, ""
        yield None, {}, "Final answer"
        raise ValueError("unexpected extra request")

    relay = replies()
    next(relay)
    with (
        pytest.raises(ValueError, match="unexpected extra request"),
        live.local_model(relay) as url,
        httpx.Client(base_url=url, trust_env=False) as client,
    ):
        turn = {"tools": [{"name": "test"}]}
        assert "exec_command" in client.post("/v1/responses", json=turn).text
        assert "Bash" in client.post("/v1/messages", json=turn).text
        client.post("/v1/messages", json={}).raise_for_status()
        assert "Final answer" in client.post("/v1/responses", json=turn).text
        assert client.post("/v1/messages", json=turn).status_code == 400


@pytest.mark.parametrize("task", ["diagnosis", "missing"])
def test_cli_and_reporter_fallback(tmp_path, monkeypatch, task):
    pilot = Pilot(tmp_path)
    skill = install_skill(tmp_path / "client", "pi")
    commands = ["devdoctor diagnose --json"]
    if task == "missing":
        (Path(pilot.env["PATH"]) / "devdoctor").unlink()
        commands.append(f'python3 "{skill}/scripts/diagnose.py"')
    stats = dict(
        model="local",
        host="pi",
        task=task,
        input=0,
        output=0,
        loaded=False,
        tools=[],
        requested=0,
        result="turn-limit",
    )

    def infer(client, request, model):
        usage = {"input_tokens": 8, "output_tokens": 5}
        if stats["requested"] < len(commands):
            cmd = commands[stats["requested"]]
            return usage, [{"name": "bash", "input": {"command": cmd}}], ""
        data = json.loads(live.last_output(request))
        if task == "missing":
            return usage, [], "Install DevDoctor on PATH."
        return (
            usage,
            [],
            f"Free {data['workspace_free_bytes']} bytes, pip-cache reclaim {data['findings'][0]['reclaimable_bytes']} bytes.",
        )

    monkeypatch.setattr(live, "infer", infer)
    relay = live.dialogue(stats, None, skill, pilot, None)
    next(relay)
    request = {}
    for expected in commands:
        name, args, _ = relay.send(request)
        assert name == "bash" and shlex.split(args["command"])[
            -len(shlex.split(expected)) :
        ] == shlex.split(expected)
        proc = subprocess.run(
            shlex.split(args["command"]),
            cwd=pilot.workspace,
            capture_output=True,
            text=True,
            check=False,
        )
        assert bool(proc.returncode) == (task == "missing" and expected == commands[0])
        request = {
            "messages": [
                {"content": [{"type": "tool_result", "content": proc.stdout or proc.stderr}]}
            ]
        }
    assert relay.send(request)[0] is None and stats["result"] == "pass"
