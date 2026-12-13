"""Agent session stores, offered by age (#84).

Transcripts are the user's history, not a cache. Each provider here turns its
store into *session records* and hands them to :func:`bucket_entries`, which
groups them into fixed age buckets: one entry per bucket, never one per
session. A bucket's age is its newest member, so ``--older-than 90d`` selects
exactly the buckets whose every member is at least 90 days old.

Codex and Claude Code offer buckets at or beyond the retention floor, with
one delete action per member. The default is 90 days, configurable through
``DEVDOCTOR_SESSION_RETENTION_DAYS`` with a 30 day minimum. OpenClaw and
OpenCode only report history. Bucket edges stay fixed for stable snapshot ids.
"""

from __future__ import annotations

import os
import re
import sqlite3
import stat as stat_mod
import time
import tomllib
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from devdoctor.providers import _openclaw
from devdoctor.providers.base import Provider, _stat_kwargs, guard_deletions
from devdoctor.sizer import SizeResult, allocated_bytes, size_many
from devdoctor.types import (
    AdviceAction,
    CleanupAction,
    DeletePathAction,
    DiskUsage,
    Entry,
    Risk,
)

RETENTION_ENV = "DEVDOCTOR_SESSION_RETENTION_DAYS"
DEFAULT_RETENTION_DAYS = 90
MIN_RETENTION_DAYS = 30
SECONDS_PER_DAY = 86_400
_A_YEAR = 365

# (lower, upper) in days; upper None is open-ended. Fixed: ids depend on them.
BUCKETS: tuple[tuple[int, int | None], ...] = (
    (0, 30),
    (30, 90),
    (90, 180),
    (180, 365),
    (365, None),
)


def retention_floor_days() -> int:
    """Days a session must be untouched before it is offered; never under 30."""
    raw = os.environ.get(RETENTION_ENV)
    if not raw:
        return DEFAULT_RETENTION_DAYS
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_RETENTION_DAYS
    return max(value, MIN_RETENTION_DAYS)


@dataclass(frozen=True)
class SessionRecord:
    """One session: the paths that are it, when it was last touched, what it occupies."""

    paths: tuple[Path, ...]
    mtime: float
    size_bytes: int
    directory_size: SizeResult | None = None


def _age_bucket(mtime: float, now: float) -> tuple[int, int | None]:
    # A timestamp in the future belongs in the youngest bucket.
    days = max(0.0, (now - mtime) / SECONDS_PER_DAY)
    return next(bucket for bucket in BUCKETS if bucket[1] is None or days < bucket[1])


def _bucket_id(lower: int, upper: int | None) -> str:
    return f"{lower}-{upper}d" if upper is not None else f"{lower}d+"


def _bucket_words(lower: int, upper: int | None) -> str:
    if lower == 0:
        return f"under {upper} days"
    if upper is None:
        return "over a year" if lower == _A_YEAR else f"over {lower} days"
    return f"{lower} to {upper} days"


def bucket_entries(
    provider: Provider,
    root: Path,
    records: Iterable[SessionRecord],
    *,
    title: str,
    noun: str = "sessions",
    now: float | None = None,
) -> list[Entry]:
    """One entry per non-empty age bucket, oldest members first within a bucket.

    ``title`` names the tool ("Codex"); ``root`` is the store, shown as the
    entry's path. Members are deleted one action each: files with ``rm -f``,
    directories recursively.
    """
    clock = time.time() if now is None else now
    floor = retention_floor_days()
    grouped: dict[tuple[int, int | None], list[SessionRecord]] = {b: [] for b in BUCKETS}
    for record in records:
        grouped[_age_bucket(record.mtime, clock)].append(record)

    entries: list[Entry] = []
    stat_kwargs = _stat_kwargs(root)
    for (lower, upper), members in grouped.items():
        if not members:
            continue
        members.sort(key=lambda r: r.mtime)
        size = sum(r.size_bytes for r in members)
        newest = max(r.mtime for r in members)
        offered = lower >= floor
        actions: tuple[CleanupAction, ...]
        if offered:
            actions = tuple(
                DeletePathAction(path, recursive=path.is_dir())
                for record in members
                for path in record.paths
            )
        else:
            actions = (
                AdviceAction(
                    f"Recent history: DevDoctor never offers {noun} untouched for less than "
                    f"{floor} days. Set {RETENTION_ENV} to change the floor (never below "
                    f"{MIN_RETENTION_DAYS})."
                ),
            )
        count = len(members)
        entry = Entry(
            provider=provider.name,
            id=_bucket_id(lower, upper),
            path=root,
            label=(
                f"{title} {noun} untouched {_bucket_words(lower, upper)} · "
                f"{count} {noun if count != 1 else noun.rstrip('s')}"
            ),
            size_bytes=size,
            mtime=newest,
            risk=Risk.RECLAIMABLE if offered else Risk.DANGEROUS,
            recipe=[],
            usage=DiskUsage(size, size if offered else None),
            actions=actions,
            **stat_kwargs,
        )
        entries.append(
            guard_deletions(
                entry, *(r.directory_size for r in members if r.directory_size is not None)
            )
        )
    return entries


def _regular_file(path: Path) -> os.stat_result | None:
    """The lstat of a regular file, or None for a symlink, directory or error."""
    try:
        st = path.lstat()
    except OSError:
        return None
    return st if stat_mod.S_ISREG(st.st_mode) else None


def _real_dir(path: Path) -> bool:
    try:
        return stat_mod.S_ISDIR(path.lstat().st_mode)
    except OSError:
        return False


def _sqlite_files(db: Path, db_stat: os.stat_result) -> Iterator[tuple[Path, os.stat_result]]:
    """The database and its regular -wal and -shm files with their stats."""
    yield db, db_stat
    for suffix in ("-wal", "-shm"):
        sidecar = db.with_name(db.name + suffix)
        if (sidecar_stat := _regular_file(sidecar)) is not None:
            yield sidecar, sidecar_stat


def _count_by_bucket(mtimes: Iterable[float], now: float) -> dict[tuple[int, int | None], int]:
    counts = dict.fromkeys(BUCKETS, 0)
    for mtime in mtimes:
        counts[_age_bucket(mtime, now)] += 1
    return counts


# --- Codex ------------------------------------------------------------------

_CODEX_SESSION = re.compile(r"^rollout-\d{4}-\d{2}-\d{2}T[\d-]+-[0-9a-f-]{36}\.jsonl$")


class CodexSessionsProvider(Provider):
    name = "codex-sessions"
    family = "agent-sessions"
    description = "Codex CLI session transcripts, by age"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = (
        "Groups ~/.codex/sessions/*/rollout-*.jsonl into age buckets. Buckets untouched "
        "for the retention floor (90 days unless DEVDOCTOR_SESSION_RETENTION_DAYS says "
        "otherwise) are offered one file at a time; younger buckets are shown and never "
        "offered. Codex's own thread index and logs (SQLite) are sized as advice only."
    )

    def discover(self) -> list[Entry]:
        home = Path.home() / ".codex"
        sessions = home / "sessions"
        entries: list[Entry] = []
        if _real_dir(sessions):
            entries.extend(bucket_entries(self, sessions, self._records(sessions), title="Codex"))
        indexes = {
            db: db_stat
            for db in sorted(home.glob("*.sqlite"))
            if db.name.startswith(("thread_history", "logs"))
            and (db_stat := _regular_file(db)) is not None
        }
        if indexes:
            files = {
                path: file_stat
                for db, db_stat in indexes.items()
                for path, file_stat in _sqlite_files(db, db_stat)
            }
            size = sum(allocated_bytes(st) for st in files.values())
            entries.append(
                Entry(
                    provider=self.name,
                    id="indexes",
                    path=home,
                    label=f"Codex thread index and logs · {len(indexes)} databases",
                    size_bytes=size,
                    mtime=max(st.st_mtime for st in indexes.values()),
                    risk=Risk.DANGEROUS,
                    recipe=[],
                    usage=DiskUsage(size, None),
                    actions=(
                        AdviceAction(
                            "Codex keeps its thread index and logs in SQLite and prunes "
                            "them itself; DevDoctor never edits a database in place. "
                            "After Codex prunes, VACUUM gives the space back."
                        ),
                    ),
                    coverage_paths=tuple(files),
                    **_stat_kwargs(home),
                )
            )
        return entries

    @staticmethod
    def _records(sessions: Path) -> list[SessionRecord]:
        records: list[SessionRecord] = []
        for dirpath, _dirnames, filenames in os.walk(sessions, followlinks=False):
            for name in filenames:
                if not _CODEX_SESSION.match(name):
                    continue
                path = Path(dirpath) / name
                st = _regular_file(path)
                if st is None:
                    continue
                records.append(SessionRecord((path,), st.st_mtime, allocated_bytes(st)))
        return records


class CodexRuntimeStateProvider(Provider):
    name = "codex-runtime-state"
    family = "agents"
    description = "Codex SQLite runtime state"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = (
        "Sizes state_5.sqlite and its WAL and SHM sidecars as one advice-only entry. "
        "Uses sqlite_home in Codex's config.toml, then CODEX_SQLITE_HOME, then Codex home."
    )

    def discover(self) -> list[Entry]:
        db = self._sqlite_home() / "state_5.sqlite"
        db_stat = _regular_file(db)
        if db_stat is None:
            return []

        files = dict(_sqlite_files(db, db_stat))
        size = sum(allocated_bytes(st) for st in files.values())
        return [
            Entry(
                provider=self.name,
                id="state",
                path=db,
                label="Codex runtime state database",
                size_bytes=size,
                mtime=max(st.st_mtime for st in files.values()),
                risk=self.risk,
                recipe=[],
                usage=DiskUsage(size, None),
                actions=(
                    AdviceAction(
                        "This database and its sidecars hold resumable runtime state. "
                        "Leave these files for Codex to manage."
                    ),
                ),
                coverage_paths=tuple(files),
                **_stat_kwargs(db),
            )
        ]

    def _sqlite_home(self) -> Path:
        codex_home = Path(os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex")).absolute()
        config = codex_home / "config.toml"
        try:
            if config.is_file():
                with config.open("rb") as source:
                    sqlite_home = tomllib.load(source).get("sqlite_home")
                if isinstance(sqlite_home, str) and sqlite_home and "\x00" not in sqlite_home:
                    return codex_home / os.path.expanduser(sqlite_home)
        except (OSError, ValueError):
            self.diagnostics.append(
                f"{self.name}: could not read {config}. Using CODEX_SQLITE_HOME or Codex home."
            )

        env_home = os.environ.get("CODEX_SQLITE_HOME", "").strip()
        return Path(os.path.expanduser(env_home)).absolute() if env_home else codex_home


# --- Claude Code ------------------------------------------------------------

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class ClaudeCodeSessionsProvider(Provider):
    name = "claude-code-sessions"
    family = "agent-sessions"
    description = "Claude Code session transcripts, by age"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = (
        "A session is ~/.claude/projects/<project>/<uuid>.jsonl plus the <uuid>/ directory "
        "beside it (subagent transcripts, tool results); its age is the newest of the two. "
        "Sessions are grouped into age buckets and offered only past the retention floor "
        "(90 days unless DEVDOCTOR_SESSION_RETENTION_DAYS says otherwise). The memory/ "
        "directory and anything else in a project folder are never part of a session."
    )

    def discover(self) -> list[Entry]:
        projects = Path.home() / ".claude" / "projects"
        if not _real_dir(projects):
            return []
        return bucket_entries(self, projects, self._records(projects), title="Claude Code")

    def _records(self, projects: Path) -> list[SessionRecord]:
        files: list[tuple[Path, os.stat_result, Path | None]] = []
        for project in sorted(projects.iterdir()):
            if not _real_dir(project):
                continue
            for transcript in sorted(project.glob("*.jsonl")):
                if not _UUID.match(transcript.stem):
                    continue
                st = _regular_file(transcript)
                if st is None:
                    continue
                sibling = transcript.with_suffix("")
                files.append((transcript, st, sibling if _real_dir(sibling) else None))
        dirs = [sibling for _t, _st, sibling in files if sibling is not None]
        sizings = dict(zip(dirs, size_many(dirs), strict=True))
        records: list[SessionRecord] = []
        for transcript, st, directory in files:
            paths: tuple[Path, ...] = (transcript,)
            mtime, size = st.st_mtime, allocated_bytes(st)
            if directory is not None:
                sizing = sizings[directory]
                self._note_skipped(list(sizing.skipped_paths))
                paths = (transcript, directory)
                size += sizing.allocated_bytes
                if sizing.newest_mtime is not None:
                    mtime = max(mtime, sizing.newest_mtime)
            records.append(
                SessionRecord(
                    paths, mtime, size, sizings.get(directory) if directory is not None else None
                )
            )
        return records


# --- OpenCode ---------------------------------------------------------------


def _opencode_data_dir() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(os.path.expanduser(xdg)) if xdg else Path.home() / ".local" / "share"
    return base / "opencode"


class OpenCodeSessionsProvider(Provider):
    name = "opencode-sessions"
    family = "agent-sessions"
    description = "OpenCode's session database, with sessions counted by age"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = (
        "OpenCode keeps every session in one SQLite database. DevDoctor reads it read-only "
        "to count sessions by age and never edits it: delete old sessions in the app, then "
        "VACUUM gives the space back."
    )

    def discover(self) -> list[Entry]:
        db = _opencode_data_dir() / "opencode.db"
        st = _regular_file(db)
        if st is None:
            return []
        size = sum(allocated_bytes(file_stat) for _, file_stat in _sqlite_files(db, st))
        advice = self._advice(db)
        return [
            Entry(
                provider=self.name,
                id="database",
                path=db,
                label="OpenCode session database",
                size_bytes=size,
                mtime=st.st_mtime,
                risk=Risk.DANGEROUS,
                recipe=[],
                usage=DiskUsage(size, None),
                actions=(AdviceAction(advice),),
                **_stat_kwargs(db),
            )
        ]

    def _advice(self, db: Path) -> str:
        tail = (
            "OpenCode has no retention setting: delete old sessions in the app, then run "
            "VACUUM on the database to give the space back. DevDoctor never edits it."
        )
        mtimes = self._session_mtimes(db)
        if mtimes is None:
            return tail
        counts = _count_by_bucket(mtimes, time.time())
        floor = retention_floor_days()
        old = sum(n for (lower, _upper), n in counts.items() if lower >= floor)
        return f"{len(mtimes)} sessions, {old} untouched for {floor} days or more. {tail}"

    def _session_mtimes(self, db: Path) -> list[float] | None:
        """Epoch seconds of each session's last update, read-only; None when unreadable."""
        uri = f"{db.absolute().as_uri()}?mode=ro"
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=2.0)) as conn:
                # Read the schema and timestamps from the same snapshot during migration.
                conn.execute("BEGIN")
                has_v2 = conn.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'session_v2'"
                ).fetchone()
                query = (
                    "SELECT time_updated FROM session_v2"
                    if has_v2
                    else "SELECT time_updated FROM session"
                )
                rows = conn.execute(query).fetchall()
        except sqlite3.Error as exc:
            self.diagnostics.append(
                f"{self.name}: could not read the session table ({exc}); sizes only"
            )
            return None
        mtimes: list[float] = []
        for (value,) in rows:
            if isinstance(value, (int, float)):
                # Stored in milliseconds; a value that small must be seconds.
                mtimes.append(float(value) / 1000 if value > 10**11 else float(value))
        return mtimes


# --- OpenClaw ---------------------------------------------------------------

# Strip the suffix first so a trajectory and its transcript share one age.
_OPENCLAW_SUFFIX = re.compile(
    r"\.(?:trajectory-path\.json|(?:trajectory\.)?jsonl"
    r"(?:\.(?P<kind>deleted|reset)\."
    r"(?P<stamp>[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}-[0-9]{2}-[0-9]{2}(?:\.[0-9]{3})?Z))?)\Z"
)
_OPENCLAW_STEM = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}(?:-topic-[A-Za-z0-9.!~*'()_%+-]*)?")
_OPENCLAW_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_OPENCLAW_KINDS = {
    "history": "history",
    "reset": "reset archives",
    "deleted": "deleted archives",
}


def _openclaw_advice(agent: Path) -> str:
    """Suggest only a preview. Never turn an arbitrary directory name into CLI text."""
    guidance = (
        "Age cannot show whether a session is protected. "
        "Check the store and planned actions in the same OpenClaw environment."
    )
    fallback = guidance + " Select the matching profile and agent in OpenClaw before previewing."
    if not _OPENCLAW_ID.fullmatch(agent.name):
        return fallback
    selector = ""
    if not os.environ.get("OPENCLAW_STATE_DIR"):
        # An explicit config can point at another profile. Never guess a selector.
        if os.environ.get("OPENCLAW_CONFIG_PATH"):
            return fallback
        state = agent.parent.parent.name
        profile = "default"
        if state != ".openclaw":
            profile = state.removeprefix(".openclaw-")
            if profile == "default" or not _OPENCLAW_ID.fullmatch(profile):
                return fallback
        selector = f" --profile {profile}"
    return f"{guidance} Run openclaw{selector} sessions cleanup --dry-run --agent {agent.name}"


def _openclaw_history_key(name: str) -> tuple[str, str, float | None] | None:
    """Keep distinct resets and deletions separate from the current transcript."""
    suffix = _OPENCLAW_SUFFIX.search(name)
    if suffix is None or not _OPENCLAW_STEM.fullmatch(name[: suffix.start()]):
        return None
    stamp = suffix["stamp"]
    archived = None
    if stamp:
        # Renaming a transcript preserves its old mtime. OpenClaw encodes the
        # archive time in UTC with hyphens in place of the clock's colons.
        try:
            date, clock = stamp.split("T")
            archived = datetime.fromisoformat(f"{date}T{clock.replace('-', ':')}").timestamp()
        except ValueError:
            return None
    return name[: suffix.start()], suffix["kind"] or "history", archived


class OpenClawTaskRunsProvider(Provider):
    name = "openclaw-task-runs"
    family = "agents"
    description = "OpenClaw task run databases"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = (
        "Reports tasks/runs.sqlite and its WAL and SHM files together for each profile. "
        "Reads file metadata only and never offers cleanup."
    )

    def discover(self) -> list[Entry]:
        entries = []
        for state in _openclaw.state_directories():
            db = state / "tasks" / "runs.sqlite"
            if not _real_dir(state) or not _real_dir(db.parent):
                continue
            if (st := _regular_file(db)) is None:
                continue
            entries.append(
                _openclaw.history_entry(
                    self.name,
                    db,
                    dict(_sqlite_files(db, st)),
                    label=f"OpenClaw task runs · {state.name}",
                    advice="This database can contain active task state. Let OpenClaw manage it.",
                )
            )
        return entries


class OpenClawSessionsProvider(Provider):
    name = "openclaw-sessions"
    family = "agent-sessions"
    description = "OpenClaw history, reset and deleted archives by age, plus agent databases"
    platforms = ("darwin", "linux")
    risk = Risk.DANGEROUS
    details = (
        "Groups transcripts with their trajectories. Reset and deleted archives are aged "
        "separately using the later of archive time and modification time. "
        "Reports agent databases and legacy indexes separately. Reads only metadata. "
        "All ages are advice only, even past the session retention floor."
    )

    def discover(self) -> list[Entry]:
        now = time.time()
        entries: list[Entry] = []
        for agent in _openclaw.agent_directories():
            advice = _openclaw_advice(agent)
            sessions = agent / "sessions"
            if _real_dir(sessions):
                entries.extend(self._history(sessions, now, advice))
                index = sessions / "sessions.json"
                if (st := _regular_file(index)) is not None:
                    entries.append(
                        _openclaw.history_entry(
                            self.name,
                            index,
                            {index: st},
                            label=f"OpenClaw session index · {agent.name}",
                            advice=advice,
                        )
                    )
            db = agent / "agent" / "openclaw-agent.sqlite"
            if _real_dir(db.parent) and (st := _regular_file(db)) is not None:
                entries.append(
                    _openclaw.history_entry(
                        self.name,
                        db,
                        dict(_sqlite_files(db, st)),
                        label=f"OpenClaw agent database · {agent.name}",
                        advice="The database can include other agent state. " + advice,
                    )
                )
        return entries

    def _history(self, directory: Path, now: float, advice: str) -> list[Entry]:
        try:
            paths = sorted(directory.iterdir())
        except OSError:
            self._note_skipped([directory])
            return []

        groups: dict[tuple[str, str, float | None], dict[Path, os.stat_result]] = {}
        skipped: list[Path] = []
        for path in paths:
            key = _openclaw_history_key(path.name)
            if key is None:
                continue
            try:
                st = path.lstat()
            except OSError:
                skipped.append(path)
                continue
            if stat_mod.S_ISREG(st.st_mode):
                groups.setdefault(key, {})[path] = st
        self._note_skipped(skipped)

        buckets: dict[tuple[str, str], dict[Path, os.stat_result]] = {}
        newest: dict[tuple[str, str], float] = {}
        for (_, kind, archived), files in groups.items():
            age_from = max(st.st_mtime for st in files.values())
            if archived is not None:
                age_from = max(age_from, archived)
            bucket = kind, _bucket_id(*_age_bucket(age_from, now))
            buckets.setdefault(bucket, {}).update(files)
            newest[bucket] = max(newest.get(bucket, age_from), age_from)

        entries = []
        for kind, title in _OPENCLAW_KINDS.items():
            for bounds in BUCKETS:
                age = _bucket_id(*bounds)
                bucket = kind, age
                if bucket not in buckets:
                    continue
                label = f"OpenClaw {title} · {directory.parent.name} · {_bucket_words(*bounds)}"
                entries.append(
                    _openclaw.history_entry(
                        self.name,
                        directory,
                        buckets[bucket],
                        bucket=age if kind == "history" else f"{kind}:{age}",
                        newest=newest[bucket],
                        label=label,
                        advice=advice,
                    )
                )
        return entries


__all__ = [
    "BUCKETS",
    "ClaudeCodeSessionsProvider",
    "CodexRuntimeStateProvider",
    "CodexSessionsProvider",
    "OpenClawSessionsProvider",
    "OpenClawTaskRunsProvider",
    "OpenCodeSessionsProvider",
    "SessionRecord",
    "bucket_entries",
    "retention_floor_days",
]
