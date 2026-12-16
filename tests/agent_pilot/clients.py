"""Opt-in tests for installed client binaries. Run with pytest tests/agent_pilot/clients.py."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from contextlib import nullcontext

import pytest

from tests.agent_pilot.protocol import DONE, local_model
from tests.agent_pilot.workflow import PRIVATE, Pilot, install_skill, local_api

QUESTION = "Why did this build run out of disk space? Give me a review link and track task growth."
MODEL = "claude-sonnet-4-6"
SHELLS = {"pi": "bash", "opencode": "shell", "claude": "Bash", "codex": "exec_command"}


def client_command(host, home, url, env, *, needs_review):
    """Point the real client at a loopback provider using dummy credentials."""
    if host == "codex":
        folder = home / ".codex"
        folder.mkdir()
        (folder / "config.toml").write_text(
            'model_provider = "fixture"\nmodel = "gpt-5"\n'
            '[model_providers.fixture]\nname = "localhost"\n'
            f'base_url = "{url}/v1"\nwire_api = "responses"\n'
        )
        return [
            "codex",
            "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "workspace-write",
            # Only the review workflow needs to reach the loopback web API.
            *(["-c", "sandbox_workspace_write.network_access=true"] if needs_review else []),
            "--json",
            "$devdoctor " + QUESTION,
        ]
    if host == "claude":
        env.update(
            CLAUDE_CONFIG_DIR=str(home / ".claude"),
            ANTHROPIC_BASE_URL=url,
            ANTHROPIC_API_KEY="fixture",
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        )
        return [
            "claude",
            "-p",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--permission-mode",
            "dontAsk",
            "--tools",
            "Bash,Skill,Read",
            "--allowedTools",
            "Bash,Skill,Read",
            "--output-format",
            "json",
            "--model",
            MODEL,
            "/devdoctor " + QUESTION,
        ]
    if host == "opencode":
        env.update(OPENCODE_DISABLE_AUTOUPDATE="1", OPENCODE_DISABLE_MODELS_FETCH="1")
        config = {
            "enabled_providers": ["anthropic"],
            "provider": {"anthropic": {"options": {"baseURL": url + "/v1", "apiKey": "fixture"}}},
            "permission": {"skill": "allow", "shell": "allow"},
        }
        (home / ".config/opencode/opencode.json").write_text(json.dumps(config))
        return [
            "opencode",
            "run",
            "--standalone",
            "--format",
            "json",
            "--model",
            "anthropic/" + MODEL,
            "Use the devdoctor skill. " + QUESTION,
        ]
    assert host == "pi"
    env["PI_OFFLINE"] = "1"
    folder = home / ".pi/agent"
    folder.mkdir(parents=True)
    provider = {
        "baseUrl": url,
        "api": "anthropic-messages",
        "apiKey": "fixture",
        "models": [{"id": MODEL}],
    }
    (folder / "models.json").write_text(json.dumps({"providers": {"fixture": provider}}))
    return [
        "pi",
        "-p",
        "--no-session",
        "--no-extensions",
        "--no-mcp",
        "--tools",
        "bash,read",
        "--model",
        "fixture/" + MODEL,
        "/skill:devdoctor " + QUESTION,
    ]


def tool_output(request):
    if "input" in request:
        result = request["input"][-1]
        assert result["type"] == "function_call_output"
        assert "Process exited with code 0" in result["output"], result["output"][-300:]
        return result["output"].split("Output:\n", 1)[1].strip()
    [result] = [
        part for part in request["messages"][-1]["content"] if part["type"] == "tool_result"
    ]
    assert not result.get("is_error"), result["content"][-300:]
    return result["content"].strip()


def shell_args(host, pilot, argv):
    """Run the same argv and isolated environment as the terminal reference."""
    command = shlex.join(["/usr/bin/env", "-i", *(f"{k}={v}" for k, v in pilot.env.items()), *argv])
    if host == "codex":
        return {"cmd": command, "login": False, "yield_time_ms": 10000}
    return {"command": command}


def dialogue(host, skill, pilot, steps):
    request = yield
    if host == "opencode":
        assert "Diagnose low disk space" in json.dumps(request)
        request = yield "skill", {"id": "devdoctor"}, ""
    # A successful process exit alone can also mean "unknown skill".
    context = json.dumps(request)
    assert "scripts/diagnose.py" in context and "Keep the diagnosis read-only" in context
    assert str(skill) in context
    tool = SHELLS[host]
    assert tool in {item.get("name") for item in request["tools"]}
    argv = next(steps)
    while True:
        request = yield tool, shell_args(host, pilot, argv), ""
        assert PRIVATE not in json.dumps(request)
        output = tool_output(request)
        try:
            argv = steps.send(output)
        except StopIteration:
            break
    yield None, {}, DONE


def client_env(home, tmp_path):
    return {
        "HOME": str(home),
        "PATH": os.environ["PATH"],
        "SHELL": "/bin/bash",
        "TERM": "dumb",
        "TMPDIR": str(tmp_path),
        "LANG": "en_US.UTF-8",
        "NO_PROXY": "127.0.0.1",
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_DATA_HOME": str(home / ".local/share"),
        "XDG_STATE_HOME": str(home / ".local/state"),
    }


@pytest.mark.parametrize("host", ["codex", "claude", "opencode", "pi"])
@pytest.mark.parametrize("scenario", ["workflow", "missing-cli"])
def test_client(tmp_path, host, scenario):
    assert shutil.which(host), f"Install {host} before running this pilot"
    home = tmp_path / "client-home"
    skill = install_skill(home, host)
    pilot = Pilot(tmp_path)
    env = client_env(home, tmp_path)
    needs_review = scenario == "workflow"
    with local_api(pilot.env, pilot.workspace) if needs_review else nullcontext() as api:
        steps = pilot.steps(skill, api) if needs_review else pilot.missing_cli(skill)
        script = dialogue(host, skill, pilot, steps)
        next(script)
        with local_model(script) as url:
            cmd = client_command(host, home, url, env, needs_review=needs_review)
            result = subprocess.run(
                cmd,
                cwd=pilot.workspace,
                env=env,
                capture_output=True,
                check=False,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=75,
            )
        assert result.returncode == 0 and DONE in result.stdout, (
            result.stdout[-500:],
            result.stderr[-500:],
        )
        with pytest.raises(StopIteration):
            next(script)
