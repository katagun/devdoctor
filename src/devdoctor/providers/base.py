from __future__ import annotations

import glob
import logging
import os
import shlex
import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, ClassVar, TypedDict

from devdoctor.ports import Shell
from devdoctor.sizer import SizeResult, size_many, stat_fields
from devdoctor.types import (
    AdviceAction,
    CleanupAction,
    CommandAction,
    DeletePathAction,
    DiskUsage,
    Entry,
    Risk,
    ShellResult,
)

logger = logging.getLogger(__name__)

# Cap the number of paths we quote back in a diagnostic so a directory with
# thousands of unreadable entries can't bloat the message (or the snapshot the
# Report is serialized into).
_DIAGNOSTIC_SAMPLE = 3
_RM_RECIPE_ARGC = 3

# How long discovery waits for a tool it asks a question of.
PROBE_TIMEOUT_S = 30.0


def guard_deletions(entry: Entry, *sizings: SizeResult) -> Entry:
    """Withhold the entire entry if any recursive target could destroy Git data."""
    if not any(isinstance(a, DeletePathAction) and a.recursive for a in entry.actions):
        return entry
    for sizing in sizings:
        if sizing.repository is not None:
            reason = f"Found a Git repository or worktree at {sizing.repository}."
        elif sizing.skipped_paths:
            reason = "Could not check the entire directory for Git repositories."
        else:
            continue
        usage = entry.usage or DiskUsage(entry.size_bytes, None)
        return replace(
            entry,
            risk=Risk.DANGEROUS,
            actions=(AdviceAction(f"{reason} Review the files manually before removal."),),
            recipe=[],
            usage=replace(usage, reclaimable_bytes=None),
        )
    return entry


class Provider(ABC):
    """Base class for all providers. A Provider's single job is to discover
    entries. Execution is handled uniformly by cleanup.run against
    entry.recipe — providers do not execute their own recipes.
    """

    name: ClassVar[str]
    description: ClassVar[str]
    platforms: ClassVar[tuple[str, ...]]
    risk: ClassVar[Risk]
    required_binary: ClassVar[str | None] = None
    details: ClassVar[str | None] = None
    family: ClassVar[str] = "other"

    def __init__(self, shell: Shell) -> None:
        self._shell = shell
        # Human-readable notes accumulated during discover(): paths the sizer
        # skipped, discovery commands that failed, etc. discovery.scan drains
        # these into Report.diagnostics after calling discover(). A fresh
        # provider instance is built per scan, so this never leaks across scans.
        self.diagnostics: list[str] = []

    def _probe(self, argv: list[str], *, timeout: float = PROBE_TIMEOUT_S) -> ShellResult:
        """Run a tool to ask it something during discovery, never waiting for ever.

        A tool that hangs (a wedged daemon, a CLI waiting on the network) answers
        like one that failed, so its provider falls back or says so and the scan,
        and every identical scan waiting on it, moves on.
        """
        try:
            return self._shell.run(argv, check=False, timeout=timeout)
        except subprocess.TimeoutExpired:
            return ShellResult(124, "", f"{argv[0]} did not answer within {timeout:.0f}s")

    def _note_skipped(self, paths: list[Path]) -> None:
        """Log and record paths the sizer could not read during a walk.

        Same control flow as before (the bytes were already silently omitted);
        this only surfaces the omission so a wrong-looking total is explained
        rather than mysterious.
        """
        if not paths:
            return
        sample = ", ".join(str(p) for p in paths[:_DIAGNOSTIC_SAMPLE])
        suffix = ", ..." if len(paths) > _DIAGNOSTIC_SAMPLE else ""
        msg = (
            f"{self.name}: skipped {len(paths)} path(s) while sizing "
            f"(permission denied or vanished): {sample}{suffix}"
        )
        logger.warning("%s", msg)
        self.diagnostics.append(msg)

    def available(self) -> bool:
        current = _normalize_platform(sys.platform)
        if current not in self.platforms:
            return False
        if self.required_binary is None:
            return True
        return self._shell.which(self.required_binary) is not None

    @property
    def provider_id(self) -> str:
        """Stable provider identity; current names remain valid IDs."""
        return self.name

    @abstractmethod
    def discover(self) -> list[Entry]: ...

    def discover_selected(self, ids: frozenset[str]) -> list[Entry]:
        """The entries ``discover()`` would report now whose (provider-local) id is in ``ids``.

        A web cleanup re-checks only what it will act on. This default is correct for
        every provider and no faster; a provider that finds its candidates cheaply
        overrides it and measures only the selected ones.
        """
        if not ids:
            return []
        return [entry for entry in self.discover() if entry.id in ids]

    @classmethod
    def explain_failure(cls, argv: tuple[str, ...], detail: str) -> str | None:
        """The message for one of this provider's cleanup commands that failed, or None.

        ``detail`` is the command's own error text. A provider that knows why its
        command fails, and what the user can do about it, returns ``detail`` followed
        by that remedy as one last line; None keeps ``detail`` as is.
        """
        return None


def _normalize_platform(raw: str) -> str:
    if raw.startswith("linux"):
        return "linux"
    if raw == "darwin":
        return "darwin"
    return raw


_ALLOWED_PLATFORMS = frozenset({"darwin", "linux"})


class EntryStatKwargs(TypedDict, total=False):
    uid: int | None
    gid: int | None
    mode: int | None
    owner: str | None
    group: str | None
    perms: str | None


def _stat_kwargs(path: Path) -> EntryStatKwargs:
    """Return the stat-field kwargs for Entry(...) construction.

    Empty dict when stat fails, so callers can use
    `Entry(..., **_stat_kwargs(p))` unconditionally and let Entry's
    defaults (None) fill in for missing / permission-denied paths.
    """
    fields = stat_fields(path)
    if fields is None:
        return {}
    return {
        "uid": fields.uid,
        "gid": fields.gid,
        "mode": fields.mode,
        "owner": fields.owner,
        "group": fields.group,
        "perms": fields.perms,
    }


@dataclass
class PathProvider(Provider):
    """A provider backed by a YAML entry. One instance per YAML record.

    Emits one Entry per resolved path. Labels use the absolute path so globbed
    entries remain distinguishable. Recipes are templated with shlex.quote on
    the resolved path to prevent shell injection from filename content.
    """

    # Instance-level attrs (Provider expects these as ClassVar on subclasses; we
    # override them per instance for YAML-driven providers).
    name: str = ""  # type: ignore[misc]
    description: str = ""  # type: ignore[misc]
    platforms: tuple[str, ...] = ()  # type: ignore[misc]
    risk: Risk = Risk.SAFE  # type: ignore[misc]
    required_binary: str | None = None  # type: ignore[misc]
    family: str = "other"  # type: ignore[misc]

    raw_paths: tuple[str, ...] = field(default_factory=tuple)
    recipe_template: list[str] = field(default_factory=list)

    def __init__(
        self,
        shell: Shell,
        *,
        name: str,
        description: str,
        platforms: tuple[str, ...],
        risk: Risk,
        raw_paths: tuple[str, ...],
        recipe_template: list[str],
        family: str = "other",
    ) -> None:
        super().__init__(shell)
        self.name = name
        self.description = description
        self.platforms = platforms
        self.risk = risk
        self.required_binary = None
        self.raw_paths = raw_paths
        self.recipe_template = recipe_template
        self.family = family

    @classmethod
    def from_yaml(cls, spec: dict[str, Any], shell: Shell) -> PathProvider:
        try:
            name = str(spec["name"])
            description = str(spec.get("description", ""))
            risk_raw = str(spec["risk"])
            platforms_raw = tuple(spec["platforms"])
            paths_raw = tuple(str(p) for p in spec["paths"])
            recipe_raw = spec["recipe"]
            family = str(spec.get("family") or _infer_provider_family(name))
        except KeyError as e:
            raise ValueError(f"paths.yaml entry missing required key: {e}") from e

        try:
            risk = Risk(risk_raw)
        except ValueError as e:
            raise ValueError(f"paths.yaml entry {name!r}: unknown risk {risk_raw!r}") from e

        bad = set(platforms_raw) - _ALLOWED_PLATFORMS
        if bad:
            raise ValueError(
                f"paths.yaml entry {name!r}: unknown platform(s) {sorted(bad)}; "
                f"allowed: {sorted(_ALLOWED_PLATFORMS)}"
            )

        if isinstance(recipe_raw, str):
            recipe_template = [recipe_raw]
        elif isinstance(recipe_raw, list):
            recipe_template = [str(line) for line in recipe_raw]
        else:
            raise ValueError(
                f"paths.yaml entry {name!r}: recipe must be a string or list of strings"
            )

        return cls(
            shell,
            name=name,
            description=description,
            platforms=platforms_raw,
            risk=risk,
            raw_paths=paths_raw,
            recipe_template=recipe_template,
            family=family,
        )

    def available(self) -> bool:
        # Platform only; PathProviders never declare required binaries.
        return _normalize_platform(sys.platform) in self.platforms

    def resolve_paths(self) -> list[Path]:
        """Expand ~, $VARS, and globs in raw_paths; return paths that exist."""
        out: list[Path] = []
        for raw in self.raw_paths:
            expanded = os.path.expanduser(os.path.expandvars(raw))
            if not os.path.isabs(expanded):
                # An unset $VAR stays literal; resolved against the working
                # directory it would offer whatever happens to sit there.
                self.diagnostics.append(
                    f"{self.name}: ignored {raw!r}: not an absolute path once expanded"
                )
                continue
            matches = glob.glob(expanded) if any(c in expanded for c in "*?[") else [expanded]
            for m in matches:
                p = Path(m)
                if p.exists():
                    out.append(p)
        return out

    def discover(self) -> list[Entry]:
        return self._entries(self.resolve_paths())

    def discover_selected(self, ids: frozenset[str]) -> list[Entry]:
        if not ids:
            return []
        # Globs are cheap and decide what exists; only the selected paths are sized.
        return self._entries([p for p in self.resolve_paths() if str(p) in ids])

    def _entries(self, paths: list[Path]) -> list[Entry]:
        entries: list[Entry] = []
        for p, sizing in zip(paths, size_many(paths), strict=True):
            size = sizing.allocated_bytes
            self._note_skipped(list(sizing.skipped_paths))
            quoted = shlex.quote(str(p))
            recipe = [line.format(path=quoted) for line in self.recipe_template]
            actions = _typed_path_actions(recipe, p)
            if p.is_symlink() and p.is_dir():
                # The size above is the target's, but `rm -rf link` only unlinks
                # the link: nothing is freed and the relocation is lost.
                target = os.path.realpath(p)
                recipe = []
                actions = (
                    AdviceAction(
                        f"{p} is a symlink to {target}. DevDoctor does not delete through "
                        f"symlinks; clear {target} yourself to free this space."
                    ),
                )
            mtime = sizing.newest_mtime
            entry = Entry(
                provider=self.name,
                id=str(p),
                path=p,
                label=str(p),
                size_bytes=size,
                mtime=mtime,
                risk=self.risk,
                recipe=recipe,
                usage=DiskUsage(
                    footprint_bytes=size,
                    reclaimable_bytes=(
                        None
                        if self.risk is Risk.DANGEROUS
                        or any(isinstance(action, AdviceAction) for action in actions)
                        else size
                    ),
                    # VM disk images live behind path providers; see devdoctor.sparse.
                    apparent_bytes=sizing.apparent_bytes,
                ),
                actions=actions,
                hardlinks=sizing.hardlinks,
                **_stat_kwargs(p),
            )
            entries.append(guard_deletions(entry, sizing))
        return entries


def _typed_path_actions(lines: list[str], path: Path) -> tuple[CleanupAction, ...]:
    actions: list[CleanupAction] = []
    for line in lines:
        try:
            argv = tuple(shlex.split(line))
        except ValueError:
            actions.append(AdviceAction(f"Could not parse legacy recipe: {line}"))
            continue
        if not argv:
            continue
        if (
            len(argv) == _RM_RECIPE_ARGC
            and argv[0] == "rm"
            and argv[1] in {"-rf", "-fr"}
            and argv[2] == str(path)
        ):
            actions.append(DeletePathAction(path))
        elif argv[0] == "echo":
            actions.append(AdviceAction(" ".join(argv[1:])))
        else:
            actions.append(CommandAction(argv))
    return tuple(actions)


def _infer_provider_family(name: str) -> str:
    exact = {
        "uv-cache": "python",
        "pip-cache": "python",
        "poetry-cache": "python",
        "npm-cache": "javascript",
        "playwright": "javascript",
        "chrome-cache": "browsers",
        "firefox-cache": "browsers",
        "arc-browser-cache": "browsers",
        "vscode-cache": "desktop-apps",
        "cursor-cache": "desktop-apps",
        "slack-service-worker": "desktop-apps",
        "gradle-caches": "java",
        "maven-repo": "java",
        "homebrew-downloads": "system",
        "downloads": "system",
    }
    if family := exact.get(name):
        return family
    if name.startswith(("docker-", "colima-")):
        return "containers"
    return "local-ai"
