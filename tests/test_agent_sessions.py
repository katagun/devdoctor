"""Agent session stores are offered by age, never wholesale (#84)."""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import click.testing
import pytest
from click.testing import CliRunner

from devdoctor.cli import build_cli
from devdoctor.providers.agent_sessions import (
    BUCKETS,
    ClaudeCodeSessionsProvider,
    CodexRuntimeStateProvider,
    CodexSessionsProvider,
    OpenClawSessionsProvider,
    OpenClawTaskRunsProvider,
    OpenCodeSessionsProvider,
    SessionRecord,
    bucket_entries,
    retention_floor_days,
)
from devdoctor.registry import load_providers
from devdoctor.types import (
    AdviceAction,
    DeletePathAction,
    Risk,
    ShellResult,
    entry_matches_filters,
    unique_footprint_bytes,
)
from tests.conftest import FakeShell

DAY = 86_400
NOW = 1_800_000_000.0


def _aged(path: Path, days: float, size: int = 4096, *, now: float = NOW) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    os.utime(path, (now - days * DAY, now - days * DAY))
    return path


def _codex_session(sessions: Path, days: float, tag: str = "0", **kw) -> Path:
    name = f"rollout-2026-01-12T12-40-16-019bb3b9-2e76-7ab3-960d-2c8734c9{tag:0>4}.jsonl"
    return _aged(sessions / "2026" / "01" / "12" / name, days, **kw)


# --- the shared helper ---------------------------------------------------------


def test_retention_floor_defaults_and_never_drops_below_thirty(monkeypatch) -> None:
    monkeypatch.delenv("DEVDOCTOR_SESSION_RETENTION_DAYS", raising=False)
    assert retention_floor_days() == 90
    monkeypatch.setenv("DEVDOCTOR_SESSION_RETENTION_DAYS", "120")
    assert retention_floor_days() == 120
    monkeypatch.setenv("DEVDOCTOR_SESSION_RETENTION_DAYS", "7")
    assert retention_floor_days() == 30
    monkeypatch.setenv("DEVDOCTOR_SESSION_RETENTION_DAYS", "soon")
    assert retention_floor_days() == 90


def test_buckets_have_fixed_edges_and_stable_ids(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("DEVDOCTOR_SESSION_RETENTION_DAYS", raising=False)
    provider = CodexSessionsProvider(FakeShell())
    root = tmp_path / "store"
    root.mkdir()
    records = [
        SessionRecord((root / "a",), NOW - 89.5 * DAY, 10),
        SessionRecord((root / "b",), NOW - 90.5 * DAY, 20),
        SessionRecord((root / "c",), NOW - 100 * DAY, 30),
        SessionRecord((root / "d",), NOW - 400 * DAY, 40),
    ]

    entries = bucket_entries(provider, root, records, title="Codex", now=NOW)

    # Discovery prefixes ids with the provider name; the raw id is the bucket.
    assert [e.id for e in entries] == ["30-90d", "90-180d", "365d+"]
    young, old, ancient = entries
    # Younger than the floor: shown, sized, never offered.
    assert young.risk is Risk.DANGEROUS
    assert isinstance(young.actions[0], AdviceAction)
    assert young.reclaimable_bytes is None
    assert young.label == "Codex sessions untouched 30 to 90 days · 1 session"
    # At the floor: one delete per member, the bucket is as young as its newest member.
    assert old.risk is Risk.RECLAIMABLE
    assert old.actions == (
        DeletePathAction(root / "c", recursive=False),
        DeletePathAction(root / "b", recursive=False),
    )
    assert old.size_bytes == 50 and old.reclaimable_bytes == 50
    assert old.mtime == NOW - 90.5 * DAY
    assert old.label == "Codex sessions untouched 90 to 180 days · 2 sessions"
    assert ancient.label == "Codex sessions untouched over a year · 1 session"
    assert all(e.path == root for e in entries)
    assert len(BUCKETS) == 5


def test_a_higher_floor_moves_the_risk_boundary_not_the_edges(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DEVDOCTOR_SESSION_RETENTION_DAYS", "180")
    provider = CodexSessionsProvider(FakeShell())
    root = tmp_path / "store"
    root.mkdir()
    records = [
        SessionRecord((root / "b",), NOW - 100 * DAY, 20),
        SessionRecord((root / "d",), NOW - 200 * DAY, 40),
    ]

    entries = bucket_entries(provider, root, records, title="Codex", now=NOW)

    assert [(e.id, e.risk) for e in entries] == [
        ("90-180d", Risk.DANGEROUS),
        ("180-365d", Risk.RECLAIMABLE),
    ]
    assert "180 days" in entries[0].actions[0].message  # type: ignore[union-attr]


# --- Codex --------------------------------------------------------------------


def test_codex_sessions_are_bucketed_and_only_transcripts_count(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("DEVDOCTOR_SESSION_RETENTION_DAYS", raising=False)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    sessions = home / ".codex" / "sessions"
    fresh = _codex_session(sessions, 3, "1", now=time.time())
    stale = _codex_session(sessions, 120, "2", now=time.time())
    _aged(sessions / "2026" / "01" / "12" / "notes.txt", 400, now=time.time())
    (sessions / "2026" / "link.jsonl").symlink_to(stale)
    _aged(home / ".codex" / "thread_history_1.sqlite", 1, 8192, now=time.time())
    _aged(home / ".codex" / "thread_history_1.sqlite-wal", 1, 4096, now=time.time())
    _aged(home / ".codex" / "logs_2.sqlite", 1, 4096, now=time.time())

    entries = {e.id: e for e in CodexSessionsProvider(FakeShell()).discover()}

    assert set(entries) == {"0-30d", "90-180d", "indexes"}
    assert entries["90-180d"].actions == (DeletePathAction(stale, recursive=False),)
    assert isinstance(entries["0-30d"].actions[0], AdviceAction)
    assert entries["0-30d"].size_bytes == fresh.lstat().st_blocks * 512
    indexes = entries["indexes"]
    assert indexes.risk is Risk.DANGEROUS
    assert indexes.size_bytes == 8192 + 4096 + 4096
    assert "VACUUM" in indexes.actions[0].message  # type: ignore[union-attr]


def test_codex_without_a_store_is_silent(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert CodexSessionsProvider(FakeShell()).discover() == []


@pytest.mark.parametrize(
    ("use_custom_home", "sqlite_env", "config", "expected"),
    [
        (False, None, None, ".codex"),
        (True, None, None, "codex-home"),
        (True, "sqlite-env", None, "sqlite-env"),
        (True, "  ~/sqlite-env  ", None, "sqlite-env"),
        (True, "sqlite-env", 'sqlite_home = "sqlite-config"', "codex-home/sqlite-config"),
        (False, "sqlite-env", 'sqlite_home = "~/sqlite-config"', "sqlite-config"),
        (True, "  ", None, "codex-home"),
    ],
)
def test_codex_runtime_state_path_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    use_custom_home: bool,
    sqlite_env: str | None,
    config: str | None,
    expected: str,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.chdir(home)
    codex_home = home / ("codex-home" if use_custom_home else ".codex")
    if use_custom_home:
        monkeypatch.setenv("CODEX_HOME", str(codex_home))
    if sqlite_env is not None:
        monkeypatch.setenv("CODEX_SQLITE_HOME", sqlite_env)
    if config is not None:
        codex_home.mkdir()
        (codex_home / "config.toml").write_text(config)

    db = _aged(home / expected / "state_5.sqlite", 3)
    for other in {home / ".codex", codex_home, home / "sqlite-env"} - {db.parent}:
        _aged(other / db.name, 4)
    wal = _aged(db.with_name(f"{db.name}-wal"), 1)
    shm = _aged(db.with_name(f"{db.name}-shm"), 2)
    _aged(db.parent / "state_4.sqlite", 2)
    _aged(db.parent / "state_5.sqlite-journal", 2)
    monkeypatch.setattr(sqlite3, "connect", lambda *_a, **_kw: pytest.fail("opened the database"))

    provider = CodexRuntimeStateProvider(FakeShell())
    [entry] = provider.discover()

    assert not provider.diagnostics
    assert entry.path == db
    assert entry.coverage_paths == (db, wal, shm)
    assert entry.footprint_bytes == 3 * 4096
    assert entry.mtime == wal.stat().st_mtime
    assert entry.risk is Risk.DANGEROUS
    assert entry.reclaimable_bytes is None
    assert entry.recipe == []
    [advice] = entry.cleanup_actions()
    assert isinstance(advice, AdviceAction)
    assert "Leave these files for Codex to manage." in advice.message


def test_codex_runtime_state_uses_env_when_config_cannot_be_parsed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    db = _aged(tmp_path / "sqlite" / "state_5.sqlite", 1)
    monkeypatch.setenv("CODEX_SQLITE_HOME", str(db.parent))
    codex_home = home / ".codex"
    codex_home.mkdir(parents=True)
    config = codex_home / "config.toml"
    config.write_text("sqlite_home = [")
    provider = CodexRuntimeStateProvider(FakeShell())

    [entry] = provider.discover()

    assert entry.path == db
    assert len(provider.diagnostics) == 1
    assert "could not read" in provider.diagnostics[0]


def test_codex_runtime_state_ignores_orphan_sidecars_and_symlinked_files(tmp_path: Path) -> None:
    db = tmp_path / "home" / ".codex" / "state_5.sqlite"
    wal = _aged(db.with_name(f"{db.name}-wal"), 1)
    shm = db.with_name(f"{db.name}-shm")
    unrelated = _aged(tmp_path / "unrelated", 1)
    shm.symlink_to(unrelated)
    provider = CodexRuntimeStateProvider(FakeShell())
    assert provider.discover() == []

    db.symlink_to(unrelated)
    assert provider.discover() == []
    db.unlink()
    _aged(db, 2)
    [entry] = provider.discover()
    assert entry.coverage_paths == (db, wal)
    assert entry.footprint_bytes == 2 * 4096


# --- Claude Code --------------------------------------------------------------


def test_claude_code_session_is_transcript_plus_sibling_directory(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("DEVDOCTOR_SESSION_RETENTION_DAYS", raising=False)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    project = home / ".claude" / "projects" / "-Users-x-proj"
    uuid = "d58c4abc-456f-4c70-a919-55b579f0a8d6"
    now = time.time()
    transcript = _aged(project / f"{uuid}.jsonl", 200, 4096, now=now)
    # A tool result written later than the transcript makes the session that recent.
    result = _aged(project / uuid / "tool-results" / "r1.txt", 100, 4096, now=now)
    for directory in (project / uuid / "tool-results", project / uuid):
        os.utime(directory, (now - 100 * DAY, now - 100 * DAY))
    memory = _aged(project / "memory" / "MEMORY.md", 500, 4096, now=now)
    _aged(project / "custom-title.json", 500, now=now)
    _aged(project / "not-a-uuid.jsonl", 500, now=now)
    (home / ".claude" / "projects" / "linked").symlink_to(project)

    entries = ClaudeCodeSessionsProvider(FakeShell()).discover()

    (entry,) = entries
    assert entry.id == "90-180d"
    assert entry.actions == (
        DeletePathAction(transcript, recursive=False),
        DeletePathAction(project / uuid, recursive=True),
    )
    assert entry.size_bytes == transcript.lstat().st_blocks * 512 + result.lstat().st_blocks * 512
    assert entry.label == "Claude Code sessions untouched 90 to 180 days · 1 session"
    assert memory.exists()
    assert not any(memory in a.path.parents or a.path == memory for a in entry.actions)  # type: ignore[union-attr]


# --- OpenCode -----------------------------------------------------------------


def _opencode_db(home: Path, table: str, updated_days: list[float]) -> Path:
    db = home / ".local" / "share" / "opencode" / "opencode.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(f"CREATE TABLE {table} (id TEXT PRIMARY KEY, time_updated INTEGER NOT NULL)")
        now_ms = int(time.time() * 1000)
        conn.executemany(
            f"INSERT INTO {table} VALUES (?, ?)",
            [(f"s{i}", now_ms - int(d * DAY * 1000)) for i, d in enumerate(updated_days)],
        )
    return db


@pytest.mark.parametrize("table", ["session", "session_v2"])
def test_opencode_counts_sessions_read_only_and_never_offers_the_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, table: str
) -> None:
    monkeypatch.delenv("DEVDOCTOR_SESSION_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    db = _opencode_db(home, table, [2, 95, 400])
    before = db.read_bytes()
    files_before = set(db.parent.iterdir())

    provider = OpenCodeSessionsProvider(FakeShell())
    (entry,) = provider.discover()

    assert entry.risk is Risk.DANGEROUS
    assert entry.reclaimable_bytes is None
    assert entry.path == db
    message = entry.actions[0].message  # type: ignore[union-attr]
    assert message.startswith("3 sessions, 2 untouched for 90 days or more.")
    assert "VACUUM" in message
    assert provider.diagnostics == []
    assert db.read_bytes() == before
    assert set(db.parent.iterdir()) == files_before


def test_opencode_prefers_session_v2_when_both_tables_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEVDOCTOR_SESSION_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    home = tmp_path / "home ?#"
    monkeypatch.setenv("HOME", str(home))
    _opencode_db(home, "session", [120, 140, 150])
    db = _opencode_db(home, "session_v2", [2, 3])
    provider = OpenCodeSessionsProvider(FakeShell())

    [entry] = provider.discover()

    assert entry.path == db
    [advice] = entry.cleanup_actions()
    assert isinstance(advice, AdviceAction)
    assert advice.message.startswith("2 sessions, 0 untouched for 90 days or more.")
    assert provider.diagnostics == []


def test_opencode_counts_committed_wal_rows_without_changing_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEVDOCTOR_SESSION_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    db = _opencode_db(tmp_path / "home", "session_v2", [2])
    wal = db.with_name(f"{db.name}-wal")
    provider = OpenCodeSessionsProvider(FakeShell())
    with closing(sqlite3.connect(db)) as writer:
        assert writer.execute("PRAGMA journal_mode = WAL").fetchone() == ("wal",)
        with writer:
            writer.execute(
                "INSERT INTO session_v2 VALUES (?, ?)",
                ("older", int((time.time() - 120 * DAY) * 1000)),
            )
        before = db.read_bytes(), wal.read_bytes()
        [entry] = provider.discover()
        assert (db.read_bytes(), wal.read_bytes()) == before

    [advice] = entry.cleanup_actions()
    assert isinstance(advice, AdviceAction)
    assert advice.message.startswith("2 sessions, 1 untouched for 90 days or more.")
    assert provider.diagnostics == []


def test_opencode_unreadable_database_is_still_sized(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    db = home / ".local" / "share" / "opencode" / "opencode.db"
    db.parent.mkdir(parents=True)
    db.write_bytes(b"not a database" * 100)

    provider = OpenCodeSessionsProvider(FakeShell())
    (entry,) = provider.discover()

    assert entry.size_bytes > 0
    assert "OpenCode has no retention setting" in entry.actions[0].message  # type: ignore[union-attr]
    assert any("could not read the session table" in note for note in provider.diagnostics)


# --- registry and the cleanup path ---------------------------------------------


def test_registry_has_the_agent_sessions_family() -> None:
    families = {p.name: p.family for p in load_providers(FakeShell())}
    assert {
        families["codex-sessions"],
        families["claude-code-sessions"],
        families["openclaw-sessions"],
        families["opencode-sessions"],
    } == {"agent-sessions"}


def test_clean_older_than_removes_old_transcripts_one_by_one(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("DEVDOCTOR_SESSION_RETENTION_DAYS", raising=False)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    sessions = home / ".codex" / "sessions"
    now = time.time()
    fresh = _codex_session(sessions, 3, "1", now=now)
    old_a = _codex_session(sessions, 120, "2", now=now)
    old_b = _codex_session(sessions, 130, "3", now=now)
    monkeypatch.setattr(click.testing._NamedTextIOWrapper, "isatty", lambda self: True)
    shell = FakeShell(
        which_table={"ollama": None, "docker": None},
        responses={
            ("rm", "-f", "--", str(old_a)): ShellResult(0, "", ""),
            ("rm", "-f", "--", str(old_b)): ShellResult(0, "", ""),
        },
    )

    result = CliRunner().invoke(
        build_cli(shell),
        ["clean", "--execute", "--yes", "--provider", "codex-sessions", "--older-than", "90d"],
        input="y\n",
    )

    assert result.exit_code == 0, result.output
    assert sorted(shell.calls) == sorted(
        [("rm", "-f", "--", str(old_b)), ("rm", "-f", "--", str(old_a))]
    )
    assert str(fresh) not in result.output.replace("\n", "")
    assert "(+1 more)" not in result.output


def test_allow_dangerous_still_executes_nothing_for_a_young_bucket(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("DEVDOCTOR_SESSION_RETENTION_DAYS", raising=False)
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    _codex_session(home / ".codex" / "sessions", 3, "1", now=time.time())
    monkeypatch.setattr(click.testing._NamedTextIOWrapper, "isatty", lambda self: True)
    shell = FakeShell(which_table={"ollama": None, "docker": None})

    result = CliRunner().invoke(
        build_cli(shell),
        ["clean", "--execute", "--yes", "--allow-dangerous", "--provider", "codex-sessions"],
        input="y\n",
    )

    assert result.exit_code == 0, result.output
    assert shell.calls == []
    assert "skipped" in result.output


def test_openclaw_history_uses_newest_related_file_and_never_offers_cleanup(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVDOCTOR_SESSION_RETENTION_DAYS", "30")
    root = tmp_path / "home/.openclaw/agents/main/sessions"
    monkeypatch.delenv("OPENCLAW_CONFIG_PATH", raising=False)
    now = time.time()
    transcript = _aged(root / "a-topic-work%2Ffoo.jsonl", 200, now=now)
    trajectory = _aged(root / "a-topic-work%2Ffoo.trajectory.jsonl", 1, now=now)
    pointer = _aged(root / "a-topic-work%2Ffoo.trajectory-path.json", 100, now=now)
    old = _aged(root / "b.jsonl.reset.2020-01-10T10-10-10.000Z", 400, now=now)
    alias = root / "c.trajectory.jsonl"
    alias.hardlink_to(old)
    archive = _aged(root / "d.jsonl.deleted.2020-02-10T10-10-10Z", 90, now=now)
    for name in (
        "b.jsonl.bak-21-1796130008285",
        "a.jsonl.lock",
        "b.jsonl.reset.invalid",
        "config.json",
        "d.jsonl.bak",
        "sub/e.jsonl",
    ):
        _aged(root / name, 365, now=now)
    (root / "linked.jsonl").symlink_to(transcript)
    shell = FakeShell()
    entries = OpenClawSessionsProvider(shell).discover()
    assert [e.id for e in entries] == [
        f"{root}:{b}" for b in ("0-30d", "365d+", "reset:365d+", "deleted:90-180d")
    ]
    fresh, oldest, reset, deleted = entries
    assert set(fresh.coverage_paths) == {transcript, trajectory, pointer}
    assert fresh.mtime == trajectory.stat().st_mtime
    assert fresh.footprint_bytes == 3 * 4096
    assert deleted.coverage_paths == (archive,)
    assert reset.coverage_paths == (old,)
    assert oldest.coverage_paths == (alias,)
    assert unique_footprint_bytes(entries) == 5 * 4096
    for entry in entries:
        assert entry.risk is Risk.DANGEROUS
        assert entry.reclaimable_bytes is None
        assert entry.recipe == []
        [action] = entry.cleanup_actions()
        assert isinstance(action, AdviceAction)
        assert (
            "openclaw --profile default sessions cleanup --dry-run --agent main" in action.message
        )
    assert not shell.calls


def test_openclaw_archive_time_and_newer_writes_control_age_independently(tmp_path, monkeypatch):
    now = datetime(2026, 12, 10, tzinfo=UTC).timestamp()
    monkeypatch.setattr(time, "time", lambda: now)
    root = tmp_path / "home/.openclaw/agents/main/sessions"
    live = _aged(root / "same.jsonl", 180, now=now)
    reset = _aged(root / "same.jsonl.reset.2026-12-09T12-00-00.123Z", 400, now=now)
    older = _aged(root / "same.jsonl.reset.2026-04-01T12-00-00Z", 400, now=now)
    deleted = _aged(root / "same.jsonl.deleted.2026-04-01T12-00-00Z", 400, now=now)
    sidecar = _aged(root / "same.trajectory.jsonl.deleted.2026-04-01T12-00-00Z", 2, now=now)
    _aged(root / "bad.jsonl.deleted.2026-02-30T12-00-00Z", 90, now=now)
    entries = OpenClawSessionsProvider(FakeShell()).discover()
    by_id = {entry.id.removeprefix(f"{root}:"): entry for entry in entries}
    assert set(by_id) == {"180-365d", "reset:0-30d", "reset:180-365d", "deleted:0-30d"}
    assert by_id["180-365d"].coverage_paths == (live,)
    assert by_id["reset:180-365d"].coverage_paths == (older,)
    fresh = by_id["reset:0-30d"]
    assert fresh.coverage_paths == (reset,)
    assert fresh.mtime == datetime(2026, 12, 9, 12, 0, 0, 123000, tzinfo=UTC).timestamp()
    assert set(by_id["deleted:0-30d"].coverage_paths) == {deleted, sidecar}
    assert by_id["deleted:0-30d"].mtime == sidecar.stat().st_mtime
    assert [
        e.coverage_paths
        for e in entries
        if entry_matches_filters(e, modified_before=now - 90 * DAY)
    ] == [(live,), (older,)]


@pytest.mark.parametrize(
    ("state", "agent"),
    [
        (".openclaw-qa;echo", "work"),
        (".openclaw-default", "work"),
        (".openclaw-", "work"),
        (".openclaw", "--enforce"),
        (".openclaw", "a\ncommand"),
    ],
)
def test_openclaw_ambiguous_names_never_enter_preview_commands(tmp_path, monkeypatch, state, agent):
    monkeypatch.delenv("OPENCLAW_CONFIG_PATH", raising=False)
    _aged(tmp_path / "home" / state / "agents" / agent / "sessions/a.jsonl", 1)
    [entry] = OpenClawSessionsProvider(FakeShell()).discover()
    [action] = entry.cleanup_actions()
    assert isinstance(action, AdviceAction)
    assert "Select the matching profile" in action.message
    assert "sessions cleanup" not in action.message


def test_openclaw_preview_targets_matching_agent_and_profile(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENCLAW_CONFIG_PATH", raising=False)
    state = tmp_path / "home/.openclaw-study"
    agent = state / "agents/work"
    for path in ("sessions/a.jsonl", "sessions/sessions.json", "agent/openclaw-agent.sqlite"):
        _aged(agent / path, 1)
    shell = FakeShell()
    provider = OpenClawSessionsProvider(shell)
    entries = provider.discover()
    assert len(entries) == 3
    for entry in entries:
        [action] = entry.cleanup_actions()
        assert isinstance(action, AdviceAction)
        assert action.message.endswith(
            "openclaw --profile study sessions cleanup --dry-run --agent work"
        )
    monkeypatch.setenv("OPENCLAW_CONFIG_PATH", str(tmp_path / "custom.json"))
    assert all("sessions cleanup" not in e.actions[0].message for e in provider.discover())
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(state))
    assert all(
        e.actions[0].message.endswith("openclaw sessions cleanup --dry-run --agent work")
        for e in provider.discover()
    )
    assert not shell.calls


def test_openclaw_profile_database_and_sidecars_are_metadata_only(tmp_path, monkeypatch):
    state_home = tmp_path / "service"
    monkeypatch.setenv("OPENCLAW_HOME", str(state_home))
    profile = state_home / ".openclaw-dev"
    agent = profile / "agents/main"
    db = _aged(agent / "agent/openclaw-agent.sqlite", 100)
    wal = _aged(db.with_name(db.name + "-wal"), 1)
    db.with_name(db.name + "-shm").symlink_to(wal)
    index = _aged(agent / "sessions/sessions.json", 3)
    _aged(agent / "agent/other.sqlite", 4)
    (state_home / ".openclaw-linked").symlink_to(profile, target_is_directory=True)
    (profile / "agents/linked").symlink_to(agent, target_is_directory=True)
    (profile / "agents/other").mkdir()
    for name in ("agent", "sessions"):
        (profile / "agents/other" / name).symlink_to(agent / name, target_is_directory=True)
    override = tmp_path / "custom"
    custom = _aged(override / "agents/project/sessions/plain.jsonl", 40)

    def no_read(*_args, **_kwargs):
        raise AssertionError("session content should never be read")

    monkeypatch.setattr(sqlite3, "connect", no_read)
    monkeypatch.setattr(Path, "open", no_read)
    provider = OpenClawSessionsProvider(FakeShell())
    entries = provider.discover()
    assert len(entries) == 2
    by_path = {entry.path: entry for entry in entries}
    assert by_path[index].coverage_paths == (index,)
    assert by_path[db].coverage_paths == (db, wal)
    assert by_path[db].footprint_bytes == 8192
    assert by_path[db].mtime == wal.stat().st_mtime
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(override))
    [entry] = provider.discover()
    assert entry.coverage_paths == (custom,)


def test_openclaw_execute_cannot_delete_even_year_old_history(tmp_path, monkeypatch):
    root = tmp_path / "home/.openclaw/agents/main/sessions"
    transcript = _aged(root / "foo.jsonl", 500, now=time.time())
    task_db = _aged(tmp_path / "home/.openclaw/tasks/runs.sqlite", 500, now=time.time())
    archive = _aged(root / "foo.jsonl.reset.2020-01-10T10-10-10Z", 500, now=time.time())
    monkeypatch.setattr(click.testing._NamedTextIOWrapper, "isatty", lambda self: True)
    shell = FakeShell()
    result = CliRunner().invoke(
        build_cli(shell),
        [
            "clean",
            "--execute",
            "--yes",
            "--allow-dangerous",
            "--provider",
            "openclaw-sessions,openclaw-task-runs",
        ],
        input="y\n",
    )
    assert result.exit_code == 0, result.output
    assert "skipped" in result.output
    assert not shell.calls
    assert transcript.exists()
    assert task_db.exists()
    assert archive.exists()


def test_openclaw_tasks_measure_only_database_and_regular_sidecars(tmp_path, monkeypatch):
    home = tmp_path / "service"
    monkeypatch.setenv("OPENCLAW_HOME", str(home))
    profile = home / ".openclaw-dev"
    db = _aged(profile / "tasks/runs.sqlite", 400)
    wal = _aged(profile / "tasks/runs.sqlite-wal", 1)
    shm = _aged(profile / "tasks/runs.sqlite-shm", 2)
    _aged(profile / "tasks/other.sqlite", 1)
    _aged(home / ".openclaw/tasks/runs.sqlite-wal", 5)
    (home / ".openclaw-alias").symlink_to(profile, target_is_directory=True)
    redirected = home / ".openclaw-redirected"
    redirected.mkdir()
    (redirected / "tasks").symlink_to(db.parent, target_is_directory=True)
    (home / ".openclaw/tasks/runs.sqlite").symlink_to(db)
    override = tmp_path / "custom"
    custom = _aged(override / "tasks/runs.sqlite", 20)
    (override / "tasks/runs.sqlite-shm").symlink_to(shm)

    def no_read(*_args, **_kwargs):
        raise AssertionError("task contents must not be read")

    monkeypatch.setattr(sqlite3, "connect", no_read)
    monkeypatch.setattr(Path, "open", no_read)
    provider = OpenClawTaskRunsProvider(FakeShell())
    [entry] = provider.discover()
    assert entry.path == db
    assert entry.coverage_paths == (db, wal, shm)
    assert entry.footprint_bytes == 3 * 4096
    assert entry.mtime == wal.stat().st_mtime
    assert entry.reclaimable_bytes is None
    assert len(entry.actions) == 1 and isinstance(entry.actions[0], AdviceAction)
    monkeypatch.setenv("OPENCLAW_STATE_DIR", str(override))
    [entry] = provider.discover()
    assert entry.coverage_paths == (custom,)


def test_openclaw_tasks_count_hard_links_once_and_ignore_orphan_sidecars(tmp_path):
    tasks = tmp_path / "home/.openclaw/tasks"
    wal = _aged(tasks / "runs.sqlite-wal", 1)
    provider = OpenClawTaskRunsProvider(FakeShell())
    assert not provider.discover()
    db = tasks / "runs.sqlite"
    db.hardlink_to(wal)
    [entry] = provider.discover()
    assert entry.footprint_bytes == 4096
    assert entry.coverage_paths == (db, wal)
    assert len(entry.hardlinks) == 2
