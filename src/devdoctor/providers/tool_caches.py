from __future__ import annotations

import json
import os
import re
import stat
import sys
from pathlib import Path

from devdoctor.providers import _openclaw
from devdoctor.providers.agent_sessions import _opencode_data_dir
from devdoctor.providers.base import Provider, _stat_kwargs, guard_deletions
from devdoctor.sizer import (
    SizeResult,
    size_file_from_stat,
    size_many,
    size_path_detailed,
)
from devdoctor.types import (
    AdviceAction,
    CleanupAction,
    CommandAction,
    DeletePathAction,
    DiskUsage,
    Entry,
    HardlinkRecord,
    Risk,
)


def _path_from_output(output: str) -> Path | None:
    for raw in reversed(output.splitlines()):
        value = raw.strip().strip('"')
        if not value or value.lower() in {"undefined", "null", "off"}:
            continue
        return Path(os.path.expandvars(os.path.expanduser(value)))
    return None


def _path_entry(
    provider: Provider,
    path: Path,
    *,
    id_: str,
    label: str,
    risk: Risk,
    actions: tuple[CleanupAction, ...],
    reclaimable: bool | None,
    sizing: SizeResult | None = None,
) -> Entry | None:
    if sizing is None:
        if not path.exists():
            return None
        sizing = size_path_detailed(path)
    provider._note_skipped(list(sizing.skipped_paths))
    if sizing.allocated_bytes <= 0:
        return None
    mtime = sizing.newest_mtime
    estimate = sizing.allocated_bytes if reclaimable is True else None
    entry = Entry(
        provider=provider.name,
        id=id_,
        path=path,
        label=label,
        size_bytes=sizing.allocated_bytes,
        mtime=mtime,
        risk=risk,
        recipe=[],
        usage=DiskUsage(sizing.allocated_bytes, estimate),
        actions=actions,
        hardlinks=sizing.hardlinks,
        **_stat_kwargs(path),
    )
    return guard_deletions(entry, sizing)


def running_under_uv() -> bool:
    """Whether this process is a child of ``uv run`` or ``uvx``.

    Both export ``UV`` (the path of the uv binary) to the process they start, and
    both keep the uv cache locked until it exits. A tool installed with ``uv tool
    install`` runs on its own and sees neither.
    """
    return bool(os.environ.get("UV"))


def _default_uv_cache_dir() -> Path:
    """Where uv keeps its cache when ``uv cache dir`` cannot say (uv's own defaults)."""
    configured = os.environ.get("UV_CACHE_DIR")
    if configured:
        return Path(os.path.expanduser(configured))
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(os.path.expanduser(xdg)) if xdg else Path.home() / ".cache"
    return base / "uv"


class UvCacheProvider(Provider):
    name = "uv-cache"
    family = "python"
    description = "uv package cache"
    platforms = ("darwin", "linux")
    risk = Risk.SAFE
    details = (
        "Uses uv cache dir to identify the active cache and uv cache clean to clear it. "
        "Under uv run or uvx, --force bypasses the parent process's lock. If uv cannot "
        "identify the cache, the fallback location is advice only."
    )

    def discover(self) -> list[Entry]:
        path = None
        if self._shell.which("uv") is not None:
            result = self._probe(["uv", "cache", "dir"])
            if result.returncode == 0:
                path = _path_from_output(result.stdout)
        if path is None or not path.is_absolute():
            # A configured directory can contain unrelated data. Never recursively
            # delete it or run a command against a different, unverified cache.
            fallback = _default_uv_cache_dir()
            entry = _path_entry(
                self,
                fallback,
                id_=str(fallback),
                label=str(fallback),
                risk=Risk.DANGEROUS,
                actions=(
                    AdviceAction(
                        "Could not verify this location with uv cache dir. Check the active "
                        "cache with uv before clearing it."
                    ),
                ),
                reclaimable=False,
            )
        else:
            argv = ["uv", "cache", "clean"]
            if running_under_uv():
                argv.append("--force")
                self.diagnostics.append(
                    "uv-cache: devdoctor is running under uv run or uvx, which holds the uv "
                    "cache lock until it exits; cleanup passes --force to get past it (#127)"
                )
            entry = _path_entry(
                self,
                path,
                id_=str(path),
                label=str(path),
                risk=self.risk,
                actions=(CommandAction(tuple(argv)),),
                reclaimable=True,
            )
        return [entry] if entry is not None else []


class PnpmStoreProvider(Provider):
    name = "pnpm-store"
    family = "javascript"
    description = "pnpm content-addressable package store"
    platforms = ("darwin", "linux")
    risk = Risk.SAFE
    required_binary = "pnpm"
    details = (
        "Uses pnpm store path to find the active store. Cleanup runs pnpm store "
        "prune, which removes only unreferenced packages, so the reclaim estimate is unknown."
    )

    def discover(self) -> list[Entry]:
        result = self._probe(["pnpm", "store", "path"])
        path = _path_from_output(result.stdout) if result.returncode == 0 else None
        if path is None:
            self.diagnostics.append("pnpm-store: could not resolve the active store path")
            return []
        entry = _path_entry(
            self,
            path,
            id_=str(path),
            label=str(path),
            risk=self.risk,
            actions=(CommandAction(("pnpm", "store", "prune")),),
            reclaimable=None,
        )
        return [entry] if entry is not None else []


class BunCacheProvider(Provider):
    name = "bun-cache"
    family = "javascript"
    description = "Bun global package cache"
    platforms = ("darwin", "linux")
    risk = Risk.SAFE
    required_binary = "bun"
    details = "Uses bun pm cache to discover the cache and bun pm cache rm to clear it."

    def discover(self) -> list[Entry]:
        result = self._probe(["bun", "pm", "cache"])
        path = _path_from_output(result.stdout) if result.returncode == 0 else None
        if path is None:
            self.diagnostics.append("bun-cache: could not resolve the global cache path")
            return []
        entry = _path_entry(
            self,
            path,
            id_=str(path),
            label=str(path),
            risk=self.risk,
            actions=(CommandAction(("bun", "pm", "cache", "rm")),),
            reclaimable=True,
        )
        return [entry] if entry is not None else []


class YarnCacheProvider(Provider):
    name = "yarn-cache"
    family = "javascript"
    description = "Yarn shared or project package cache"
    platforms = ("darwin", "linux")
    risk = Risk.SAFE
    required_binary = "yarn"
    details = (
        "Discovers Yarn's configured cache. Project-local .yarn/cache stores are "
        "advice-only because they may be committed for Zero-Installs."
    )

    def discover(self) -> list[Entry]:
        path: Path | None = None
        for argv in (
            ["yarn", "config", "get", "cacheFolder"],
            ["yarn", "cache", "dir"],
        ):
            result = self._probe(argv)
            if result.returncode == 0:
                path = _path_from_output(result.stdout)
            if path is not None:
                break
        if path is None:
            self.diagnostics.append("yarn-cache: could not resolve a cache path")
            return []

        project_local = path.name == "cache" and path.parent.name == ".yarn"
        action: CleanupAction
        risk: Risk
        reclaimable: bool | None
        if project_local:
            action = AdviceAction(
                f"{path} is a project-local Yarn cache and may be committed for "
                "Zero-Installs. Review repository policy before removing it."
            )
            risk = Risk.DANGEROUS
            reclaimable = None
        else:
            action = CommandAction(("yarn", "cache", "clean"))
            risk = Risk.SAFE
            reclaimable = True
        entry = _path_entry(
            self,
            path,
            id_=str(path),
            label=str(path),
            risk=risk,
            actions=(action,),
            reclaimable=reclaimable,
        )
        return [entry] if entry is not None else []


class GoCachesProvider(Provider):
    name = "go-caches"
    family = "go"
    description = "Go build, test, fuzz, and downloaded-module caches"
    platforms = ("darwin", "linux")
    risk = Risk.SAFE
    required_binary = "go"
    details = "Uses go env for configured paths and official go clean cache commands."

    def discover(self) -> list[Entry]:
        result = self._probe(["go", "env", "-json", "GOCACHE", "GOMODCACHE"])
        if result.returncode != 0:
            self.diagnostics.append("go-caches: go env failed")
            return []
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError:
            self.diagnostics.append("go-caches: go env returned invalid JSON")
            return []
        if not isinstance(payload, dict):
            return []

        specs = (
            (
                "build",
                "Go build, test, and fuzz cache",
                payload.get("GOCACHE"),
                CommandAction(("go", "clean", "-cache", "-testcache", "-fuzzcache")),
            ),
            (
                "modules",
                "Go downloaded module cache",
                payload.get("GOMODCACHE"),
                CommandAction(("go", "clean", "-modcache")),
            ),
        )
        entries: list[Entry] = []
        for id_, label, raw_path, action in specs:
            if not isinstance(raw_path, str):
                continue
            path = Path(os.path.expanduser(raw_path))
            entry = _path_entry(
                self,
                path,
                id_=id_,
                label=label,
                risk=self.risk,
                actions=(action,),
                reclaimable=True,
            )
            if entry is not None:
                entries.append(entry)
        return entries


class CargoCacheProvider(Provider):
    name = "cargo-dependency-cache"
    family = "rust"
    description = "Cargo registry archives/sources and git dependency checkouts"
    platforms = ("darwin", "linux")
    risk = Risk.RECLAIMABLE
    details = (
        "Scopes cleanup to registry and git dependency caches under CARGO_HOME; "
        "credentials, configuration, installed binaries, and rustup toolchains are excluded."
    )

    def discover(self) -> list[Entry]:
        home = Path(os.path.expanduser(os.environ.get("CARGO_HOME", "~/.cargo")))
        candidates = (
            home / "registry" / "cache",
            home / "registry" / "src",
            home / "git" / "db",
            home / "git" / "checkouts",
        )
        existing = [path for path in candidates if path.exists()]
        if not existing:
            return []
        total = 0
        hardlinks: list[HardlinkRecord] = []
        skipped: list[Path] = []
        sizings = size_many(existing)
        for sizing in sizings:
            total += sizing.allocated_bytes
            hardlinks.extend(sizing.hardlinks)
            skipped.extend(sizing.skipped_paths)
        self._note_skipped(skipped)
        if total <= 0:
            return []
        entry = Entry(
            provider=self.name,
            id=str(home),
            path=home,
            label=str(home),
            size_bytes=total,
            mtime=None,
            risk=self.risk,
            recipe=[],
            usage=DiskUsage(total, total),
            actions=tuple(DeletePathAction(path) for path in existing),
            hardlinks=tuple(hardlinks),
            **_stat_kwargs(home),
        )
        return [guard_deletions(entry, *sizings)]


class CodexAppServerDaemonPackagesProvider(Provider):
    name = "codex-app-server-daemon-packages"
    family = "agents"
    description = "Codex managed app-server daemon packages"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = (
        "Sizes packages/app-server-daemon under CODEX_HOME (default ~/.codex) as advice only. "
        "Counts installed releases without following the current selection symlink."
    )

    def discover(self) -> list[Entry]:
        home = Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser().absolute()
        packages = home / "packages/app-server-daemon"
        if not packages.is_dir():
            return []
        # The directory sizer skips symlinked subdirectories, including current.
        entry = _path_entry(
            self,
            packages,
            id_=str(packages),
            label="Codex app-server daemon packages",
            risk=self.risk,
            actions=(
                AdviceAction(
                    "Codex uses the selected package to start the app-server daemon. "
                    "Let Codex manage these packages and their updates."
                ),
            ),
            reclaimable=False,
        )
        return [entry] if entry is not None else []


class CodexCliStorageProvider(Provider):
    name = "codex-cli-storage"
    family = "agents"
    description = "Codex plugins, helpers, caches, visualizations and shell snapshots"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = (
        "Reports computer-use, plugins, cache, .tmp, visualizations, shell_snapshots and "
        "vendor_imports under CODEX_HOME (default ~/.codex) separately as advice only."
    )

    def discover(self) -> list[Entry]:
        home = Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser().absolute()
        advice = {
            "computer-use": "Codex stores its computer-use helper and settings here.",
            "plugins": "Use codex plugin remove to uninstall individual Codex plugins.",
            "cache": "Let Codex manage this app and tool cache.",
            ".tmp": "Codex uses this area for plugin data, staging files, and locks.",
            "visualizations": "Review visualizations in Codex and keep any work you need.",
            "shell_snapshots": "These snapshots may contain shell settings. Let Codex manage them.",
            "vendor_imports": "Leave these imported resources for Codex to manage.",
        }
        paths = [
            path for name in advice if not (path := home / name).is_symlink() and path.is_dir()
        ]
        entries: list[Entry] = []
        for path, sizing in zip(paths, size_many(paths), strict=True):
            entry = _path_entry(
                self,
                path,
                id_=str(path),
                label=str(path),
                risk=self.risk,
                actions=(AdviceAction(advice[path.name]),),
                reclaimable=False,
                sizing=sizing,
            )
            if entry is not None:
                entries.append(entry)
        return entries


class CodexBrowserPartitionCacheProvider(Provider):
    name = "codex-browser-partition-cache"
    family = "desktop-apps"
    description = "Codex browser partition cache"
    platforms = ("darwin",)
    risk = Risk.DANGEROUS
    details = (
        "Sizes only ~/Library/Caches/Codex/Default/Partitions/codex-browser-app/Cache/Cache_Data "
        "as advice only."
    )

    def discover(self) -> list[Entry]:
        cache = (
            Path.home().resolve()
            / "Library/Caches/Codex/Default/Partitions/codex-browser-app/Cache/Cache_Data"
        )
        if not cache.is_dir() or cache.resolve() != cache:
            return []
        entry = _path_entry(
            self,
            cache,
            id_=str(cache),
            label="Codex browser partition cache",
            risk=self.risk,
            actions=(AdviceAction("Leave this browser partition cache for Codex to manage."),),
            reclaimable=False,
        )
        return [entry] if entry is not None else []


class CodexDesktopComponentDataProvider(Provider):
    name = "codex-desktop-component-data"
    family = "desktop-apps"
    description = "Codex desktop component and certificate revocation data"
    platforms = ("darwin",)
    risk = Risk.DANGEROUS
    details = (
        "Sizes component_crx_cache, CertificateRevocation, WasmTtsEngine, WidevineCdm, "
        "and OnDeviceHeadSuggestModel under ~/Library/Application Support/Codex as advice only."
    )

    def discover(self) -> list[Entry]:
        profile = Path.home() / "Library/Application Support/Codex"
        advice = {
            profile / "component_crx_cache": "Let Codex manage its downloaded components.",
            profile / "CertificateRevocation": "Let Codex manage its certificate revocation data.",
            profile / "WasmTtsEngine": "Let Codex manage its text-to-speech component.",
            profile / "WidevineCdm": "Let Codex manage its Widevine component.",
            profile / "OnDeviceHeadSuggestModel": "Codex manages its on-device suggestions model.",
        }
        paths = [path for path in advice if path.is_dir()]
        entries: list[Entry] = []
        for path, sizing in zip(paths, size_many(paths), strict=True):
            entry = _path_entry(
                self,
                path,
                id_=str(path),
                label=str(path),
                risk=self.risk,
                actions=(AdviceAction(advice[path]),),
                reclaimable=False,
                sizing=sizing,
            )
            if entry is not None:
                entries.append(entry)
        return entries


class CodexDesktopUpdateStagingProvider(Provider):
    name = "codex-desktop-update-staging"
    family = "desktop-apps"
    description = "Codex desktop Sparkle update staging"
    platforms = ("darwin",)
    risk = Risk.DANGEROUS
    details = (
        "Sizes the Sparkle Installation directory under ~/Library/Caches/com.openai.codex "
        "as advice only. Review updates from the Codex app menu."
    )

    def discover(self) -> list[Entry]:
        staging = (
            Path.home() / "Library/Caches/com.openai.codex/org.sparkle-project.Sparkle/Installation"
        )
        if not staging.is_dir():
            return []
        advice = AdviceAction(
            "Sparkle stages Codex updates here. With Codex active, open its app menu "
            "in the macOS menu bar and choose Check for Updates to review the update. "
            "Follow the prompt when you are ready to install and restart."
        )
        entry = _path_entry(
            self,
            staging,
            id_=str(staging),
            label="Codex desktop update staging",
            risk=self.risk,
            actions=(advice,),
            reclaimable=False,
        )
        return [entry] if entry is not None else []


class ExoEventLogProvider(Provider):
    name = "exo-event-log"
    family = "local-ai"
    description = "exo event-log storage"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = (
        "Sizes the event_log directory under EXO_HOME or exo's platform data directory. "
        "Leave the event logs for exo to manage."
    )

    def discover(self) -> list[Entry]:
        home = Path.home()
        exo_home = os.environ.get("EXO_HOME")
        if exo_home is not None:
            data_home = home / exo_home
        elif sys.platform == "linux":
            xdg_data_home = os.environ.get("XDG_DATA_HOME", str(home / ".local/share"))
            data_home = Path(xdg_data_home) / "exo"
        else:
            data_home = home / ".exo"

        event_log = (data_home / "event_log").absolute()
        if not event_log.is_dir():
            return []
        entry = _path_entry(
            self,
            event_log,
            id_=str(event_log),
            label="exo event log",
            risk=self.risk,
            actions=(AdviceAction("Leave these event logs for exo to manage."),),
            reclaimable=False,
        )
        return [entry] if entry is not None else []


_GROK_BUILD_BINARY_NAME = re.compile(
    r"agent-host-[0-9]+\.[0-9]+\.[0-9]+-(?:macos|linux)-(?:aarch64|x86_64)"
)


def _grok_home() -> Path:
    return Path(os.path.expanduser(os.environ.get("GROK_HOME") or "~/.grok")).absolute()


class GrokBuildBundledSkillsProvider(Provider):
    name = "grok-build-bundled-skills"
    family = "agents"
    description = "Grok Build bundled skills"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = "Sizes only bundled/skills under GROK_HOME (default ~/.grok) as advice only."

    def discover(self) -> list[Entry]:
        skills = _grok_home().resolve() / "bundled/skills"
        if not skills.is_dir() or skills.resolve() != skills:
            return []
        entry = _path_entry(
            self,
            skills,
            id_=str(skills),
            label="Grok Build bundled skills",
            risk=self.risk,
            actions=(AdviceAction("Leave these bundled skills for Grok Build to manage."),),
            reclaimable=False,
        )
        return [entry] if entry is not None else []


class GrokBuildCliBinariesProvider(Provider):
    name = "grok-build-cli-binaries"
    family = "agents"
    description = "Grok Build managed CLI binaries"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = (
        "Sizes versioned agent-host binaries in downloads under GROK_HOME (default ~/.grok). "
        "Reports each installed binary as advice only without following launcher aliases."
    )

    def discover(self) -> list[Entry]:
        downloads = _grok_home() / "downloads"
        try:
            if downloads.is_symlink():
                return []
            paths = sorted(downloads.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            return []
        except OSError:
            self._note_skipped([downloads])
            return []

        advice = AdviceAction(
            "Grok Build launchers can share this installed binary. "
            "Leave installed versions for Grok Build to manage."
        )
        entries: list[Entry] = []
        seen: set[tuple[int, int]] = set()
        skipped: list[Path] = []
        for path in paths:
            if _GROK_BUILD_BINARY_NAME.fullmatch(path.name) is None:
                continue
            try:
                info = path.lstat()
            except OSError:
                skipped.append(path)
                continue
            identity = (info.st_dev, info.st_ino)
            if not stat.S_ISREG(info.st_mode) or identity in seen:
                continue
            seen.add(identity)
            entry = _path_entry(
                self,
                path,
                id_=str(path),
                label=f"Grok Build CLI binary · {path.name}",
                risk=self.risk,
                actions=(advice,),
                reclaimable=False,
                sizing=size_file_from_stat(path, info),
            )
            if entry is not None:
                entries.append(entry)
        self._note_skipped(skipped)
        return entries


class GrokBuildRuntimeProvider(Provider):
    name = "grok-build-runtime"
    family = "agents"
    description = "Grok Build unpacked runtime"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = (
        "Sizes the unpacked runtime under GROK_HOME (default ~/.grok) as advice only. "
        "Installed CLI binaries are measured by grok-build-cli-binaries."
    )

    def discover(self) -> list[Entry]:
        runtime = _grok_home() / "runtime"
        if runtime.is_symlink() or not runtime.is_dir():
            return []
        entry = _path_entry(
            self,
            runtime,
            id_=str(runtime),
            label="Grok Build unpacked runtime",
            risk=self.risk,
            actions=(AdviceAction("Leave the unpacked runtime files for Grok Build to manage."),),
            reclaimable=False,
        )
        return [entry] if entry is not None else []


_OPENCLAW_SERVICE_LOG = re.compile(r"gateway(?:-[A-Za-z0-9_-]+)?(?:\.err)?\.log")
_OPENCLAW_DATED_LOG = re.compile(
    r"openclaw(?:-[a-z0-9-]+)?-[0-9]{4}-[0-9]{2}-[0-9]{2}(?:\.[1-5])?\.log"
)
_OPENCLAW_REPAIR_BACKUP = re.compile(
    r"(?P<session>[A-Za-z0-9][A-Za-z0-9._-]{0,127}(?:-topic-[A-Za-z0-9.!~*'()_%+-]*)?)"
    r"\.jsonl\.bak-[0-9]+-[0-9]{13}"
)


class OpenClawGatewayLogsProvider(Provider):
    name = "openclaw-gateway-logs"
    family = "agents"
    description = "OpenClaw gateway service and structured logs"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = (
        "Sizes known gateway logs in OpenClaw state and macOS service log directories. "
        "Reports log files as advice only."
    )

    def discover(self) -> list[Entry]:
        directories = [state / "logs" for state in _openclaw.state_directories()]
        if sys.platform == "darwin":
            directories.append(Path.home() / "Library" / "Logs" / "openclaw")

        logs: dict[Path, AdviceAction] = {}
        for directory in dict.fromkeys(directories):
            logs.update(self._log_files(directory))

        entries: list[Entry] = []
        for path, sizing in zip(logs, size_many(list(logs)), strict=True):
            entry = _path_entry(
                self,
                path,
                id_=str(path),
                label=str(path),
                risk=self.risk,
                actions=(logs[path],),
                reclaimable=False,
                sizing=sizing,
            )
            if entry is not None:
                entries.append(entry)
        return entries

    def _log_files(self, directory: Path) -> dict[Path, AdviceAction]:
        try:
            if directory.is_symlink():
                return {}
            paths = sorted(directory.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            return {}
        except OSError:
            self._note_skipped([directory])
            return {}

        logs: dict[Path, AdviceAction] = {}
        for path in paths:
            if _OPENCLAW_SERVICE_LOG.fullmatch(path.name):
                advice = (
                    "The gateway may be writing to this service log. Review service log rotation."
                )
            elif _OPENCLAW_DATED_LOG.fullmatch(path.name):
                advice = "OpenClaw manages structured log rotation through logging.maxFileBytes."
            else:
                continue
            try:
                is_file = stat.S_ISREG(path.lstat().st_mode)
            except FileNotFoundError:
                continue  # Rotation can move a file after it was listed.
            except OSError:
                self._note_skipped([path])
                continue
            if is_file:
                logs[path] = AdviceAction(advice)
        return logs


class OpenClawNodeCompileCacheProvider(Provider):
    name = "openclaw-node-compile-cache"
    family = "agents"
    description = "OpenClaw Node compile caches"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = (
        "Reports advice-only footprints for the state-directory compile cache and OpenClaw's "
        "worker cache namespace under the OS temporary directory or NODE_COMPILE_CACHE."
    )

    def discover(self) -> list[Entry]:
        paths = _openclaw.node_compile_cache_directories()
        advice = AdviceAction(
            "OpenClaw uses these files to cache compiled Node modules. "
            "Leave cache maintenance to OpenClaw."
        )
        entries: list[Entry] = []
        for path, sizing in zip(paths, size_many(paths), strict=True):
            entry = _path_entry(
                self,
                path,
                id_=str(path),
                label="OpenClaw Node compile cache",
                risk=self.risk,
                actions=(advice,),
                reclaimable=False,
                sizing=sizing,
            )
            if entry is not None:
                entries.append(entry)
        return entries


class OpenClawNpmPluginPackagesProvider(Provider):
    name = "openclaw-npm-plugin-packages"
    family = "agents"
    description = "OpenClaw managed npm plugin packages"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = (
        "Sizes OpenClaw's managed npm store, including the legacy shared node_modules "
        "and current per-plugin projects. Reports one advice-only entry per store."
    )

    def discover(self) -> list[Entry]:
        stores = _openclaw.npm_plugin_stores()
        advice = AdviceAction(
            "OpenClaw loads installed plugins and their dependencies from this store. "
            "Leave these files for OpenClaw to manage."
        )
        entries: list[Entry] = []
        # One walk per store covers both layouts and counts shared hard links once.
        for store, sizing in zip(stores, size_many(stores), strict=True):
            entry = _path_entry(
                self,
                store,
                id_=str(store),
                label="OpenClaw npm plugin packages",
                risk=self.risk,
                actions=(advice,),
                reclaimable=False,
                sizing=sizing,
            )
            if entry is not None:
                entries.append(entry)
        return entries


class OpenClawTranscriptBackupsProvider(Provider):
    name = "openclaw-transcript-backups"
    family = "agents"
    description = "OpenClaw session transcript repair backups"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = (
        "Sizes legacy transcript-repair backups in OpenClaw's per-agent sessions "
        "directories. Reports one advice-only entry per directory."
    )

    def discover(self) -> list[Entry]:
        entries: list[Entry] = []
        for agent in _openclaw.agent_directories():
            directory = agent / "sessions"
            if not directory.is_symlink():
                entry = self._backup_entry(directory)
                if entry is not None:
                    entries.append(entry)
        return entries

    def _backup_entry(self, directory: Path) -> Entry | None:
        try:
            paths = sorted(directory.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError:
            self._note_skipped([directory])
            return None

        files: dict[Path, os.stat_result] = {}
        skipped: list[Path] = []
        for path in paths:
            match = _OPENCLAW_REPAIR_BACKUP.fullmatch(path.name)
            if match is None or match["session"].endswith(".trajectory"):
                continue
            try:
                info = path.lstat()
            except OSError:
                skipped.append(path)
                continue
            if stat.S_ISREG(info.st_mode):
                files[path] = info
        self._note_skipped(skipped)
        if not files:
            return None

        count = len(files)
        noun = "file" if count == 1 else "files"
        return _openclaw.history_entry(
            self.name,
            directory,
            files,
            label=f"OpenClaw transcript repair backups · {count:,} {noun}",
            advice=(
                "OpenClaw keeps the original transcript here when it repairs a session. "
                "These copies can hold conversation history. "
                "Keep them available for recovery until you have reviewed them."
            ),
        )


class OpenCodeBinCacheProvider(Provider):
    name = "opencode-bin-cache"
    family = "agents"
    description = "OpenCode cached tools"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = "Reports only opencode/bin under XDG_CACHE_HOME (default ~/.cache) as advice."

    def discover(self) -> list[Entry]:
        base = Path(os.environ.get("XDG_CACHE_HOME") or "~/.cache").expanduser().absolute()
        directory = base / "opencode" / "bin"
        if directory.parent.is_symlink() or directory.is_symlink() or not directory.is_dir():
            return []
        entry = _path_entry(
            self,
            directory,
            id_=str(directory),
            label="OpenCode cached tools",
            risk=self.risk,
            actions=(AdviceAction("Leave these tools for OpenCode to manage."),),
            reclaimable=False,
        )
        return [entry] if entry is not None else []


_OPENCODE_LOG_NAME = re.compile(
    r"opencode(?:-[A-Za-z0-9._-]+)?\.log|dev\.log|[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{6}\.log"
)


class OpenCodeLogsProvider(Provider):
    name = "opencode-logs"
    family = "agents"
    description = "OpenCode diagnostic logs"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = (
        "Sizes current and legacy OpenCode diagnostic logs in its XDG data directory "
        "as advice-only entries."
    )

    def discover(self) -> list[Entry]:
        directory = _opencode_data_dir().absolute() / "log"
        try:
            if directory.is_symlink():
                return []
            paths = sorted(directory.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            return []
        except OSError:
            self._note_skipped([directory])
            return []

        advice = AdviceAction(
            "OpenCode uses these logs for troubleshooting and may still be appending to them. "
            "Leave log management to OpenCode."
        )
        entries: list[Entry] = []
        skipped: list[Path] = []
        for path in paths:
            if _OPENCODE_LOG_NAME.fullmatch(path.name) is None:
                continue
            try:
                info = path.lstat()
            except OSError:
                skipped.append(path)
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            entry = _path_entry(
                self,
                path,
                id_=str(path),
                label=f"OpenCode diagnostic log · {path.name}",
                risk=self.risk,
                actions=(advice,),
                reclaimable=False,
                sizing=size_file_from_stat(path, info),
            )
            if entry is not None:
                entries.append(entry)
        self._note_skipped(skipped)
        return entries


class NuGetCacheProvider(Provider):
    name = "nuget-caches"
    family = "dotnet"
    description = "NuGet global packages, HTTP, temp, and plugin caches"
    platforms = ("darwin", "linux")
    risk = Risk.SAFE
    required_binary = "dotnet"
    details = "Uses dotnet nuget locals all --list and clears each reported cache explicitly."

    def discover(self) -> list[Entry]:
        result = self._probe(["dotnet", "nuget", "locals", "all", "--list"])
        if result.returncode != 0:
            self.diagnostics.append("nuget-caches: dotnet nuget locals failed")
            return []
        entries: list[Entry] = []
        for line in result.stdout.splitlines():
            kind, separator, raw_path = line.partition(":")
            if not separator or not raw_path.strip():
                continue
            normalized = kind.strip().lower().replace(" ", "-")
            path = Path(os.path.expanduser(raw_path.strip()))
            entry = _path_entry(
                self,
                path,
                id_=normalized,
                label=f"NuGet {kind.strip()}",
                risk=self.risk,
                actions=(CommandAction(("dotnet", "nuget", "locals", kind.strip(), "--clear")),),
                reclaimable=True,
            )
            if entry is not None:
                entries.append(entry)
        return entries


class CondaCacheProvider(Provider):
    name = "conda-package-caches"
    family = "conda"
    description = "Conda package caches"
    platforms = ("darwin", "linux")
    risk = Risk.RECLAIMABLE
    required_binary = "conda"
    details = (
        "Discovers configured package directories from conda info. conda clean "
        "removes only eligible packages/tarballs, so the reclaim estimate is unknown."
    )

    def discover(self) -> list[Entry]:
        payload = self._conda_info()
        raw_paths = payload.get("pkgs_dirs") if payload is not None else None
        if not isinstance(raw_paths, list):
            return []
        paths = [
            Path(os.path.expanduser(raw_path))
            for raw_path in raw_paths
            if isinstance(raw_path, str) and Path(os.path.expanduser(raw_path)).exists()
        ]
        if not paths:
            return []
        total = 0
        hardlinks: list[HardlinkRecord] = []
        skipped: list[Path] = []
        for path in paths:
            sizing = size_path_detailed(path)
            total += sizing.allocated_bytes
            hardlinks.extend(sizing.hardlinks)
            skipped.extend(sizing.skipped_paths)
        self._note_skipped(skipped)
        if total <= 0:
            return []
        return [
            Entry(
                provider=self.name,
                id="packages",
                path=paths[0] if len(paths) == 1 else None,
                label=f"Conda package caches ({len(paths)} location(s))",
                size_bytes=total,
                mtime=None,
                risk=self.risk,
                recipe=[],
                usage=DiskUsage(total, None),
                actions=(CommandAction(("conda", "clean", "--packages", "--tarballs", "--yes")),),
                hardlinks=tuple(hardlinks),
            )
        ]

    def _conda_info(self) -> dict[str, object] | None:
        result = self._probe(["conda", "info", "--json"])
        if result.returncode != 0:
            self.diagnostics.append("conda-package-caches: conda info failed")
            return None
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError:
            self.diagnostics.append("conda-package-caches: conda info returned invalid JSON")
            return None
        return payload if isinstance(payload, dict) else None


class CondaEnvironmentsProvider(CondaCacheProvider):
    name = "conda-environments"
    description = "Non-base Conda environments"
    risk = Risk.DANGEROUS
    details = (
        "Lists non-base environments individually; removal always requires dangerous approval."
    )

    def discover(self) -> list[Entry]:
        payload = self._conda_info()
        if payload is None:
            return []
        root_prefix = payload.get("root_prefix")
        raw_envs = payload.get("envs")
        if not isinstance(raw_envs, list):
            return []
        entries: list[Entry] = []
        for raw_path in raw_envs:
            if not isinstance(raw_path, str) or raw_path == root_prefix:
                continue
            path = Path(os.path.expanduser(raw_path))
            entry = _path_entry(
                self,
                path,
                id_=str(path),
                label=path.name,
                risk=self.risk,
                actions=(
                    CommandAction(("conda", "env", "remove", "--prefix", str(path), "--yes")),
                ),
                reclaimable=None,
            )
            if entry is not None:
                entries.append(entry)
        return entries
