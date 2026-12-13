from pathlib import Path

import pytest

from devdoctor.providers.base import Provider
from devdoctor.registry import DuplicateProviderError, load_providers
from tests.conftest import FakeShell


def test_load_providers_returns_sorted_by_name():
    providers = load_providers(FakeShell())
    names = [p.name for p in providers]
    assert names == sorted(names)
    assert len({p.provider_id for p in providers}) == len(providers)
    assert all(p.provider_id and p.family for p in providers)


def test_load_providers_includes_yaml_entries():
    providers = load_providers(FakeShell())
    names = {p.name for p in providers}
    assert "uv-cache" in names
    assert "pip-cache" in names


def test_registry_includes_expanded_ecosystem_providers():
    providers = {provider.name: provider for provider in load_providers(FakeShell())}

    assert {
        "node-project-dependencies",
        "pnpm-store",
        "yarn-cache",
        "bun-cache",
        "go-caches",
        "cargo-dependency-cache",
        "cargo-targets",
        "xcode-development-data",
        "android-sdk-storage",
        "android-project-builds",
        "conda-package-caches",
        "conda-environments",
        "nuget-caches",
        "tox-nox-environments",
        "git-worktrees",
    } <= providers.keys()
    assert providers["go-caches"].family == "go"
    assert providers["cargo-targets"].family == "rust"
    assert providers["android-sdk-storage"].family == "android"
    assert providers["git-worktrees"].family == "vcs"


def test_downloads_provider_is_dangerous_and_advice_only():
    """Downloads holds user files we can't auto-reclaim, so it must default
    to dangerous risk and use an advice echo (never a raw rm -rf)."""
    providers = load_providers(FakeShell())
    downloads = next((p for p in providers if p.name == "downloads"), None)
    assert downloads is not None, "downloads provider missing from paths.yaml"
    assert downloads.risk.value == "dangerous"
    # PathProvider keeps the raw recipe template as recipe_template.
    tmpl = downloads.recipe_template
    assert len(tmpl) == 1
    assert tmpl[0].startswith("echo '")
    assert "rm -rf {path}" not in tmpl[0]


def test_duplicate_yaml_names_raises(tmp_path: Path, monkeypatch):
    yaml_text = """
- name: same
  description: a
  risk: safe
  platforms: [darwin]
  paths: [~/x]
  recipe: "rm -rf {path}"
- name: same
  description: b
  risk: safe
  platforms: [darwin]
  paths: [~/y]
  recipe: "rm -rf {path}"
"""
    yaml_file = tmp_path / "p.yaml"
    yaml_file.write_text(yaml_text)
    monkeypatch.setenv("DEVDOCTOR_PATHS_YAML", str(yaml_file))
    with pytest.raises(DuplicateProviderError, match="same"):
        load_providers(FakeShell())


def test_env_override_replaces_default_yaml(tmp_path: Path, monkeypatch):
    yaml_file = tmp_path / "p.yaml"
    yaml_file.write_text(
        "- name: custom\n  description: x\n  risk: safe\n  platforms: [darwin, linux]\n"
        "  paths: [~/x]\n  recipe: 'rm -rf {path}'\n"
    )
    monkeypatch.setenv("DEVDOCTOR_PATHS_YAML", str(yaml_file))
    providers = load_providers(FakeShell())
    names = {p.name for p in providers}
    assert "custom" in names
    assert "pip-cache" not in names  # env override replaced the default
    assert "uv-cache" in names  # class providers are not part of the YAML catalogue


def test_malformed_yaml_raises_with_clear_message(tmp_path: Path, monkeypatch):
    yaml_file = tmp_path / "p.yaml"
    yaml_file.write_text(
        "- name: bad\n  risk: maybe\n  platforms: [darwin]\n  paths: [~/x]\n  recipe: 'x'\n"
    )
    monkeypatch.setenv("DEVDOCTOR_PATHS_YAML", str(yaml_file))
    with pytest.raises(ValueError, match="risk"):
        load_providers(FakeShell())


def test_specialized_selection_cannot_bypass_more_specific_discovery():
    """Subclasses post-processing full results must handle selected results too."""
    for provider in load_providers(FakeShell()):
        cls = type(provider)
        if cls.discover_selected is Provider.discover_selected:
            continue  # The default calls self.discover() directly.
        mro = cls.mro()
        full = next(base for base in mro if "discover" in vars(base))
        selected = next(base for base in mro if "discover_selected" in vars(base))
        assert mro.index(selected) <= mro.index(full), provider.name
