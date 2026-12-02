from pathlib import Path

from devdoctor.providers import tool_caches
from devdoctor.registry import load_providers
from devdoctor.types import AdviceAction, Risk
from tests.conftest import FakeShell


def _file(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"log entry\n" * 100)
    return path


def test_openclaw_reports_gateway_logs_as_advice(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("OPENCLAW_HOME", raising=False)
    monkeypatch.delenv("OPENCLAW_STATE_DIR", raising=False)
    state = tmp_path / ".openclaw"
    logs = state / "logs"
    service = {
        _file(logs / "gateway.log"),
        _file(logs / "gateway.err.log"),
    }
    structured = {
        _file(logs / "openclaw-2026-12-02.log"),
        _file(logs / "openclaw-2026-12-02.1.log"),
        _file(tmp_path / ".openclaw-dev" / "logs" / "openclaw-dev-2026-12-02.5.log"),
    }
    _file(logs / "config-audit.jsonl")
    _file(logs / "stability" / "gateway.log")
    _file(state / "agents" / "main" / "sessions" / "transcript.jsonl")
    _file(logs / "openclaw-2026-12-02.6.log")
    (logs / "gateway-link.log").symlink_to(_file(tmp_path / "other.log"))
    (tmp_path / ".openclaw-linked").mkdir()
    (tmp_path / ".openclaw-linked" / "logs").symlink_to(logs, target_is_directory=True)

    shell = FakeShell()
    provider = next(p for p in load_providers(shell) if p.name == "openclaw-gateway-logs")
    assert provider.family == "agents"
    assert provider.available()
    entries = provider.discover()
    assert {entry.path for entry in entries} == service | structured
    for entry in entries:
        assert entry.footprint_bytes == 1000
        assert entry.reclaimable_bytes is None
        assert entry.risk is Risk.DANGEROUS
        [action] = entry.cleanup_actions()
        assert isinstance(action, AdviceAction)
        assert (
            "service log" if entry.path in service else "logging.maxFileBytes"
        ) in action.message
    assert not shell.calls


def test_openclaw_honors_configured_state_and_macos_service_logs(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    state_home = tmp_path / "service-home"
    override = tmp_path / "custom OpenClaw"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("OPENCLAW_HOME", str(state_home))
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(override))
    monkeypatch.setattr(tool_caches.sys, "platform", "darwin")
    default = _file(state_home / ".openclaw" / "logs" / "gateway.log")
    configured = _file(override / "logs" / "gateway.log")
    macos = _file(home / "Library" / "Logs" / "openclaw" / "gateway-dev.log")

    provider = tool_caches.OpenClawGatewayLogsProvider(FakeShell())
    assert {entry.path for entry in provider.discover()} == {configured, macos}

    monkeypatch.delenv("OPENCLAW_STATE_DIR")
    assert {entry.path for entry in provider.discover()} == {default, macos}
