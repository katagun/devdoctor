"""Standalone web entry point for callers without a running Click group."""

from pathlib import Path

from fastapi import FastAPI

from devdoctor.agent_cli import capabilities
from devdoctor.cli import build_cli
from devdoctor.ports import Shell
from devdoctor.web.factory import API_PREFIX, create_app

__all__ = ["API_PREFIX", "build_app"]


def build_app(
    shell: Shell,
    *,
    allowed_hosts: set[str],
    static_dir: Path | None = None,
) -> FastAPI:
    """Build the web app with the standard DevDoctor command tree."""
    return create_app(
        shell,
        allowed_hosts=allowed_hosts,
        static_dir=static_dir,
        cli_capabilities=capabilities(build_cli(shell)),
    )
