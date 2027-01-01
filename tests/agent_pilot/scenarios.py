"""Run the three reports from a terminal or through a scripted client's shell tool."""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.agent_pilot.clients import SHELLS, client_command, client_env, dialogue
from tests.agent_pilot.protocol import DONE, local_model
from tests.agent_pilot.workflow import PAYLOAD, PRIVATE, Pilot, install_skill, local_api

CASES = ("volumes", "partial", "changed")
ROUTES = ("skill", "cli", "mcp")


def fixture(root):
    pilot = Pilot(root)
    wrapper = Path(pilot.env["PATH"]) / "devdoctor"
    wrapper.unlink()
    script = Path(__file__).with_name("fixture_backend.py").resolve()
    wrapper.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, str(script)]) + ' "$@"\n')
    wrapper.chmod(0o700)
    return pilot


def steps(pilot, skill, api, rows):
    commands = {
        "skill": ["python3", str(skill / "scripts/diagnose.py")],
        "cli": ["devdoctor", "diagnose", "--json"],
        "mcp": ["devdoctor", "fixture-mcp"],
    }
    marker = pilot.cache / PRIVATE
    for case in CASES:
        (pilot.workspace / "scenario").write_text(case)
        ids = []
        for route, command in commands.items():
            raw = yield command
            pilot.check_redaction(raw)
            report = json.loads(raw)
            assert report["workspace_free_bytes"] > 0
            assert report["status"] == ("partial" if case == "partial" else "ok")
            first = report["findings"][0]
            assert first["provider"] == "pip-cache" and first["volume"] == "workspace"
            assert first["kind"] == "review" and first["footprint_bytes"] == len(PAYLOAD)
            if case == "partial":
                assert first["reclaimable_bytes"] is None
                assert report["diagnostic_count"] == report["skipped_path_count"] == 1
                assert report["unknown_reclaim_estimate_count"] == 1
            else:
                assert first["reclaimable_bytes"] == len(PAYLOAD)
            if case == "volumes":
                other = report["findings"][1]
                assert other["volume"] == "other" and other["footprint_bytes"] > len(PAYLOAD)
            ref = first.get("review_id")
            if route == "skill":
                assert ref is None
            else:
                assert len(ref) == 64
                ids.append(ref)
            record = {"case": case, "route": route, "report": report}
            if case == "changed":
                body = {"providers": ["pip-cache"]}
                if ref:
                    body["review_ids"] = [ref]
                assert api.post("/api/clean/reviews", json=body).status_code == 201
                marker.write_bytes(PAYLOAD + b"changed")
                response = api.post("/api/clean/reviews", json=body)
                assert response.status_code == (409 if ref else 201)
                if ref:
                    assert response.json()["error"]["code"] == "finding_changed"
                else:
                    token = response.json()["token"]
                    review = api.get(f"/api/clean/reviews/{token}").raise_for_status().json()
                    assert review["entries"][0]["footprint_bytes"] == len(PAYLOAD) + 7
                record["after_change"] = "rejected" if ref else "new-provider-preview"
                assert marker.read_bytes() == PAYLOAD + b"changed"
                marker.write_bytes(PAYLOAD)
            rows.append(record)
        assert len(set(ids)) == 1
    assert marker.read_bytes() == PAYLOAD
    assert api.get("/api/history").raise_for_status().json()["events"] == []


def collect(root, host="terminal"):
    pilot = fixture(root)
    home = root / "client-home"
    skill = install_skill(home, "codex" if host == "terminal" else host)
    rows = []
    with local_api(pilot.env, pilot.workspace) as api:
        sequence = steps(pilot, skill, api, rows)
        if host == "terminal":
            command = next(sequence)
            while True:
                output = pilot.run(command)
                try:
                    command = sequence.send(output)
                except StopIteration:
                    break
        else:
            script = dialogue(host, skill, pilot, sequence)
            next(script)
            env = client_env(home, root)
            with local_model(script) as url:
                cmd = client_command(host, home, url, env, needs_review=False)
                result = subprocess.run(
                    cmd,
                    cwd=pilot.workspace,
                    env=env,
                    capture_output=True,
                    text=True,
                    stdin=subprocess.DEVNULL,
                    timeout=150,
                    check=True,
                )
            assert DONE in result.stdout
    assert len(rows) == len(CASES) * len(ROUTES)
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hosts", nargs="+", choices=["terminal", *SHELLS], default=["terminal"])
    for client in parser.parse_args().hosts:
        with TemporaryDirectory() as directory:
            matrix = collect(Path(directory), client)
            for row in matrix:
                print(
                    json.dumps(
                        {
                            "client": client,
                            "case": row["case"],
                            "route": row["route"],
                            "contract": "pass",
                            "after_change": row.get("after_change"),
                        }
                    ),
                    flush=True,
                )
