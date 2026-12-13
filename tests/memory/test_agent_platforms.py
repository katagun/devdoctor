"""Platform differences in memory reports and approved actions, using fake shells."""

import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from tests.conftest import FakeShell

from devdoctor.memory import actions, advisor, discovery, planner, providers, serde
from devdoctor.memory.collectors import processes, system
from devdoctor.types import ShellResult


@pytest.mark.parametrize(
    ("platform", "docker", "output", "status"),
    [
        ("linux", None, "", "unsupported"),
        ("linux", "docker", "denied", "error"),
        ("linux", "docker", "", "ok"),
        ("linux", "docker", "a\n\nb", "ok"),
    ],
)
def test_docker_action(platform, docker, output, status, monkeypatch):
    monkeypatch.setattr(sys, "platform", platform)
    shell = FakeShell(
        which_table={"docker": docker},
        responses={
            ("docker", "ps", "-q"): ShellResult(int(output == "denied"), output, ""),
            ("docker", "stop", "a", "b"): ShellResult(0, "", ""),
        },
    )
    response = actions.execute_memory_action(
        shell, action_id="stop-docker", target_id="docker", kind="stop_service", confirmed=True
    )
    assert response.status == status
    assert any("stop" in call for call in shell.calls) == ("a\n" in output)


def test_local_llm_actions_and_invalid_pid(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    shell = FakeShell()

    def stop():
        return actions.execute_memory_action(
            shell,
            action_id="stop-llm-runtime",
            target_id="llm",
            kind="stop_service",
            confirmed=True,
        )

    assert stop().status == "unsupported"
    shell.which_table["osascript"] = "osascript"
    for code, expect in [(1, "unsupported"), (0, "ok")]:
        for app in ("Ollama", "LM Studio"):
            shell.responses[("osascript", "-e", f'tell application "{app}" to quit')] = ShellResult(
                code, "", ""
            )
        assert stop().status == expect
    action = actions.execute_memory_action(
        shell,
        action_id="terminate:pid:invalid",
        target_id="pid:invalid",
        kind="terminate_process",
        confirmed=True,
    )
    assert "invalid" in action.message


def test_unavailable_measurements_and_invalid_lines(monkeypatch):
    shell = providers._NullShell()
    assert shell.which("docker") is None
    for platform in ("linux", "win32", "darwin"):
        monkeypatch.setattr(sys, "platform", platform)
        monkeypatch.setattr(Path, "read_text", Mock(side_effect=PermissionError))
        report = discovery.scan_memory(shell)
        assert report.platform == platform
        assert report.consumers == [] and report.system.pressure == "unknown"
    monkeypatch.setattr(
        Path, "read_text", lambda self: "bad\nempty:\nwrong: x\nMemTotal: 500 kB\nMemFree: 200 kB"
    )
    assert system.collect_system_memory(shell, "linux").available_bytes == 200 * 1024
    bad = FakeShell(responses={("sysctl", "-n", "hw.memsize"): ShellResult(0, "broken", "")})
    assert system._collect_hw_memsize(bad) == 0
    assert system.parse_vm_stat("junk") == {}
    assert system.parse_swapusage("junk") is None
    assert planner.default_safety_margin_bytes() > 0
    assert serde._optional_int("123") == 123
    with pytest.raises(TypeError):
        serde._optional_int([])


def test_browser_helpers_and_duplicate_advice(monkeypatch):
    rows = processes.parse_ps_output("PID PPID RSS NAME\n22 1 3000000 Google Chrome Helper")
    assert [row.name for row in rows] == ["Chrome Helper"]
    base = discovery.scan_memory(providers._NullShell())
    report = replace(base, system=replace(base.system, pressure="critical"), consumers=rows)
    suggestions = advisor.advise(report)
    assert "Firefox" not in suggestions[1].reason
    monkeypatch.setattr(advisor, "_browser_suggestion", lambda *_: suggestions[0])
    assert advisor.advise(report) == suggestions[:1]
