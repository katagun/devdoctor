from __future__ import annotations

import sys

from click.testing import CliRunner

from devdoctor.cli import build_cli
from tests.conftest import FakeShell


def test_serve_help_lists_flags() -> None:
    runner = CliRunner()
    result = runner.invoke(build_cli(FakeShell()), ["serve", "--help"])
    assert result.exit_code == 0
    assert "--port" in result.output
    assert "--no-browser" in result.output


def test_serve_without_web_extra_errors_clearly(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # Simulate a missing web extra even if another test already imported FastAPI.
    monkeypatch.setitem(sys.modules, "devdoctor.web.factory", None)
    runner = CliRunner()
    result = runner.invoke(build_cli(FakeShell()), ["serve", "--port", "0", "--no-browser"])
    assert result.exit_code != 0
    assert "uv tool install" in result.output or "install" in result.output.lower()
