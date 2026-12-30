"""Platform collectors for live memory telemetry."""

import subprocess

from devdoctor.ports import Shell
from devdoctor.types import ShellResult


def probe(shell: Shell, argv: list[str], unavailable: list[str] | None) -> ShellResult:
    try:
        result = shell.run(argv, check=False, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        result = ShellResult(1, "", "")
    if result.returncode and unavailable is not None and argv[0] not in unavailable:
        unavailable.append(argv[0])
    return result
