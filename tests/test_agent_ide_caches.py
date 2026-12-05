"""AI agent and IDE storage coverage (#83)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from devdoctor.registry import load_providers
from devdoctor.types import AdviceAction, DeletePathAction, Risk
from tests.conftest import FakeShell


def _provider(name: str):
    return next(p for p in load_providers(FakeShell()) if p.name == name)


def _payload(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "blob").write_bytes(b"x" * 512)


@pytest.mark.parametrize(
    ("name", "family", "risk"),
    [
        ("vscode-extension-downloads", "desktop-apps", Risk.SAFE),
        ("cursor-extension-downloads", "desktop-apps", Risk.SAFE),
        ("cursor-updater-cache", "desktop-apps", Risk.SAFE),
        ("vscode-logs", "desktop-apps", Risk.SAFE),
        ("cursor-logs", "desktop-apps", Risk.SAFE),
        ("editor-extensions", "desktop-apps", Risk.RECLAIMABLE),
        ("codex-desktop-cache", "desktop-apps", Risk.RECLAIMABLE),
        ("codex-desktop-artifact-sessions", "desktop-apps", Risk.DANGEROUS),
        ("codex-desktop-component-data", "desktop-apps", Risk.DANGEROUS),
        ("codex-desktop-update-staging", "desktop-apps", Risk.DANGEROUS),
        ("codex-app-server-daemon-packages", "agents", Risk.DANGEROUS),
        ("codex-cli-storage", "agents", Risk.DANGEROUS),
        ("codex-runtimes-cache", "agents", Risk.RECLAIMABLE),
        ("exo-event-log", "local-ai", Risk.DANGEROUS),
        ("exo-models", "local-ai", Risk.RECLAIMABLE),
    ],
)
def test_catalogue_names_family_and_risk(name: str, family: str, risk: Risk) -> None:
    provider = _provider(name)
    assert (provider.family, provider.risk) == (family, risk)


def test_downloads_logs_and_models_are_plain_deletions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    expected = {
        "vscode-extension-downloads": "Library/Application Support/Code/CachedExtensionVSIXs",
        "cursor-logs": "Library/Application Support/Cursor/logs",
        "codex-runtimes-cache": ".cache/codex-runtimes",
        "exo-models": ".exo/models",
    }
    for rel in expected.values():
        _payload(home / rel)

    for name, rel in expected.items():
        [entry] = _provider(name).discover()
        assert entry.path == home / rel
        assert entry.actions == (DeletePathAction(home / rel),)
        assert entry.reclaimable_bytes == entry.footprint_bytes


def test_installed_editor_extensions_are_advice_per_editor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Extensions are the user's editor setup: sized and shown, uninstalled only
    # through the editor, never removed by DevDoctor.
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    for editor in (".vscode", ".cursor", ".windsurf"):
        _payload(home / editor / "extensions" / "publisher.ext-1.0.0")

    entries = sorted(_provider("editor-extensions").discover(), key=lambda e: str(e.path))

    assert [e.path for e in entries] == [
        home / ".cursor" / "extensions",
        home / ".vscode" / "extensions",
        home / ".windsurf" / "extensions",
    ]
    for entry in entries:
        assert entry.reclaimable_bytes is None
        assert all(isinstance(action, AdviceAction) for action in entry.actions)
        assert "--uninstall-extension" in " ".join(a.message for a in entry.actions)


@pytest.mark.parametrize(
    ("platform", "exo_home", "xdg_override", "expected_base"),
    [
        ("darwin", None, False, "home/.exo"),
        ("darwin", None, True, "home/.exo"),
        ("darwin", "custom exo", True, "home/custom exo"),
        ("linux", None, False, "home/.local/share/exo"),
        ("linux", None, True, "xdg/exo"),
        ("linux", "absolute", True, "custom exo"),
    ],
)
def test_exo_event_log_is_advice_only_at_the_active_data_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    exo_home: str | None,
    xdg_override: bool,
    expected_base: str,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("EXO_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    if exo_home is not None:
        monkeypatch.setenv(
            "EXO_HOME", str(tmp_path / "custom exo") if exo_home == "absolute" else exo_home
        )
    if xdg_override:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))

    base = tmp_path / expected_base
    event_log = base / "event_log"
    for other_base in {home / ".exo", home / ".local/share/exo", tmp_path / "xdg/exo"} - {base}:
        _payload(other_base / "event_log")
    _payload(base / "exo_log")
    _payload(base / "models")

    provider = _provider("exo-event-log")
    assert provider.platforms == ("darwin", "linux")
    with monkeypatch.context() as platform_env:
        platform_env.setattr(sys, "platform", platform)
        assert provider.available()
        assert provider.discover() == []
        event_log.write_bytes(b"not a directory")
        assert provider.discover() == []
        event_log.unlink()
        _payload(event_log / "master")
        _payload(event_log / "api")
        [entry] = provider.discover()

    assert entry.path == event_log
    assert entry.footprint_bytes == 1024
    assert entry.reclaimable_bytes is None
    assert entry.risk is Risk.DANGEROUS
    assert entry.recipe == []
    [advice] = entry.cleanup_actions()
    assert isinstance(advice, AdviceAction)
    assert "for exo to manage" in advice.message


def test_codex_desktop_offers_only_verified_cache_paths(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    codex = home / "Library" / "Application Support" / "Codex"
    codex_caches = home / "Library" / "Caches" / "Codex"
    caches = {
        codex / "GraphiteDawnCache",
        codex / "Default" / "Cache",
        codex / "Default" / "Code Cache",
        codex / "Default" / "GPUCache",
        codex / "Default" / "DawnGraphiteCache",
        codex / "Default" / "DawnWebGPUCache",
        codex_caches / "Default" / "Cache",
        codex_caches / "Default" / "Code Cache",
    }
    artifacts = codex / "artifact-sessions"
    for path in caches | {
        artifacts,
        codex / "component_crx_cache",
        codex / "CertificateRevocation",
        codex / "WasmTtsEngine",
        codex / "WidevineCdm",
        codex / "OnDeviceHeadSuggestModel",
        codex / "Cache",
        codex / "Default" / "Local Storage",
        codex / "Default" / "IndexedDB",
        codex_caches,
        codex_caches / "Cache",
        codex_caches / "Default" / "Partitions" / "other" / "Code Cache",
    }:
        _payload(path)

    entries = _provider("codex-desktop-cache").discover()
    assert {entry.path for entry in entries} == caches
    for entry in entries:
        assert entry.path is not None
        assert entry.cleanup_actions() == (DeletePathAction(entry.path),)
        assert entry.reclaimable_bytes == entry.footprint_bytes == 512

    [entry] = _provider("codex-desktop-artifact-sessions").discover()
    assert entry.path == artifacts
    assert entry.footprint_bytes == 512
    assert entry.reclaimable_bytes is None
    [advice] = entry.cleanup_actions()
    assert isinstance(advice, AdviceAction)
    assert "artifact sessions" in advice.message


@pytest.mark.parametrize("symlinked", [False, True])
def test_codex_desktop_component_and_certificate_data_are_advice_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, symlinked: bool
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    profile = home / "Library" / "Application Support" / "Codex"
    expected = {
        profile / "component_crx_cache": "downloaded components",
        profile / "CertificateRevocation": "revocation data",
        profile / "WasmTtsEngine": "text-to-speech component",
        profile / "WidevineCdm": "Widevine component",
        profile / "OnDeviceHeadSuggestModel": "on-device suggestions model",
    }
    _payload(profile / "extensions_crx_cache")
    _payload(profile / "Default" / "CertificateRevocation")
    _payload(profile / "Default" / "WasmTtsEngine")
    _payload(profile / "WidevineCdm.old")
    _payload(home / "Library" / "Caches" / "Codex" / "OnDeviceHeadSuggestModel")

    provider = _provider("codex-desktop-component-data")
    assert provider.platforms == ("darwin",)
    assert provider.discover() == []

    for path in expected:
        if symlinked:
            target = tmp_path / "relocated" / path.name
            _payload(target / "1.0")
            path.symlink_to(target, target_is_directory=True)
        else:
            _payload(path / "1.0")

    entries = {entry.path: entry for entry in provider.discover()}
    assert entries.keys() == expected.keys()
    for path, purpose in expected.items():
        entry = entries[path]
        assert entry.footprint_bytes == 512
        assert entry.reclaimable_bytes is None
        assert entry.risk is Risk.DANGEROUS
        assert entry.recipe == []
        [advice] = entry.cleanup_actions()
        assert isinstance(advice, AdviceAction)
        assert purpose in advice.message


@pytest.mark.parametrize("symlinked", [False, True])
def test_codex_desktop_update_staging_is_advice_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, symlinked: bool
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    caches = home / "Library" / "Caches"
    sparkle = caches / "com.openai.codex" / "org.sparkle-project.Sparkle"
    staging = sparkle / "Installation"
    _payload(sparkle / "Launcher")
    _payload(sparkle / "Downloads")
    _payload(caches / "com.example.app" / "org.sparkle-project.Sparkle" / "Installation")

    provider = _provider("codex-desktop-update-staging")
    assert provider.platforms == ("darwin",)
    assert provider.discover() == []

    if symlinked:
        target = tmp_path / "staged update"
        _payload(target / "payload" / "Codex.app")
        staging.symlink_to(target, target_is_directory=True)
    else:
        _payload(staging / "payload" / "Codex.app")

    [entry] = provider.discover()
    assert entry.path == staging
    assert entry.footprint_bytes == 512
    assert entry.reclaimable_bytes is None
    assert entry.recipe == []
    [advice] = entry.cleanup_actions()
    assert isinstance(advice, AdviceAction)
    assert "app menu" in advice.message
    assert "Check for Updates" in advice.message


@pytest.mark.parametrize("configured", [False, True], ids=["default", "CODEX_HOME"])
def test_codex_app_server_daemon_packages_count_releases_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, configured: bool
) -> None:
    home = tmp_path / "home"
    default = home / ".codex"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    codex = default
    if configured:
        codex = tmp_path / "custom Codex [home]"
        monkeypatch.setenv("CODEX_HOME", str(codex))
        _payload(default / "packages/app-server-daemon/releases/default-only")

    packages = codex / "packages/app-server-daemon"
    older = packages / "releases/0.172.0"
    latest = packages / "releases/0.174.0"
    _payload(older / "bin")
    _payload(latest / "bin")
    _payload(codex / "packages/standalone/releases/0.174.0")
    (packages / "current").symlink_to(latest.relative_to(packages), target_is_directory=True)

    [entry] = _provider("codex-app-server-daemon-packages").discover()
    assert entry.path == packages
    assert entry.footprint_bytes == 2 * 512
    assert entry.reclaimable_bytes is None
    [advice] = entry.cleanup_actions()
    assert isinstance(advice, AdviceAction)


@pytest.mark.parametrize("configured", [False, True])
def test_codex_cli_reports_only_selected_directories_as_advice(
    tmp_path: Path, monkeypatch, configured: bool
) -> None:
    home = tmp_path / "home"
    default = home / ".codex"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    codex = default
    if configured:
        codex = tmp_path / "custom Codex [home]"
        monkeypatch.setenv("CODEX_HOME", str(codex))
        _payload(default / "plugins")

    expected = {codex / name for name in ("computer-use", "plugins", ".tmp", "cache")}
    for path in expected | {codex / "sessions", codex / "worktrees"}:
        _payload(path)
    (codex / "auth.json").write_text("{}")

    entries = _provider("codex-cli-storage").discover()
    assert {entry.path for entry in entries} == expected
    for entry in entries:
        assert entry.footprint_bytes == 512
        assert entry.reclaimable_bytes is None
        [advice] = entry.cleanup_actions()
        assert isinstance(advice, AdviceAction)
