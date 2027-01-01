"""Report one JSON row per fresh process. Run with uv run python scripts/bench_workstation.py."""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import resource
import subprocess
import sys
import time
import tracemalloc
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from devdoctor import cleanup, sizer
from devdoctor.ports import RealShell
from devdoctor.storage.filesystem import FilesystemStorage
from devdoctor.storage.sqlite import SQLiteStorage
from devdoctor.subprocess_stream import OUTPUT_LIMIT
from devdoctor.types import CleanupOpts, Entry, Report, Risk
from devdoctor.web.cleanup_runner import EVENT_CAPACITY, CleanupRunner

CASES = ("tree", "output", "jsonl", "sqlite", "slow")
FILES = 10_000
ROWS = 20_000
MIB = 1024**2
STREAM_BYTES = 32 * MIB
EVENTS = 2048


def tree(root: Path):
    roots = [root / str(i) for i in range(10)]
    for i in range(FILES // 10):
        folder = roots[i % len(roots)] / str(i) / "lib"
        folder.mkdir(parents=True)
        for j in range(10):
            (folder / str(j)).write_bytes(b"x" * 1024)

    def scan():
        sizes = sizer.size_many(roots)
        assert all(not item.skipped_paths for item in sizes)
        assert sum(item.allocated_bytes for item in sizes) > 0
        return {"files": FILES}

    return scan


def output():
    script = (
        "import sys\n"
        f"for _ in range({STREAM_BYTES // 65536}):\n"
        " sys.stdout.buffer.write(b'a'*65536)\n"
        " sys.stderr.buffer.write(b'b'*65536)"
    )
    result = cleanup.run_step(RealShell(), (sys.executable, "-c", script))
    assert result.returncode == 0
    for text, char in ((result.stdout, "a"), (result.stderr, "b")):
        assert text.endswith(char * OUTPUT_LIMIT) and len(text) < OUTPUT_LIMIT + 64
    return {
        "bytes_per_pipe": STREAM_BYTES,
        "retained_chars": len(result.stdout) + len(result.stderr),
    }


def history(root: Path, case: str):
    def records():
        for i in range(ROWS):
            yield json.dumps({"job_id": str(i), "type": "cleanup", "detail": "a" * 512})

    if case == "sqlite":
        store = SQLiteStorage(root / "audit.sqlite")
        with store._connect() as conn:
            conn.executemany(
                "INSERT INTO audit_events(at,type,payload_json) VALUES(?, 'cleanup', ?)",
                ((f"{i:09d}", row) for i, row in enumerate(records())),
            )
    else:
        store = FilesystemStorage(data_dir=root)
        with store.audit_path().open("w") as stream:
            for row in records():
                stream.write(row + "\n")

    def oldest():
        assert store.find_cleanup("0")["job_id"] == "0"
        return {"records": ROWS}

    return oldest


async def slow():
    # Use the real progress callback with an artificial command. Never execute a cleanup.
    entry = Entry("demo", "demo:1", None, "demo", 0, None, Risk.SAFE, [])
    report = Report([entry], datetime.now(UTC), "fixture", sys.platform)
    peak = 0

    async def noisy(_argv, emit):
        nonlocal peak
        for i in range(EVENTS):
            await emit("stdout", str(i).zfill(16384))
            peak = max(peak, runner.events.qsize())
            await asyncio.sleep(0)

    runner = CleanupRunner(report=report, opts=CleanupOpts(), stream_command=noisy)

    async def consumer():
        count = 0
        while (await runner.events.get())["event"] != "done":
            count += 1
            await asyncio.sleep(0.002)
        return count

    async with asyncio.timeout(10):
        task = asyncio.create_task(consumer())
        await runner._run_execute_step(entry, ("demo",), "demo")
        await runner._emit({"event": "done", "data": {}})
        received = await task
    assert 0 < received < EVENTS and peak <= EVENT_CAPACITY
    return {"chunks": EVENTS, "peak_queue": peak, "received_before_done": received}


def measure(root: Path, case: str):
    if case == "tree":
        run = tree(root)
    elif case in ("jsonl", "sqlite"):
        run = history(root, case)
    elif case == "slow":

        def run():
            return asyncio.run(slow())
    else:
        run = output
    tracemalloc.start()
    start = time.perf_counter()
    details = run()
    elapsed = time.perf_counter() - start
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "case": case,
        "os": sys.platform,
        "arch": platform.machine(),
        "python": platform.python_version(),
        "elapsed_ms": round(elapsed * 1000, 2),
        "peak_traced_bytes": peak,
        "process_peak_rss_bytes": rss if sys.platform == "darwin" else rss * 1024,
        **details,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=CASES)
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args()
    if args.case:
        with TemporaryDirectory() as tmp:
            print(json.dumps(measure(Path(tmp), args.case)))
    else:
        for _ in range(args.repeat):
            for name in CASES:
                subprocess.run([sys.executable, __file__, "--case", name], check=True, timeout=120)
