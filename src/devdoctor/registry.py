from __future__ import annotations

import os
from importlib import resources
from pathlib import Path

import yaml

from devdoctor.ports import Shell
from devdoctor.providers.agent_sessions import (
    ClaudeCodeSessionsProvider,
    CodexRuntimeStateProvider,
    CodexSessionsProvider,
    OpenClawSessionsProvider,
    OpenClawTaskRunsProvider,
    OpenCodeSessionsProvider,
)
from devdoctor.providers.base import PathProvider, Provider
from devdoctor.providers.docker import DockerProvider
from devdoctor.providers.git_worktrees import GitWorktreeProvider
from devdoctor.providers.huggingface import HuggingFaceProvider
from devdoctor.providers.large_files import LargeFilesProvider
from devdoctor.providers.lm_studio import LMStudioProvider
from devdoctor.providers.mobile import AndroidSdkProvider, XcodeProvider
from devdoctor.providers.ollama import OllamaProvider
from devdoctor.providers.project_artifacts import (
    AndroidBuildProvider,
    CargoTargetsProvider,
    NodeModulesProvider,
    ProjectArtifactIndex,
    TerraformProvider,
    ToxNoxProvider,
)
from devdoctor.providers.time_machine import TimeMachineSnapshotsProvider
from devdoctor.providers.tool_caches import (
    BunCacheProvider,
    CargoCacheProvider,
    CodexAppServerDaemonPackagesProvider,
    CodexBrowserPartitionCacheProvider,
    CodexCliStorageProvider,
    CodexDesktopComponentDataProvider,
    CodexDesktopUpdateStagingProvider,
    CondaCacheProvider,
    CondaEnvironmentsProvider,
    ExoEventLogProvider,
    GoCachesProvider,
    GrokBuildBundledSkillsProvider,
    GrokBuildCliBinariesProvider,
    GrokBuildRuntimeProvider,
    NuGetCacheProvider,
    OpenClawGatewayLogsProvider,
    OpenClawNodeCompileCacheProvider,
    OpenClawNpmPluginPackagesProvider,
    OpenClawTranscriptBackupsProvider,
    OpenCodeBinCacheProvider,
    OpenCodeLogsProvider,
    PnpmStoreProvider,
    UvCacheProvider,
    YarnCacheProvider,
)
from devdoctor.providers.venv import VenvProvider


class DuplicateProviderError(ValueError):
    """Two providers share a name."""


# Built-in providers. Keep registration explicit so IDs, availability checks,
# and provider ordering remain stable as the catalog grows.
_CLASS_PROVIDERS: list[type[Provider]] = [
    DockerProvider,
    AndroidBuildProvider,
    AndroidSdkProvider,
    BunCacheProvider,
    CargoCacheProvider,
    CargoTargetsProvider,
    ClaudeCodeSessionsProvider,
    CodexAppServerDaemonPackagesProvider,
    CodexBrowserPartitionCacheProvider,
    CodexCliStorageProvider,
    CodexDesktopComponentDataProvider,
    CodexDesktopUpdateStagingProvider,
    CodexRuntimeStateProvider,
    CodexSessionsProvider,
    CondaCacheProvider,
    CondaEnvironmentsProvider,
    ExoEventLogProvider,
    GitWorktreeProvider,
    GoCachesProvider,
    GrokBuildBundledSkillsProvider,
    GrokBuildCliBinariesProvider,
    GrokBuildRuntimeProvider,
    HuggingFaceProvider,
    LargeFilesProvider,
    LMStudioProvider,
    OllamaProvider,
    OpenClawSessionsProvider,
    OpenClawTaskRunsProvider,
    OpenCodeSessionsProvider,
    NodeModulesProvider,
    NuGetCacheProvider,
    OpenClawGatewayLogsProvider,
    OpenClawNodeCompileCacheProvider,
    OpenClawNpmPluginPackagesProvider,
    OpenClawTranscriptBackupsProvider,
    OpenCodeBinCacheProvider,
    OpenCodeLogsProvider,
    PnpmStoreProvider,
    TerraformProvider,
    TimeMachineSnapshotsProvider,
    ToxNoxProvider,
    UvCacheProvider,
    VenvProvider,
    XcodeProvider,
    YarnCacheProvider,
]


def provider_class(name: str) -> type[Provider] | None:
    """The built-in provider class registered under ``name``; None for YAML or unknown ones."""
    return next((cls for cls in _CLASS_PROVIDERS if cls.name == name), None)


def load_providers(shell: Shell) -> list[Provider]:
    """Load and sort all providers. Fails on duplicate names."""
    project_index = ProjectArtifactIndex()
    providers: list[Provider] = []
    for cls in _CLASS_PROVIDERS:
        # Project-artifact providers (NodeModulesProvider and its subclasses) and the
        # git worktree provider share one filesystem walk per scan.
        if issubclass(cls, (NodeModulesProvider, GitWorktreeProvider)):
            providers.append(cls(shell, index=project_index))
        else:
            providers.append(cls(shell))

    yaml_path = _locate_paths_yaml()
    yaml_text = yaml_path.read_text()
    yaml_docs = yaml.safe_load(yaml_text) or []
    if not isinstance(yaml_docs, list):
        raise ValueError(f"{yaml_path}: expected a top-level list of provider specs")

    for spec in yaml_docs:
        if not isinstance(spec, dict):
            raise ValueError(
                f"{yaml_path}: every entry must be a mapping; got {type(spec).__name__}"
            )
        providers.append(PathProvider.from_yaml(spec, shell))

    _check_unique_names(providers)
    providers.sort(key=lambda p: p.name)
    return providers


def _locate_paths_yaml() -> Path:
    override = os.environ.get("DEVDOCTOR_PATHS_YAML")
    if override:
        return Path(override)
    # Package-bundled default.
    with resources.as_file(resources.files("devdoctor.data") / "paths.yaml") as p:
        return Path(p)


def _check_unique_names(providers: list[Provider]) -> None:
    seen: dict[str, Provider] = {}
    dupes: dict[str, list[str]] = {}
    for p in providers:
        if p.name in seen:
            dupes.setdefault(p.name, [type(seen[p.name]).__name__]).append(type(p).__name__)
        else:
            seen[p.name] = p
    if dupes:
        msg = "; ".join(f"{name}: {sources}" for name, sources in dupes.items())
        raise DuplicateProviderError(f"duplicate provider name(s): {msg}")
