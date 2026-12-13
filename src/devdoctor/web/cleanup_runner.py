from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from devdoctor import cleanup as cleanup_mod
from devdoctor import cleanup_audit, history_log
from devdoctor.storage.base import StorageBackend
from devdoctor.types import (
    AsyncRunLine,
    Choice,
    CleanResult,
    CleanupOpts,
    Entry,
    Report,
    ShellResult,
)
from devdoctor.web.subprocess_stream import OnChunk

logger = logging.getLogger(__name__)


@dataclass
class CleanupRunner:
    """Drives the cleanup state machine with web-side callables and emits events.

    Events are dicts of the shape expected by the SSE route:
      {"event": str, "data": dict}

    Iterates ``cleanup.iter_cleanup_events`` directly (rather than going through
    ``cleanup.run_async``) so that ``ExecuteStep.entry`` is available at the
    moment each recipe line runs. This keeps per-entry event attribution correct
    across multi-entry jobs where the selection phase (all prompts) completes
    before any execute phase starts.
    """

    report: Report
    opts: CleanupOpts
    run_line: AsyncRunLine
    # Re-checks a worktree immediately before removal (#110); None refuses every removal.
    verify: cleanup_mod.Verify | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    storage: StorageBackend | None = None
    invalidate_dashboard: Callable[[], None] | None = None
    refresh_providers: Callable[[frozenset[str]], dict[str, Any]] | None = None
    events: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    # Set once a client opens the event stream: a job nobody listens to can never
    # be answered, so the route cancels one that stays unheard.
    subscribed: asyncio.Event = field(default_factory=asyncio.Event)
    _pending_prompts: dict[str, asyncio.Future[Choice]] = field(default_factory=dict)
    _pending_confirm: asyncio.Future[bool] | None = None
    _task: asyncio.Task[list[CleanResult]] | None = None
    _cancelled: bool = False
    _plan: tuple[cleanup_mod.PlannedEntry, ...] = ()

    async def run(self) -> list[CleanResult]:
        results: list[CleanResult] = []
        outcome: str = "ok"
        affected_providers: set[str] = set()
        # Two readings of the volume, so the summary can say what the disk actually
        # released: the estimate alone hid a snapshot holding every deleted block.
        free_before = cleanup_audit.free_bytes()
        try:
            gen = cleanup_mod.iter_cleanup_events(self.report, self.opts)
            try:
                event = next(gen)
                while True:
                    if isinstance(event, cleanup_mod.PromptRequired):
                        choice = await self._prompt_choice(event.entry)
                        event = gen.send(choice)
                    elif isinstance(event, cleanup_mod.ConfirmRequired):
                        self._plan = event.plan
                        summary = cleanup_mod._confirm_summary(event)
                        confirmed = await self._confirm(summary)
                        event = gen.send(confirmed)
                    elif isinstance(event, cleanup_mod.VerifyRequired):
                        event = gen.send(await cleanup_mod.answer_verify(self.verify, event.entry))
                    elif isinstance(event, cleanup_mod.ExecuteStep):
                        affected_providers.add(event.entry.provider)
                        result = await self._run_execute_step(
                            event.entry,
                            event.argv,
                            event.line,
                        )
                        event = gen.send(result)
                    elif isinstance(event, cleanup_mod.EntryResolved):
                        results.append(event.result)
                        event = next(gen)
            except StopIteration:
                pass
            finally:
                if affected_providers and self.invalidate_dashboard is not None:
                    # Even an interrupted or failed command can change what a scan finds.
                    try:
                        await asyncio.to_thread(self.invalidate_dashboard)
                    except Exception:
                        logger.warning("cleanup: failed to clear dashboard summary", exc_info=True)
            free_after = cleanup_audit.free_bytes()
            await self._emit_done(results, free_before, free_after, affected_providers)
            outcome = cleanup_audit.run_outcome(results)
        except asyncio.CancelledError:
            outcome = "cancelled"
            free_after = cleanup_audit.free_bytes()
            await self._emit_done(
                results, free_before, free_after, affected_providers, cancelled=True
            )
            self._write_audit(results, outcome, free_before=free_before, free_after=free_after)
            raise
        except Exception as exc:  # surface anything as an SSE job_error event
            # Named 'job_error' (not 'error') to avoid colliding with the
            # browser EventSource's built-in 'error' event for connection issues.
            outcome = "error"
            await self.events.put(
                {
                    "event": "job_error",
                    "data": {
                        "code": "internal",
                        "message": str(exc),
                        **await self._provider_update(affected_providers, results),
                    },
                }
            )
            self._write_audit(
                results,
                outcome,
                error=str(exc),
                free_before=free_before,
                free_after=cleanup_audit.free_bytes(),
            )
            return results
        self._write_audit(results, outcome, free_before=free_before, free_after=free_after)
        return results

    def _write_audit(
        self,
        results: list[CleanResult],
        outcome: str,
        *,
        error: str | None = None,
        free_before: int | None = None,
        free_after: int | None = None,
    ) -> None:
        """Persist the job outcome to the audit log. Errors here are non-fatal."""
        try:
            payload = cleanup_audit.build_event(
                results,
                outcome,
                source="web",
                plan=self._plan,
                entries=self.report.entries,
                job_id=self.id,
                error=error,
                free_before=free_before,
                free_after=free_after,
            )
            if self.storage is not None:
                self.storage.append_audit_event(payload)
            else:
                history_log.append_event(payload)
        except Exception:
            # Never let audit logging break the job outcome — but a silently
            # dropped AUDIT record is exactly the kind of failure that must not
            # vanish, so log it (with traceback) before swallowing.
            logger.warning(
                "cleanup audit write failed for job %s (outcome=%s); event not persisted",
                self.id,
                outcome,
                exc_info=True,
            )

    async def _run_execute_step(
        self,
        entry: Entry,
        argv: tuple[str, ...],
        display_line: str,
    ) -> ShellResult:
        """Emit execute_start, stream progress, return the final ShellResult."""
        await self.events.put(
            {
                "event": "execute_start",
                "data": {"entry_id": entry.id, "cmd": display_line},
            }
        )

        async def on_chunk(stream: str, text: str) -> None:
            await self.events.put(
                {
                    "event": "execute_progress",
                    "data": {"entry_id": entry.id, "stream": stream, "chunk": text},
                }
            )

        return await self.run_line_with_chunks(argv, on_chunk)

    async def run_line_with_chunks(
        self,
        argv: tuple[str, ...],
        on_chunk: OnChunk,
    ) -> ShellResult:
        """Default impl: ignore chunks and call run_line.

        The web route (Task 10) replaces this method post-construction with one
        that wires on_chunk through ``subprocess_stream.run_line_streaming``.
        """
        return await self.run_line(argv)

    async def _prompt_choice(self, entry: Entry) -> Choice:
        fut: asyncio.Future[Choice] = asyncio.get_running_loop().create_future()
        self._pending_prompts[entry.id] = fut
        await self.events.put(
            {
                "event": "prompt",
                "data": {
                    "entry_id": entry.id,
                    "label": entry.label,
                    "risk": entry.risk.value,
                    "size_bytes": entry.display_bytes,
                    "footprint_bytes": entry.footprint_bytes,
                    "reclaimable_bytes": entry.reclaimable_bytes,
                    "shared_bytes": entry.shared_bytes,
                    "recipe": entry.recipe_lines(),
                },
            }
        )
        return await fut

    async def _confirm(self, message: str) -> bool:
        fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._pending_confirm = fut
        await self.events.put(
            {
                "event": "awaiting_confirm",
                "data": {"summary": message},
            }
        )
        return await fut

    def _result_payloads(self, results: list[CleanResult]) -> list[dict[str, Any]]:
        unknown_ids = {entry.id for entry in self.report.entries if entry.reclaimable_bytes is None}
        return [
            {
                "entry_id": result.entry_id,
                "status": result.status,
                "freed_bytes": result.freed_bytes,
                "message": result.message,
                "bytes_verified": result.bytes_verified,
                "estimate_unknown": (
                    result.status == "ok"
                    and result.entry_id in unknown_ids
                    and not result.bytes_verified
                ),
            }
            for result in results
        ]

    async def _provider_update(
        self, providers: set[str], results: list[CleanResult]
    ) -> dict[str, Any]:
        if not providers or self.refresh_providers is None:
            return {}
        try:
            refresh = await asyncio.to_thread(self.refresh_providers, frozenset(providers))
        except Exception:
            logger.warning("cleanup: failed to refresh affected providers", exc_info=True)
            refresh = {"providers": [], "entries": [], "started_at": None}
        refresh["removed_paths"] = await asyncio.to_thread(self._removed_paths, results)
        return {"provider_refresh": refresh}

    async def _emit_done(
        self,
        results: list[CleanResult],
        free_before: int | None,
        free_after: int | None,
        providers: set[str],
        *,
        cancelled: bool = False,
    ) -> None:
        data = self._done_data(results, free_before, free_after)
        if cancelled:
            data["cancelled"] = True
        else:
            for result in data["results"]:
                await self.events.put({"event": "execute_result", "data": result})
        data.update(await self._provider_update(providers, results))
        await self.events.put({"event": "done", "data": data})

    def _removed_paths(self, results: list[CleanResult]) -> list[str]:
        """Drop cached descendants only when a successful cleanup removed their root."""
        successful = {result.entry_id for result in results if result.status == "ok"}
        paths = []
        for entry in self.report.entries:
            if entry.id not in successful or entry.path is None or not entry.path.is_absolute():
                continue
            try:
                entry.path.lstat()
            except FileNotFoundError:
                paths.append(str(entry.path))
            except OSError:
                continue
        return paths

    def _done_data(
        self, results: list[CleanResult], free_before: int | None, free_after: int | None
    ) -> dict[str, Any]:
        """The ``done`` payload: outcomes, the estimate, and what the disk released."""
        estimated = cleanup_audit.estimated_reclaimed_bytes(self.report.entries, results)
        return {
            "results": self._result_payloads(results),
            "estimated_reclaimed_bytes": estimated,
            "bytes_verified": cleanup_audit.all_bytes_verified(results),
            "free_before_bytes": free_before,
            "free_after_bytes": free_after,
            "free_space_lagged": cleanup_audit.free_space_lagged(
                free_before, free_after, estimated
            ),
        }

    async def answer_prompt(self, entry_id: str, choice: Choice) -> None:
        fut = self._pending_prompts.get(entry_id)
        if fut and not fut.done():
            fut.set_result(choice)

    async def answer_confirm(self, confirmed: bool) -> None:
        if self._pending_confirm and not self._pending_confirm.done():
            self._pending_confirm.set_result(confirmed)

    async def cancel(self) -> None:
        self._cancelled = True
        if self._task is not None:
            self._task.cancel()
        # Unblock any pending awaits with safe defaults so run() can unwind.
        for fut in self._pending_prompts.values():
            if not fut.done():
                fut.set_result("q")
        if self._pending_confirm and not self._pending_confirm.done():
            self._pending_confirm.set_result(False)
