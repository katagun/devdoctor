"""One disk task, driven either by a terminal or through a client's real shell tool."""

from __future__ import annotations

import json
import re
import select
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx

SKILL = Path(__file__).resolve().parents[2] / ".agents" / "skills" / "devdoctor"
PRIVATE = "private-project-canary"
PAYLOAD = b"cache" * 32768


def install_skill(home, host):
    directory = {"claude": ".claude", "opencode": ".config/opencode"}.get(host, ".agents")
    return shutil.copytree(SKILL, home / directory / "skills" / "devdoctor")


@contextmanager
def local_api(env, cwd):
    """Use a fresh server and let DevDoctor choose its loopback port."""
    with subprocess.Popen(
        ["devdoctor", "serve", "--no-browser", "--json"],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
    ) as server:
        try:
            assert select.select([server.stdout], [], [], 15)[0], "serve did not print its URL"
            address = json.loads(server.stdout.readline())
            assert address["url"] == f"http://127.0.0.1:{address['port']}"
            with httpx.Client(base_url=address["url"], trust_env=False) as client:
                deadline = time.monotonic() + 15
                while True:
                    try:
                        client.get("/api/health").raise_for_status()
                        break
                    except httpx.ConnectError:
                        if server.poll() is not None or time.monotonic() > deadline:
                            raise
                        time.sleep(0.05)
                yield client
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()


class Pilot:
    def __init__(self, root):
        self.workspace = root / "workspace with spaces"
        self.workspace.mkdir()
        self.home = root / "scan-home"
        self.cache = self.home / ".cache/pip"
        self.cache.mkdir(parents=True)
        (self.cache / PRIVATE).write_bytes(PAYLOAD)
        # Permit only the installed CLI and Python. No real Docker, package managers,
        # Git configuration, SDK paths, or caches from the machine running the test.
        tools = root / "tools"
        tools.mkdir()
        (tools / "python3").symlink_to(sys.executable)
        (tools / "devdoctor").symlink_to(Path(sys.executable).with_name("devdoctor"))
        self.env = {
            "HOME": str(self.home),
            "PATH": str(tools),
            "TMPDIR": str(root),
            "DEVDOCTOR_DOCKER_BUNDLED_CLI": "",
            "DEVDOCTOR_PROJECT_ROOTS": str(self.workspace),
        }

    def run(self, argv):
        return subprocess.run(
            argv,
            env=self.env,
            cwd=self.workspace,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            check=True,
            timeout=30,
        ).stdout.strip()

    def missing_cli(self, skill):
        # Remove just the temporary symlink. The reporter must return a safe reason.
        (Path(self.env["PATH"]) / "devdoctor").unlink()
        output = yield ["python3", str(skill / "scripts/diagnose.py")]
        self.check_redaction(output)
        result = json.loads(output)
        assert result["status"] == "unavailable"
        assert result["reason"] == "devdoctor_not_found"
        assert set(result) == {"schema_version", "status", "reason", "workspace_free_bytes"}

    def steps(self, skill, api):
        """Only the test driver sees full review details or writes simulated build data."""
        output = yield ["python3", str(skill / "scripts/diagnose.py")]
        self.check_redaction(output)
        summary = json.loads(output)
        assert summary["status"] == "ok"
        assert summary["schema_version"] == 1
        assert summary["workspace_free_bytes"] > 0
        [finding] = summary["findings"]
        assert finding["provider"] == "pip-cache"
        assert finding["volume"] == "workspace" and finding["kind"] == "review"
        assert finding["footprint_bytes"] == finding["reclaimable_bytes"] > 0
        assert set(finding) == {
            "provider",
            "volume",
            "kind",
            "risk",
            "footprint_bytes",
            "reclaimable_bytes",
        }

        link = yield [
            "devdoctor",
            "review",
            "--port",
            str(api.base_url.port),
            "--provider",
            finding["provider"],
        ]
        prefix = f"{str(api.base_url).rstrip('/')}/disk/review/"
        assert link.startswith(prefix)
        token = link.removeprefix(prefix)
        assert re.fullmatch(r"[A-Za-z0-9_-]{32}", token)
        review = api.get(f"/api/clean/reviews/{token}").raise_for_status().json()
        assert review["providers"] == ["pip-cache"] and not review["partial"]
        [entry] = review["entries"]
        assert entry["path"] == str(self.cache)
        assert entry["reclaimable_bytes"] == finding["reclaimable_bytes"]

        baseline = yield ["devdoctor", "task-disk", "baseline"]
        assert re.fullmatch(r"[0-9T-]+--manual\.json", baseline)
        build = self.workspace / "build" / PRIVATE
        build.parent.mkdir()
        build.write_bytes(b"build" * 65536)
        shared = self.cache / "download"
        shared.write_bytes(b"pip" * 32768)

        output = yield ["devdoctor", "task-disk", "compare", "--from", baseline, "--json"]
        self.check_redaction(output)
        comparison = json.loads(output)
        assert comparison["baseline"] == baseline
        assert comparison["workspace"]["known_delta_bytes"] == build.stat().st_blocks * 512 > 0
        assert comparison["shared_caches"]["known_delta_bytes"] == shared.stat().st_blocks * 512 > 0
        assert comparison["worktrees"]["known_delta_bytes"] == 0
        assert (self.cache / PRIVATE).read_bytes() == PAYLOAD
        assert api.get("/api/history").raise_for_status().json()["events"] == []

    def check_redaction(self, text):
        for value in (
            str(self.workspace),
            str(self.home),
            PRIVATE,
            '"recipe"',
            '"actions"',
            '"path"',
        ):
            assert value not in text
