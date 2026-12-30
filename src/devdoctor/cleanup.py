from __future__ import annotations

import asyncio
import logging
import os
import subprocess
from collections.abc import Callable, Generator, Sequence
from dataclasses import dataclass
from typing import Literal

from devdoctor.containment import is_reclaimable_worktree, path_is_inside
from devdoctor.ports import RealShell, Shell
from devdoctor.providers._worktree_nesting import check_deletion_root
from devdoctor.registry import provider_class
from devdoctor.subprocess_stream import run_argv_streaming
from devdoctor.types import (
    AsyncConfirm,
    AsyncPromptChoice,
    AsyncRunLine,
    CleanResult,
    CleanupAction,
    CleanupOpts,
    Confirm,
    DeletePathAction,
    Entry,
    PromptChoice,
    Refusal,
    RefusalKind,
    Report,
    Risk,
    ShellResult,
    cleanup_action_argv,
    estimated_reclaimable_bytes,
    render_cleanup_action,
)
from devdoctor.units import human_bytes

logger = logging.getLogger(__name__)

_ASCII_SPACE = 0x20  # first printable char; anything below is a C0 control
_ASCII_DEL = 0x7F

UNANSWERED_MESSAGE = "needs an answer; no terminal to ask on"

SelectionState = Literal[
    "approved",
    "skipped:user",
    "skipped:provider-skip",
    "skipped:quit",
    "skipped:unanswered",
    "skipped:dangerous",
    "skipped:covered",
]


@dataclass
class PromptRequired:
    entry: Entry


@dataclass(frozen=True)
class SkippedEntry:
    """One candidate that will not run in this cleanup, and why (spec §4.3).

    Selection-phase skips (dangerous, declined, provider-skip, quit) are decided
    before ``ConfirmRequired`` is yielded, but only resolved into ``EntryResolved``
    later, from ``_iter_execute`` — well after the observer has already seen and
    acted on ``ConfirmRequired``. The presenter needs them on the event itself.
    """

    entry: Entry
    reason: str


@dataclass
class ConfirmRequired:
    approved: list[Entry]
    total_bytes: int
    unknown_entries: int = 0
    # The approved entries in execution order, with what will run (spec §3.2).
    plan: tuple[PlannedEntry, ...] = ()
    # Non-approved candidates, in selection order, with the reason each was skipped.
    skipped: tuple[SkippedEntry, ...] = ()


@dataclass
class ExecuteStep:
    entry: Entry
    action: CleanupAction

    @property
    def argv(self) -> tuple[str, ...]:
        argv = cleanup_action_argv(self.action)
        if argv is None:
            raise ValueError("advice actions are not executable")
        return argv

    @property
    def line(self) -> str:
        return render_cleanup_action(self.action)


@dataclass(frozen=True)
class PlannedEntry:
    """One approved entry as it will run: the same actions ``_run_actions`` executes."""

    entry: Entry
    actions: tuple[CleanupAction, ...]
    estimate_bytes: int | None

    @property
    def lines(self) -> tuple[str, ...]:
        return tuple(render_cleanup_action(action) for action in self.actions)


@dataclass
class VerifyRequired:
    """Re-check a worktree or recursive deletion before starting the entry.

    The adapter answers ``None`` to proceed, or a ``Refusal`` to skip the removal.
    """

    entry: Entry


@dataclass
class EntryResolved:
    result: CleanResult


CleanupEvent = PromptRequired | ConfirmRequired | VerifyRequired | ExecuteStep | EntryResolved

# Sees every event before the adapter answers it; presentation only (spec §3.1).
CleanupObserver = Callable[[CleanupEvent], None]


def _notify_observer(on_event: CleanupObserver | None, event: CleanupEvent) -> None:
    """Deliver one event; an observer that raises is logged and can never alter a run."""
    if on_event is None:
        return
    try:
        on_event(event)
    except Exception:
        logger.warning("cleanup observer failed on %s", type(event).__name__, exc_info=True)


# Re-checks an entry against current state: None if it is still removable, else why not.
Verify = Callable[[Entry], Refusal | None]

# The answer when an adapter was given no verifier: never remove what cannot be re-checked.
NO_VERIFIER = Refusal(RefusalKind.UNVERIFIED, "no verifier configured")


def refusal_message(refusal: Refusal, *, worktree: bool = True) -> str:
    """The skipped entry's message: a real change asks for a rescan, a failed check does not."""
    if refusal.kind is RefusalKind.CHANGED:
        return f"changed since the scan: {refusal.reason}; rescan before cleaning"
    target = "worktree" if worktree else "directory"
    return f"not removed: could not re-check this {target} ({refusal.reason})"


def iter_cleanup_events(report: Report, opts: CleanupOpts) -> Generator[CleanupEvent, object, None]:
    """Pure state machine. Yields events; receives answers via .send().

    - PromptRequired  -> send Choice ('y'/'n'/'a'/'s'/'q')
    - ConfirmRequired -> send bool
    - VerifyRequired  -> send None to proceed, or a Refusal to skip the entry
    - ExecuteStep     -> send ShellResult (adapter runs the shell)
    - EntryResolved   -> advance with next()

    Terminates via StopIteration once every candidate has resolved.
    """
    candidates = _select_candidates(report, opts)

    if not opts.execute:
        for e in candidates:
            yield EntryResolved(
                CleanResult(
                    entry_id=e.id,
                    status="dry_run",
                    freed_bytes=e.reclaimable_bytes or 0,
                    message=(
                        "reclaimable bytes are unknown"
                        if e.reclaimable_bytes is None
                        else "byte count is an estimate"
                    ),
                )
            )
        return

    # Selection phase (may yield PromptRequired for interactive decisions).
    selections = yield from _iter_selection(candidates, opts)

    approved = [e for e, s in selections if s == "approved"]
    if not approved:
        for e, state in selections:
            yield EntryResolved(_to_result(e, state, selections))
        return

    confirmed = yield _confirmation(selections, approved)
    if not confirmed:
        yield from _resolve_aborted(selections)
        return

    yield from _iter_execute(selections, skip_missing=opts.skip_missing_paths)


def _confirmation(
    selections: list[tuple[Entry, SelectionState]], approved: list[Entry]
) -> ConfirmRequired:
    total_bytes = estimated_reclaimable_bytes(approved)
    unknown_entries = sum(e.reclaimable_bytes is None for e in approved)
    return ConfirmRequired(
        approved=approved,
        total_bytes=total_bytes,
        unknown_entries=unknown_entries,
        plan=_build_plan(selections),
        skipped=_build_skipped(selections),
    )


def preview(report: Report, opts: CleanupOpts) -> ConfirmRequired:
    """Simulate accepting each offered entry without entering the execution phase."""
    choices = _iter_selection(_select_candidates(report, opts), opts)
    try:
        next(choices)
        while True:
            choices.send("y")
    except StopIteration as done:
        selections: list[tuple[Entry, SelectionState]] = done.value
    return _confirmation(selections, [e for e, state in selections if state == "approved"])


def _iter_selection(
    candidates: list[Entry], opts: CleanupOpts
) -> Generator[CleanupEvent, object, list[tuple[Entry, SelectionState]]]:
    """Walk candidates, prompting as needed; produce a list of (entry, state) pairs."""
    selections: list[tuple[Entry, SelectionState]] = []
    provider_override: dict[str, str] = {}
    quit_signalled = False

    # Stable-partition covering entries first: scan order puts the unmeasured
    # bundle last, but the covers rule needs the coverer's decision before it
    # can resolve the covered entries.
    ordered = [e for e in candidates if e.covers] + [e for e in candidates if not e.covers]
    for entry in ordered:
        auto_state = _auto_state(entry, opts, provider_override, quit_signalled, selections)
        if auto_state is not None:
            selections.append((entry, auto_state))
            continue

        choice = yield PromptRequired(entry)
        state = _apply_choice(choice, entry, provider_override)
        if state == "skipped:quit":
            quit_signalled = True
        selections.append((entry, state))

    return selections


def _covering_selection(
    entry: Entry,
    selections: Sequence[tuple[Entry, SelectionState]],
) -> tuple[Entry, SelectionState] | None:
    """The already-decided selection whose entry covers ``entry``, if any."""
    for sel_entry, state in selections:
        if sel_entry.provider == entry.provider and entry.id in sel_entry.covers:
            return sel_entry, state
    return None


def _covered_state(
    entry: Entry,
    selections: Sequence[tuple[Entry, SelectionState]],
) -> SelectionState | None:
    """The pre-determined state for an entry covered by an earlier decision.

    An approved coverer means the covered entry is never prompted nor
    executed; any other non-declined coverer state is inherited without a
    prompt. Returns None when no earlier selection covers ``entry``, or when
    the coverer was declined — the covered entries are then prompted
    individually (mode C).
    """
    covering = _covering_selection(entry, selections)
    if covering is None:
        return None
    _, cover_state = covering
    if cover_state == "approved":
        return "skipped:covered"
    if cover_state == "skipped:user":
        return None
    return cover_state


def _auto_state(
    entry: Entry,
    opts: CleanupOpts,
    provider_override: dict[str, str],
    quit_signalled: bool,
    selections: Sequence[tuple[Entry, SelectionState]] = (),
) -> SelectionState | None:
    """Return the pre-determined state for an entry, or None if a prompt is required."""
    if quit_signalled:
        return "skipped:quit"
    # The covers check runs before the provider_override check: pressing `a`
    # at the bundle prompt must resolve the covered entries as covered, not
    # auto-approve each of them.
    covered = _covered_state(entry, selections)
    if covered is not None:
        return covered
    if entry.risk == Risk.DANGEROUS and not opts.allow_dangerous:
        return "skipped:dangerous"
    # _apply_choice only ever stores "all" or "skip" per provider.
    override = provider_override.get(entry.provider)
    if override == "skip":
        return "skipped:provider-skip"
    # "All in this provider" never reaches a dangerous entry: each one is shown
    # and answered for on its own, whatever was approved before it.
    approved_with_provider = override == "all" and entry.risk != Risk.DANGEROUS
    if approved_with_provider or (opts.yes_safe and entry.risk == Risk.SAFE):
        return "approved"
    return None


_CHOICE_STATES: dict[object, SelectionState] = {
    "y": "approved",
    "n": "skipped:user",
    "a": "approved",
    "s": "skipped:provider-skip",
    "q": "skipped:quit",
    "unanswered": "skipped:unanswered",
}
_CHOICE_OVERRIDES = {"a": "all", "s": "skip"}


def _apply_choice(
    choice: object, entry: Entry, provider_override: dict[str, str]
) -> SelectionState:
    """Translate a prompt choice into a selection state; may mutate provider_override."""
    state = _CHOICE_STATES.get(choice)
    if state is None:
        return f"skipped:unknown-choice:{choice}"  # type: ignore[return-value]
    if choice in _CHOICE_OVERRIDES:
        provider_override[entry.provider] = _CHOICE_OVERRIDES[str(choice)]
    return state


def _resolve_aborted(
    selections: list[tuple[Entry, SelectionState]],
) -> Generator[CleanupEvent, object, None]:
    """Emit EntryResolved for every selection after the user declined at final confirm."""
    for e, state in selections:
        if state == "approved":
            yield EntryResolved(
                CleanResult(
                    entry_id=e.id,
                    status="skipped",
                    freed_bytes=0,
                    message="aborted at confirm",
                )
            )
        else:
            yield EntryResolved(_to_result(e, state, selections))


def _execution_order(
    selections: list[tuple[Entry, SelectionState]],
) -> list[tuple[Entry, SelectionState]]:
    """Approved reclaimable worktrees first (spec §6.4); otherwise selection order."""
    return sorted(
        selections,
        key=lambda item: not (item[1] == "approved" and is_reclaimable_worktree(item[0])),
    )


def _build_plan(selections: list[tuple[Entry, SelectionState]]) -> tuple[PlannedEntry, ...]:
    return tuple(
        PlannedEntry(
            entry=entry,
            actions=tuple(entry.cleanup_actions()),
            estimate_bytes=entry.reclaimable_bytes,
        )
        for entry, state in _execution_order(selections)
        if state == "approved"
    )


def _build_skipped(selections: list[tuple[Entry, SelectionState]]) -> tuple[SkippedEntry, ...]:
    """Non-approved candidates, in selection order, with why each was skipped."""
    return tuple(
        SkippedEntry(entry=entry, reason=_to_result(entry, state, selections).message or state)
        for entry, state in selections
        if state != "approved"
    )


def _iter_execute(
    selections: list[tuple[Entry, SelectionState]], *, skip_missing: bool = False
) -> Generator[CleanupEvent, object, None]:
    """Run each approved entry's recipe via ExecuteStep yields; resolve every selection.

    Approved reclaimable worktrees run first. An approved entry inside a worktree whose
    removal succeeded in this run is already gone, so it resolves as skipped instead of
    running; if the removal was declined or failed, the entry runs normally (spec §6.4).
    """
    worktrees_first = _execution_order(selections)
    # Resolved before anything runs: a removed directory can no longer be resolved.
    real = {
        entry.id: os.path.realpath(entry.path)
        for entry, state in selections
        if state == "approved" and entry.path is not None
    }
    removed: dict[str, Entry] = {}
    for entry, state in worktrees_first:
        if state != "approved":
            yield EntryResolved(_to_result(entry, state, selections))
            continue
        worktree = None if is_reclaimable_worktree(entry) else _removed_with(entry, real, removed)
        if worktree is not None:
            yield EntryResolved(
                CleanResult(
                    entry_id=entry.id,
                    status="skipped",
                    freed_bytes=0,
                    message=f"removed with worktree {worktree.label}",
                )
            )
            continue
        if is_reclaimable_worktree(entry) or any(
            isinstance(a, DeletePathAction) for a in entry.actions
        ):
            # Git never re-checks integration, so re-classify right before removal (#110).
            refusal = yield VerifyRequired(entry)
            if refusal is not None:
                assert isinstance(refusal, Refusal)
                yield EntryResolved(
                    CleanResult(
                        entry_id=entry.id,
                        status="skipped",
                        freed_bytes=0,
                        message=refusal_message(refusal, worktree=is_reclaimable_worktree(entry)),
                    )
                )
                continue
        error_msg, executed, already_gone = yield from _run_actions(entry, skip_missing)
        if executed and not error_msg and is_reclaimable_worktree(entry):
            removed[real[entry.id]] = entry
        if error_msg:
            yield EntryResolved(
                CleanResult(entry_id=entry.id, status="error", freed_bytes=0, message=error_msg)
            )
        elif not executed:
            yield EntryResolved(
                CleanResult(
                    entry_id=entry.id,
                    status="skipped",
                    freed_bytes=0,
                    message=(
                        "already gone; nothing to remove"
                        if already_gone
                        else "advice only; no command executed"
                    ),
                )
            )
        else:
            estimate = entry.reclaimable_bytes
            yield EntryResolved(
                CleanResult(
                    entry_id=entry.id,
                    status="ok",
                    freed_bytes=estimate or 0,
                    message=(
                        "cleanup succeeded; reclaimed bytes were not measured"
                        if estimate is None
                        else "cleanup succeeded; byte count is an estimate"
                    ),
                    bytes_verified=False,
                )
            )


def _removed_with(entry: Entry, real: dict[str, str], removed: dict[str, Entry]) -> Entry | None:
    """The worktree removed in this run whose path holds ``entry``, if any."""
    path = real.get(entry.id)
    if path is None:
        return None
    return next((owner for root, owner in removed.items() if path_is_inside(path, {root})), None)


MAX_ERROR_CHARS = 4096


def _run_actions(
    entry: Entry, skip_missing: bool = False
) -> Generator[CleanupEvent, object, tuple[str | None, bool, bool]]:
    """Yield executable typed actions; advice is deliberately non-executable.

    Returns the failure message if a command failed, whether any command ran, and
    whether a path to delete was already gone. `rm -rf` exits 0 on a missing path,
    so running it would report the scan's estimate as reclaimed by this run.
    """
    executed = False
    already_gone = False
    for action in entry.cleanup_actions():
        if cleanup_action_argv(action) is None:
            continue
        if (
            skip_missing
            and isinstance(action, DeletePathAction)
            and not os.path.lexists(action.path)
        ):
            already_gone = True
            continue
        # Earlier actions and the nested repository walk can both take time.
        if isinstance(action, DeletePathAction) and action.changed():
            return "deletion target changed after verification", executed, already_gone
        executed = True
        result = yield ExecuteStep(entry=entry, action=action)
        assert isinstance(result, ShellResult)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip() or f"exit {result.returncode}"
            # Bound each persisted error and the corresponding terminal payload.
            if len(detail) > MAX_ERROR_CHARS:
                detail = "[earlier output truncated]\n" + detail[-MAX_ERROR_CHARS:]
            message = _failure_message(entry, cleanup_action_argv(action) or (), detail)
            return message, executed, already_gone
    return None, executed, already_gone


# Long enough for `rm -rf` of a large tree or a full `docker system prune`; a
# command still running after this is hung, and an unbounded wait hangs the run.
STEP_TIMEOUT_S = 30 * 60.0


def run_step(shell: Shell, argv: tuple[str, ...]) -> ShellResult:
    """Run one cleanup command; a command that cannot start or hangs is a failed
    result, never an exception: entries before it have already been deleted and
    the run still owes a summary and an audit record."""
    try:
        # Keep injected shells (including subclasses with custom run policies)
        # in control of their commands. Only the built-in CLI uses this path.
        if type(shell) is RealShell:
            return asyncio.run(run_argv_streaming(argv, timeout=STEP_TIMEOUT_S))
        return shell.run(list(argv), check=False, timeout=STEP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        minutes = int(STEP_TIMEOUT_S // 60)
        return ShellResult(124, "", f"timed out after {minutes} minutes: {argv[0]}")
    except FileNotFoundError:
        return ShellResult(127, "", f"command not found: {argv[0]}")
    except OSError as exc:
        return ShellResult(1, "", f"could not run {argv[0]}: {exc}")


def _failure_message(entry: Entry, argv: tuple[str, ...], detail: str) -> str:
    """The command's own error, or the providing provider's explanation of it."""
    cls = provider_class(entry.provider)
    explained = None if cls is None else cls.explain_failure(argv, detail)
    return explained or detail


def run(
    report: Report,
    *,
    shell: Shell,
    prompt_choice: PromptChoice,
    confirm: Confirm,
    opts: CleanupOpts,
    verify: Verify | None = None,
    on_event: CleanupObserver | None = None,
) -> list[CleanResult]:
    """Sync adapter over iter_cleanup_events. Preserves the v1 signature and behavior."""
    gen = iter_cleanup_events(report, opts)
    results: list[CleanResult] = []
    try:
        event = next(gen)
        while True:
            _notify_observer(on_event, event)
            if isinstance(event, PromptRequired):
                event = gen.send(prompt_choice(event.entry))
            elif isinstance(event, ConfirmRequired):
                summary = _confirm_summary(event)
                event = gen.send(confirm(summary))
            elif isinstance(event, VerifyRequired):
                event = gen.send(_verify_entry(verify, event.entry))
            elif isinstance(event, ExecuteStep):
                event = gen.send(run_step(shell, event.argv))
            else:  # EntryResolved is the final variant of CleanupEvent.
                results.append(event.result)
                event = next(gen)
    except StopIteration:
        pass
    return results


async def run_async(
    report: Report,
    *,
    run_line: AsyncRunLine,
    prompt_choice: AsyncPromptChoice,
    confirm: AsyncConfirm,
    opts: CleanupOpts,
    verify: Verify | None = None,
    on_event: CleanupObserver | None = None,
) -> list[CleanResult]:
    """Async adapter over iter_cleanup_events. The web backend uses this."""
    gen = iter_cleanup_events(report, opts)
    results: list[CleanResult] = []
    try:
        event = next(gen)
        while True:
            _notify_observer(on_event, event)
            if isinstance(event, PromptRequired):
                answer = await prompt_choice(event.entry)
                event = gen.send(answer)
            elif isinstance(event, ConfirmRequired):
                summary = _confirm_summary(event)
                event = gen.send(await confirm(summary))
            elif isinstance(event, VerifyRequired):
                event = gen.send(await answer_verify(verify, event.entry))
            elif isinstance(event, ExecuteStep):
                event = gen.send(await run_line(event.argv))
            else:  # EntryResolved is the final variant of CleanupEvent.
                results.append(event.result)
                event = next(gen)
    except StopIteration:
        pass
    return results


def _verify_entry(verify: Verify | None, entry: Entry) -> Refusal | None:
    """Check all targets before the first action so a refusal leaves a group intact."""
    if is_reclaimable_worktree(entry):
        return NO_VERIFIER if verify is None else verify(entry)
    for action in entry.actions:
        if isinstance(action, DeletePathAction) and action.changed():
            return Refusal(
                RefusalKind.CHANGED, f"deletion target changed or unreadable: {action.path}"
            )
        if not isinstance(action, DeletePathAction) or not action.recursive:
            continue
        check = check_deletion_root(action.path)
        if check.nested is not None:
            return Refusal(
                RefusalKind.CHANGED, f"Git repository or worktree at {action.path / check.nested}"
            )
        if check.unreadable is not None:
            return Refusal(RefusalKind.UNVERIFIED, f"cannot read {action.path / check.unreadable}")
    return None


async def answer_verify(verify: Verify | None, entry: Entry) -> Refusal | None:
    """Keep directory walks and git subprocesses off the event loop."""
    return await asyncio.to_thread(_verify_entry, verify, entry)


def _confirm_summary(event: ConfirmRequired) -> str:
    estimate = human_bytes(event.total_bytes)
    summary = f"Execute these {len(event.approved)} entries (~{estimate} estimated"
    if event.unknown_entries:
        summary += f", +{event.unknown_entries} unknown"
    return summary + ")?"


def _select_candidates(report: Report, opts: CleanupOpts) -> list[Entry]:
    entries = report.entries
    if opts.providers is not None:
        entries = [e for e in entries if e.provider in opts.providers]
    return entries


def _to_result(
    entry: Entry,
    state: str,
    selections: Sequence[tuple[Entry, SelectionState]] = (),
) -> CleanResult:
    if state == "approved":
        raise AssertionError(
            f"_to_result called with approved entry {entry.id!r}; should be routed to ExecuteStep"
        )
    reason = state.split(":", 1)[1] if ":" in state else state
    if reason == "covered":
        covering = _covering_selection(entry, selections)
        if covering is not None:
            return CleanResult(
                entry_id=entry.id,
                status="skipped",
                freed_bytes=0,
                message=f"covered by {covering[0].label}",
            )
    msg = {
        "user": "declined",
        "provider-skip": "provider skipped",
        "quit": "quit before confirm",
        "unanswered": UNANSWERED_MESSAGE,
        "dangerous": "dangerous (pass --allow-dangerous to include)",
        "covered": "covered",
    }.get(reason, reason)
    return CleanResult(entry_id=entry.id, status="skipped", freed_bytes=0, message=msg)


def _comment_safe(value: str) -> str:
    r"""Neutralize a value so it can't break out of a single-line ``# ...`` comment.

    File and directory names may legally contain newlines (and other control
    characters) on macOS/Linux. Left raw, a name like ``foo\nrm -rf ~`` would
    split ``"\n".join(...)`` into multiple physical lines, leaving the tail as
    an *uncommented*, executable line in the "everything is commented out"
    script. Escape every C0 control char (and DEL) to a visible backslash form
    so the reviewer sees one line and nothing runs unexpectedly.
    """
    out: list[str] = []
    for ch in value:
        code = ord(ch)
        if ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < _ASCII_SPACE or code == _ASCII_DEL:
            out.append(f"\\x{code:02x}")
        else:
            out.append(ch)
    return "".join(out)


def build_script(report: Report) -> str:
    """Emit a reviewable shell script with every destructive line commented out."""
    lines: list[str] = [
        "#!/usr/bin/env bash",
        "# DevDoctor disk cleanup script",
        "# All destructive commands are commented out. Review each section,",
        "# uncomment the lines you want to run, then execute this file.",
        "set -euo pipefail",
        "",
    ]
    for provider, entries in report.by_provider().items():
        total = estimated_reclaimable_bytes(entries)
        unknown = sum(e.reclaimable_bytes is None for e in entries)
        risks = {e.risk.value for e in entries}
        risk = risks.pop() if len(risks) == 1 else "mixed"
        estimate = f"~{total} reclaimable bytes"
        if unknown:
            estimate += f" + {unknown} unknown"
        lines.append(f"# --- {_comment_safe(provider)}: {estimate}, risk={risk} ---")
        lines.append(f"# {len(entries)} entr{'y' if len(entries) == 1 else 'ies'}")
        # A covering entry's commands already list every covered entry's
        # commands; re-listing them would only be noise (spec §4.3).
        covering: dict[str, Entry] = {}
        for e in entries:
            for covered_id in e.covers:
                if covered_id != e.id:
                    covering.setdefault(covered_id, e)
        # Selection prompts covering entries before the entries they cover;
        # list them first so "commands listed above" is literally true.
        ordered = [e for e in entries if e.covers] + [e for e in entries if not e.covers]
        for e in ordered:
            footprint = e.footprint_bytes
            size_label = (
                f"{footprint} B footprint" if footprint is not None else "unknown footprint"
            )
            coverer = covering.get(e.id)
            if (
                coverer is not None
                and coverer is not e
                and set(e.recipe_lines()) <= set(coverer.recipe_lines())
            ):
                lines.append(
                    f"#   [{size_label}] {_comment_safe(e.label)}"
                    f" (covered by {_comment_safe(coverer.label)}; commands listed above)"
                )
                continue
            lines.append(f"#   [{size_label}] {_comment_safe(e.label)}")
            for cmd in e.recipe_lines():
                lines.append(f"#   {_comment_safe(cmd)}")
        lines.append("")
    return "\n".join(lines)
