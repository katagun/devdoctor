from __future__ import annotations

from pathlib import Path

import pytest

from devdoctor.providers import project_artifacts
from devdoctor.providers.project_artifacts import (
    AndroidBuildProvider,
    CargoTargetsProvider,
    NodeModulesProvider,
    ProjectArtifactIndex,
    ToxNoxProvider,
)
from devdoctor.types import AdviceAction, DeletePathAction, Risk
from tests.conftest import FakeShell


def _payload(path: Path, size: int = 64) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def test_project_index_feeds_all_artifact_providers(
    tmp_path: Path,
    monkeypatch,
) -> None:
    root = tmp_path / "projects"
    monkeypatch.setenv("DEVDOCTOR_PROJECT_ROOTS", str(root))

    node = root / "node"
    _payload(node / "package.json")
    _payload(node / "pnpm-lock.yaml")
    _payload(node / "node_modules" / "pkg" / "index.js")

    cargo = root / "cargo"
    _payload(cargo / "Cargo.toml")
    _payload(cargo / "target" / "debug" / "app")

    android = root / "android"
    _payload(android / "build.gradle.kts")
    _payload(android / "build" / "outputs" / "app.apk")

    python = root / "python"
    _payload(python / "tox.ini")
    _payload(python / ".tox" / "py312" / "marker")
    _payload(python / ".nox" / "lint" / "marker")

    index = ProjectArtifactIndex()
    shell = FakeShell()
    providers = (
        NodeModulesProvider(shell, index=index),
        CargoTargetsProvider(shell, index=index),
        AndroidBuildProvider(shell, index=index),
        ToxNoxProvider(shell, index=index),
    )

    entries = {provider.name: provider.discover() for provider in providers}

    assert [entry.path for entry in entries["node-project-dependencies"]] == [node / "node_modules"]
    assert [entry.path for entry in entries["cargo-targets"]] == [cargo / "target"]
    assert [entry.path for entry in entries["android-project-builds"]] == [android / "build"]
    assert {entry.path for entry in entries["tox-nox-environments"]} == {
        python / ".tox",
        python / ".nox",
    }
    assert all(
        isinstance(entry.actions[0], DeletePathAction)
        for rows in entries.values()
        for entry in rows
    )


def test_node_modules_without_lockfile_is_dangerous_advice(
    tmp_path: Path,
    monkeypatch,
) -> None:
    root = tmp_path / "projects"
    monkeypatch.setenv("DEVDOCTOR_PROJECT_ROOTS", str(root))
    project = root / "unlocked"
    _payload(project / "package.json")
    _payload(project / "node_modules" / "pkg" / "index.js")

    [entry] = NodeModulesProvider(FakeShell()).discover()

    assert entry.risk == Risk.DANGEROUS
    assert entry.reclaimable_bytes is None
    assert isinstance(entry.actions[0], AdviceAction)


def test_project_index_does_not_follow_symlinked_artifacts(
    tmp_path: Path,
    monkeypatch,
) -> None:
    root = tmp_path / "projects"
    monkeypatch.setenv("DEVDOCTOR_PROJECT_ROOTS", str(root))
    project = root / "linked"
    external = tmp_path / "external"
    _payload(project / "package.json")
    _payload(project / "package-lock.json")
    _payload(external / "pkg" / "index.js")
    (project / "node_modules").symlink_to(external, target_is_directory=True)

    assert NodeModulesProvider(FakeShell()).discover() == []


def test_project_index_finds_projects_nested_under_dot_directories(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Agent and git worktrees live behind dot-directories; they must be walked."""
    root = tmp_path / "projects"
    monkeypatch.setenv("DEVDOCTOR_PROJECT_ROOTS", str(root))

    worktree = root / "repo" / ".worktrees" / "feature-branch"
    _payload(worktree / "package.json")
    _payload(worktree / "package-lock.json")
    _payload(worktree / "node_modules" / "pkg" / "index.js")

    agent_worktree = root / "repo" / ".claude" / "worktrees" / "some-task"
    _payload(agent_worktree / "package.json")
    _payload(agent_worktree / "package-lock.json")
    _payload(agent_worktree / "node_modules" / "pkg" / "index.js")

    found = {entry.path for entry in NodeModulesProvider(FakeShell()).discover()}

    assert found == {
        worktree / "node_modules",
        agent_worktree / "node_modules",
    }


def _two_of_each(root: Path) -> None:
    for name in ("web", "api"):
        _payload(root / name / "package.json")
        _payload(root / name / "node_modules" / "pkg" / "index.js")
    _payload(root / "web" / "pnpm-lock.yaml")  # api has none: dangerous advice
    for name in ("cli", "lib"):
        _payload(root / name / "Cargo.toml")
        _payload(root / name / "target" / "debug" / "app")
        _payload(root / f"{name}-android" / "build.gradle")
        _payload(root / f"{name}-android" / "build" / "out.apk")
        _payload(root / f"{name}-py" / "tox.ini")
        _payload(root / f"{name}-py" / ".tox" / "py312" / "marker")


@pytest.mark.parametrize(
    "provider_cls",
    [NodeModulesProvider, CargoTargetsProvider, AndroidBuildProvider, ToxNoxProvider],
)
def test_discover_selected_is_discover_narrowed_to_the_selection(
    tmp_path: Path, monkeypatch, provider_cls
) -> None:
    root = tmp_path / "projects"
    monkeypatch.setenv("DEVDOCTOR_PROJECT_ROOTS", str(root))
    _two_of_each(root)
    provider = provider_cls(FakeShell(), index=ProjectArtifactIndex())
    everything = provider.discover()
    assert len(everything) == 2
    first = everything[0].id
    for ids in (
        frozenset(),
        frozenset({first}),
        frozenset(e.id for e in everything),
        frozenset({"/nope"}),
        frozenset({first, "/nope"}),
    ):
        assert provider.discover_selected(ids) == [e for e in everything if e.id in ids]


def test_only_the_selected_node_modules_are_sized(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "projects"
    monkeypatch.setenv("DEVDOCTOR_PROJECT_ROOTS", str(root))
    _two_of_each(root)
    sized: list[Path] = []
    real = project_artifacts.size_many

    def spy(paths, **kwargs):
        sized.extend(paths)
        return real(paths, **kwargs)

    monkeypatch.setattr(project_artifacts, "size_many", spy)
    target = root / "web" / "node_modules"
    NodeModulesProvider(FakeShell(), index=ProjectArtifactIndex()).discover_selected(
        frozenset({str(target)})
    )
    assert sized == [target]


def test_project_index_never_walks_into_vcs_metadata(
    tmp_path: Path,
    monkeypatch,
) -> None:
    root = tmp_path / "projects"
    monkeypatch.setenv("DEVDOCTOR_PROJECT_ROOTS", str(root))

    buried = root / "repo" / ".git" / "modules" / "vendored"
    _payload(buried / "package.json")
    _payload(buried / "package-lock.json")
    _payload(buried / "node_modules" / "pkg" / "index.js")

    assert NodeModulesProvider(FakeShell()).discover() == []


def test_project_index_never_walks_into_pruned_tool_caches(
    tmp_path: Path,
    monkeypatch,
) -> None:
    root = tmp_path / "projects"
    monkeypatch.setenv("DEVDOCTOR_PROJECT_ROOTS", str(root))

    for cache_dir in (".terraform", ".next", ".gradle", ".mypy_cache"):
        buried = root / "repo" / cache_dir / "vendored"
        _payload(buried / "package.json")
        _payload(buried / "package-lock.json")
        _payload(buried / "node_modules" / "pkg" / "index.js")

    assert NodeModulesProvider(FakeShell()).discover() == []


def test_project_index_finds_projects_nested_below_a_marker(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A marker resets the depth budget, so monorepos inside worktrees stay reachable."""
    root = tmp_path / "projects"
    monkeypatch.setenv("DEVDOCTOR_PROJECT_ROOTS", str(root))

    repo = root / "github" / "org" / "repo"
    _payload(repo / "package.json")

    # absolute depth 7 — beyond the old flat cap of 6, but only 4 below `repo`
    nested = repo / ".worktrees" / "feature" / "apps" / "web"
    _payload(nested / "package.json")
    _payload(nested / "package-lock.json")
    _payload(nested / "node_modules" / "pkg" / "index.js")

    found = {entry.path for entry in NodeModulesProvider(FakeShell()).discover()}

    assert nested / "node_modules" in found


def test_project_index_still_bounds_unmarked_depth(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Without markers to reset it, the walk stays bounded."""
    root = tmp_path / "projects"
    monkeypatch.setenv("DEVDOCTOR_PROJECT_ROOTS", str(root))

    buried = root.joinpath(*[f"level{n}" for n in range(9)])
    _payload(buried / "package.json")
    _payload(buried / "package-lock.json")
    _payload(buried / "node_modules" / "pkg" / "index.js")

    assert NodeModulesProvider(FakeShell()).discover() == []


@pytest.mark.parametrize("marker", ["directory", "pointer", "bare", "root"])
def test_git_data_is_advice_even_for_safe_artifacts(tmp_path, monkeypatch, marker):
    monkeypatch.setenv("DEVDOCTOR_PROJECT_ROOTS", str(tmp_path))
    project = tmp_path / "project"
    _payload(project / "tox.ini")
    artifact = project / ".tox"
    repo = artifact if marker == "root" else artifact / "py312" / "src"
    _payload(repo / "local.py")
    if marker == "bare":
        _payload(repo / "HEAD")
        (repo / "refs").mkdir()
        (repo / "objects").mkdir()
    elif marker == "pointer":
        (repo / ".git").write_text("gitdir: /elsewhere")
    else:
        (repo / ".git").mkdir()

    provider = ToxNoxProvider(FakeShell())
    [entry] = provider.discover()
    [selected] = provider.discover_selected(frozenset({entry.id}))
    for result in (entry, selected):
        assert result.risk is Risk.DANGEROUS
        assert result.footprint_bytes >= 64
        assert result.reclaimable_bytes is None
        assert result.recipe == []
        [action] = result.actions
        assert isinstance(action, AdviceAction)
        assert str(repo) in action.message


def test_links_to_repositories_are_not_followed(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVDOCTOR_PROJECT_ROOTS", str(tmp_path))
    project = tmp_path / "project"
    _payload(project / "tox.ini")
    _payload(project / ".git" / "HEAD")
    _payload(project / ".nox" / "marker")
    (project / ".nox" / "link").symlink_to(project, target_is_directory=True)
    [entry] = ToxNoxProvider(FakeShell()).discover()
    assert entry.actions == (DeletePathAction(project / ".nox"),)
