import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from devdoctor.cli import build_cli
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


def test_openclaw_node_compile_cache_reports_both_default_layouts_as_advice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("OPENCLAW_HOME", raising=False)
    monkeypatch.delenv("OPENCLAW_STATE_DIR", raising=False)
    monkeypatch.delenv("NODE_COMPILE_CACHE", raising=False)
    temp = tmp_path / "os-tmp"
    monkeypatch.setenv("TMPDIR", str(temp))
    legacy = tmp_path / ".openclaw/tmp/node-compile-cache"
    current = temp / "node-compile-cache/openclaw"
    _file(legacy / "v22-build" / "cached-module")
    _file(current / "2026.12.5" / "build-hash" / "cached-module")
    _file(legacy.parent / "jiti" / "other-cache")
    _file(current.parent / "another-app" / "other-cache")

    shell = FakeShell()
    provider = next(p for p in load_providers(shell) if p.name == "openclaw-node-compile-cache")
    assert provider.family == "agents"
    assert provider.available()
    entries = provider.discover()
    assert {entry.path for entry in entries} == {legacy.resolve(), current.resolve()}
    for entry in entries:
        assert entry.footprint_bytes == 1000
        assert entry.reclaimable_bytes is None
        assert entry.risk is Risk.DANGEROUS
        assert entry.recipe == []
        [advice] = entry.cleanup_actions()
        assert isinstance(advice, AdviceAction)
    assert not shell.calls


def test_openclaw_node_compile_cache_honors_state_and_shared_base_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    openclaw_home = tmp_path / "service-home"
    state = tmp_path / "custom OpenClaw"
    temp = tmp_path / "os-tmp"
    shared_base = tmp_path / "shared Node cache"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("OPENCLAW_HOME", str(openclaw_home))
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(state))
    monkeypatch.setenv("TMPDIR", str(temp))
    monkeypatch.setenv("NODE_COMPILE_CACHE", str(shared_base))

    configured = state / "tmp/node-compile-cache"
    profile = openclaw_home / ".openclaw-dev/tmp/node-compile-cache"
    current = shared_base / "openclaw"
    _file(configured / "cached-module")
    _file(profile / "cached-module")
    _file(current / "2026.12.5" / "build-hash" / "cached-module")
    _file(shared_base / "another-app" / "cached-module")
    _file(shared_base / "cached-module")
    _file(temp / "node-compile-cache/openclaw" / "default-cache")
    _file(home / ".openclaw/tmp/node-compile-cache" / "default-cache")
    (openclaw_home / ".openclaw-alias").symlink_to(
        openclaw_home / ".openclaw-dev", target_is_directory=True
    )
    provider = tool_caches.OpenClawNodeCompileCacheProvider(FakeShell())

    assert {entry.path: entry.footprint_bytes for entry in provider.discover()} == {
        configured.resolve(): 1000,
        current.resolve(): 1000,
    }

    monkeypatch.delenv("OPENCLAW_STATE_DIR")
    assert {entry.path: entry.footprint_bytes for entry in provider.discover()} == {
        profile.resolve(): 1000,
        current.resolve(): 1000,
    }


def test_openclaw_node_compile_cache_scopes_shared_base_inside_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(tmp_path))
    shared_base = tmp_path / "tmp/node-compile-cache"
    monkeypatch.setenv("NODE_COMPILE_CACHE", str(shared_base))
    current = shared_base / "openclaw"
    target = shared_base / "another-app"
    _file(current / "cached-module")
    _file(target / "other-cache")
    provider = tool_caches.OpenClawNodeCompileCacheProvider(FakeShell())

    assert {entry.path: entry.footprint_bytes for entry in provider.discover()} == {
        current.resolve(): 1000,
    }

    (current / "cached-module").unlink()
    current.rmdir()
    current.symlink_to(target, target_is_directory=True)
    assert provider.discover() == []


@pytest.mark.parametrize(
    ("legacy", "current"),
    [(True, False), (False, True), (True, True)],
    ids=["legacy", "per-plugin", "coexisting"],
)
def test_openclaw_npm_plugin_packages_are_advice_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, legacy: bool, current: bool
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("OPENCLAW_HOME", raising=False)
    monkeypatch.delenv("OPENCLAW_STATE_DIR", raising=False)
    state = tmp_path / ".openclaw"
    store = state / "npm"
    legacy_modules = store / "node_modules"
    current_modules = store / "projects" / "sample-plugin" / "node_modules"
    if legacy:
        _file(legacy_modules / "sample-plugin" / "index.js")
    if current:
        _file(current_modules / "sample-plugin" / "index.js")
    if legacy and current:
        (current_modules / "shared.js").hardlink_to(legacy_modules / "sample-plugin" / "index.js")
        (store / "projects" / "legacy-alias").symlink_to(legacy_modules, target_is_directory=True)
    _file(state / "git" / "another-plugin" / "index.js")
    _file(state / "extensions" / "local-plugin" / "index.js")

    shell = FakeShell()
    provider = next(p for p in load_providers(shell) if p.name == "openclaw-npm-plugin-packages")
    assert provider.family == "agents"
    assert provider.available()
    [entry] = provider.discover()
    assert entry.path == store.resolve()
    assert entry.footprint_bytes == (2000 if legacy and current else 1000)
    assert entry.reclaimable_bytes is None
    assert entry.risk is Risk.DANGEROUS
    assert entry.recipe == []
    [advice] = entry.cleanup_actions()
    assert isinstance(advice, AdviceAction)
    assert not shell.calls


def test_openclaw_npm_plugin_packages_follow_state_and_profile_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    state_home = tmp_path / "service-home"
    override = tmp_path / "custom OpenClaw"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("OPENCLAW_HOME", str(state_home))
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(override))
    default = state_home / ".openclaw"
    profile = state_home / ".openclaw-dev"
    _file(override / "npm" / "node_modules" / "plugin" / "index.js")
    _file(default / "npm" / "node_modules" / "plugin" / "index.js")
    _file(profile / "npm" / "projects" / "plugin" / "node_modules" / "plugin" / "index.js")
    _file(home / ".openclaw" / "npm" / "node_modules" / "plugin" / "index.js")
    _file(tmp_path / "outside" / "node_modules" / "plugin" / "index.js")
    (state_home / ".openclaw-alias").symlink_to(default, target_is_directory=True)
    linked_store = state_home / ".openclaw-linked" / "npm"
    linked_store.parent.mkdir()
    linked_store.symlink_to(tmp_path / "outside", target_is_directory=True)
    provider = tool_caches.OpenClawNpmPluginPackagesProvider(FakeShell())

    assert [entry.path for entry in provider.discover()] == [(override / "npm").resolve()]

    monkeypatch.delenv("OPENCLAW_STATE_DIR")
    assert [entry.path for entry in provider.discover()] == [
        (default / "npm").resolve(),
        (profile / "npm").resolve(),
    ]


def test_openclaw_npm_packages_are_excluded_from_project_dependency_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    state = tmp_path / "custom-state"
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(state))
    monkeypatch.setenv("DEVDOCTOR_PROJECT_ROOTS", str(tmp_path))
    paths_yaml = tmp_path / "paths.yaml"
    paths_yaml.write_text("[]\n")
    monkeypatch.setenv("DEVDOCTOR_PATHS_YAML", str(paths_yaml))
    store = state / "npm"
    app = tmp_path / "regular-app"
    for project in (store, store / "projects" / "sample-plugin", app):
        _file(project / "node_modules" / "dependency" / "index.js")
        (project / "package.json").write_text("{}")
        (project / "package-lock.json").write_text("{}")

    result = CliRunner().invoke(build_cli(FakeShell()), ["scan", "--coverage", "--json"])

    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    entries = {entry["provider"]: entry for entry in report["entries"]}
    assert len(report["entries"]) == 2
    assert entries["node-project-dependencies"]["path"] == str(app / "node_modules")
    entry = entries["openclaw-npm-plugin-packages"]
    assert entry["path"] == str(store.resolve())
    assert entry["footprint_bytes"] == 2008
    assert [action["kind"] for action in entry["actions"]] == ["advice"]
    assert report["coverage"]["classified_bytes"] == 3008
    assert all(
        not Path(row["path"]).is_relative_to(store.resolve())
        for row in report["coverage"]["unclassified"]
    )


def test_transcript_backups_only_claim_regular_repair_copies(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    agents = tmp_path / ".openclaw" / "agents"
    sessions = agents / "main" / "sessions"
    backup = _file(sessions / "test_run-001.jsonl.bak-1001-1796130008285")
    topic = _file(sessions / "test_run-002-topic-work%2Ftopic.jsonl.bak-1001-1796130008285")
    duplicate = sessions / "test_run-001.jsonl.bak-1001-1796130008286"
    duplicate.hardlink_to(backup)
    for name in (
        "test_run-001.jsonl",
        "test_run-001.jsonl.reset.2026-12-04T12-00-00Z",
        "test_run-001.jsonl.deleted.2026-12-04T12-00-00Z",
        "test_run-001.jsonl.bak.2026-12-04T12-00-00Z",
        "test_run-001.jsonl.bak-1001-1796130008285.tmp",
        "test_run-001.trajectory.jsonl",
        "test_run-001.trajectory.jsonl.bak-1001-1796130008285",
        "sessions.json",
        "sessions.json.bak-1001-1796130008285",
    ):
        _file(sessions / name)
    (sessions / "link.jsonl.bak-1001-1796130008285").symlink_to(backup)
    _file(sessions / "folder.jsonl.bak-1001-1796130008285" / backup.name)
    _file(agents / "main" / "agent" / "openclaw-agent.sqlite")
    _file(tmp_path / "elsewhere" / "sessions" / "other.jsonl.bak-1001-1796130008285")
    (agents / "linked").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    (agents / "other").mkdir()
    (agents / "other" / "sessions").symlink_to(sessions, target_is_directory=True)

    shell = FakeShell()
    provider = next(p for p in load_providers(shell) if p.name == "openclaw-transcript-backups")
    assert provider.family == "agents"
    assert provider.available()
    [entry] = provider.discover()

    assert entry.path == sessions
    assert entry.label == "OpenClaw transcript repair backups · 3 files"
    assert set(entry.coverage_paths) == {backup, topic, duplicate}
    assert entry.footprint_bytes == 2000
    assert entry.reclaimable_bytes is None
    assert entry.risk is Risk.DANGEROUS
    assert entry.recipe == []
    [advice] = entry.cleanup_actions()
    assert isinstance(advice, AdviceAction)
    assert "can hold conversation history" in advice.message
    assert not shell.calls


def test_transcript_backups_follow_state_and_profile_overrides(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    state_home = tmp_path / "service-home"
    override = tmp_path / "custom OpenClaw"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("OPENCLAW_HOME", str(state_home))
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(override))
    filename = "session.jsonl.bak-1001-1796130008285"
    configured = _file(override / "agents" / "main" / "sessions" / filename)
    default = _file(state_home / ".openclaw" / "agents" / "main" / "sessions" / filename)
    second = _file(state_home / ".openclaw" / "agents" / "second" / "sessions" / filename)
    profile = _file(state_home / ".openclaw-dev" / "agents" / "main" / "sessions" / filename)
    (state_home / ".openclaw-alias").symlink_to(state_home / ".openclaw", target_is_directory=True)
    _file(home / ".openclaw" / "agents" / "main" / "sessions" / filename)
    provider = tool_caches.OpenClawTranscriptBackupsProvider(FakeShell())

    assert [entry.coverage_paths for entry in provider.discover()] == [(configured,)]

    monkeypatch.delenv("OPENCLAW_STATE_DIR")
    assert {entry.coverage_paths for entry in provider.discover()} == {
        (default,),
        (second,),
        (profile,),
    }


def test_coverage_counts_backups_and_history_once_without_hiding_other_files(tmp_path, monkeypatch):
    home = tmp_path / "home"
    paths_yaml = tmp_path / "paths.yaml"
    paths_yaml.write_text("[]\n")
    monkeypatch.setenv("DEVDOCTOR_PATHS_YAML", str(paths_yaml))
    sessions = home / ".openclaw" / "agents" / "main" / "sessions"
    _file(sessions / "test_run.jsonl.bak-1001-1796130008285")
    _file(sessions / "test_run.jsonl")
    _file(sessions / "sessions.json")
    _file(sessions / "test_run.trajectory.jsonl")
    _file(sessions / "unrelated.txt")

    result = CliRunner().invoke(build_cli(FakeShell()), ["scan", "--coverage", "--json"])

    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert sorted((e["provider"], e["size_bytes"]) for e in report["entries"]) == [
        ("openclaw-sessions", 1000),
        ("openclaw-sessions", 2000),
        ("openclaw-transcript-backups", 1000),
    ]
    assert "test_run" not in result.output
    assert report["coverage"]["classified_bytes"] == 4000
    assert report["coverage"]["unclassified"] == [
        {"path": str(sessions.resolve()), "bytes": 1000, "files_only": False}
    ]
