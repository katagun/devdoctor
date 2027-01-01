"""Platform collectors for live memory telemetry."""

import subprocess

from devdoctor.ports import Shell
from devdoctor.types import ShellResult


def mark_unavailable(unavailable: list[str] | None, source: str) -> None:
    if unavailable is not None and source not in unavailable:
        unavailable.append(source)


def probe(shell: Shell, argv: list[str], unavailable: list[str] | None) -> ShellResult:
    try:
        result = shell.run(argv, check=False, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        result = ShellResult(1, "", "")
    if result.returncode:
        mark_unavailable(unavailable, argv[0])
    return result
