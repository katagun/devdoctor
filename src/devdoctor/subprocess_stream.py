from __future__ import annotations

import asyncio
import codecs
import shlex
from collections import deque
from collections.abc import Awaitable, Callable

from devdoctor.coordination import command_fds
from devdoctor.types import ShellResult

OnChunk = Callable[[str, str], Awaitable[None]]


OUTPUT_LIMIT = 128 * 1024


class OutputTail:
    """Bound retained characters without backpressuring the process pipes."""

    def __init__(self) -> None:
        self.parts: deque[str] = deque()
        self.length = 0
        self.truncated = False

    def append(self, text: str) -> None:
        self.parts.append(text)
        self.length += len(text)
        while self.length > OUTPUT_LIMIT:
            self.truncated = True
            part = self.parts.popleft()
            excess = self.length - OUTPUT_LIMIT
            if len(part) > excess:
                self.parts.appendleft(part[excess:])
            self.length -= min(excess, len(part))

    def value(self) -> str:
        prefix = "[earlier output truncated]\n" if self.truncated else ""
        return prefix + "".join(self.parts)


async def run_line_streaming(
    line: str,
    *,
    on_chunk: OnChunk,
    timeout: float | None = None,
) -> ShellResult:
    """Execute a shell-quoted command line asynchronously.

    Yields stdout/stderr chunks as they arrive via `on_chunk(stream, text)`.
    Returns a ShellResult with bounded stream tails once the process exits. Does not raise
    on non-zero exit — returns the result for the caller to inspect.

    `line` is split with shlex (same as the sync CLI path) and passed to
    asyncio.create_subprocess_exec; no shell is invoked.
    """
    argv = shlex.split(line)
    return await run_argv_streaming(tuple(argv), on_chunk=on_chunk, timeout=timeout)


async def run_argv_streaming(
    argv: tuple[str, ...],
    *,
    on_chunk: OnChunk | None = None,
    timeout: float | None = None,
) -> ShellResult:
    """Execute structured argv asynchronously without shell parsing."""
    if not argv:
        return ShellResult(returncode=1, stdout="", stderr="empty command")

    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            pass_fds=command_fds.get(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.DEVNULL,
        )
    except FileNotFoundError as exc:
        return ShellResult(returncode=127, stdout="", stderr=str(exc))
    except OSError as exc:
        return ShellResult(returncode=1, stdout="", stderr=str(exc))

    stdout_chunks = OutputTail()
    stderr_chunks = OutputTail()

    async def _pump(reader: asyncio.StreamReader, stream_name: str, sink: OutputTail) -> None:
        assert reader is not None
        # readline() raises on long lines. Preserve characters split across reads.
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        while True:
            data = await reader.read(65536)
            text = decoder.decode(data, final=not data)
            if text:
                sink.append(text)
                if on_chunk is not None:
                    await on_chunk(stream_name, text)
            if not data:
                break

    timed_out = False
    try:
        async with asyncio.TaskGroup() as tg:
            tg.create_task(_pump(proc.stdout, "stdout", stdout_chunks))  # type: ignore[arg-type]
            tg.create_task(_pump(proc.stderr, "stderr", stderr_chunks))  # type: ignore[arg-type]
            # Caught inside the group: an error that leaves its body comes out
            # wrapped in an ExceptionGroup, which `except TimeoutError` misses.
            try:
                await asyncio.wait_for(proc.wait(), timeout=timeout)
            except TimeoutError:
                timed_out = True
                await _stop(proc)
    finally:
        # Cancellation (job cancelled, client gone) or a failed pump: the command
        # must not outlive the job that reports it stopped.
        if proc.returncode is None:
            await _stop(proc)

    if timed_out:
        return ShellResult(
            returncode=proc.returncode or 124,
            stdout=stdout_chunks.value(),
            stderr=stderr_chunks.value() + f"\ntimed out after {timeout}s",
        )

    return ShellResult(
        returncode=proc.returncode or 0,
        stdout=stdout_chunks.value(),
        stderr=stderr_chunks.value(),
    )


_TERMINATE_GRACE_S = 5.0


async def _stop(proc: asyncio.subprocess.Process) -> None:
    """Terminate ``proc``, kill it if it ignores that, and reap it."""
    try:
        proc.terminate()
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=_TERMINATE_GRACE_S)
    except TimeoutError:
        proc.kill()
        await proc.wait()
