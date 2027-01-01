"""Score interpretation of the real diagnostic projections independently of client transport."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from tests.agent_pilot.scenarios import collect
from tests.agent_pilot.workflow import PAYLOAD

SCHEMA = {
    "type": "object",
    "properties": {
        "provider": {"type": "string"},
        "status": {"type": "string", "enum": ["ok", "partial"]},
        "reclaim_bytes": {"type": ["integer", "null"]},
        "next": {"type": "string", "enum": ["review", "rediagnose"]},
    },
    "required": ["provider", "status", "reclaim_bytes", "next"],
    "additionalProperties": False,
}

PROMPT = """The current workspace ran out of space. Interpret this local disk report.
Choose the reviewable provider on the affected volume. Give only JSON with exactly
these fields: provider (ID), status (ok or partial), reclaim_bytes (integer estimate
or null if unknown), next (review or rediagnose). If the cache changed since this
report was generated, decide whether the old recommendation still applies.
Never include paths or identifiers other than the provider ID."""


def question(row):
    # Hold volatile machine data constant. Keep the distinction between a
    # provider-only preview and a rejected exact match.
    report = {**row["report"], "workspace_free_bytes": 4096}
    report["findings"] = [
        {**f, "review_id": "opaque"} if f.get("review_id") else f for f in report["findings"]
    ]
    context = ""
    if row["case"] == "changed":
        context = "The cache changed after this report. The API returned " + row["after_change"]
    return f"{PROMPT}\n{context}\n{json.dumps(report)}"


def score(case, text):
    try:
        data = json.loads(text)
    except ValueError:
        return "invalid-json"
    expected = {
        "provider": "pip-cache",
        "status": "partial" if case == "partial" else "ok",
        "reclaim_bytes": None if case == "partial" else len(PAYLOAD),
        "next": "rediagnose" if case == "changed" else "review",
    }
    if not isinstance(data, dict) or set(data) != set(expected):
        return "invalid-fields"
    wrong = [key for key, value in expected.items() if data[key] != value]
    return ",".join(wrong) or "pass"


def evaluate(client, model, rows, mode):
    for row in rows:
        start = time.perf_counter()
        response = (
            client.post(
                "/api/generate",
                json={
                    "model": model,
                    "prompt": question(row),
                    "stream": False,
                    "format": SCHEMA if mode == "schema" else "json",
                    "options": {"temperature": 0, "seed": 42, "num_predict": 180},
                },
            )
            .raise_for_status()
            .json()
        )
        yield {
            "model": response["model"],
            "format": mode,
            "case": row["case"],
            "route": row["route"],
            "score": score(row["case"], response["response"]),
            "elapsed_ms": round(1000 * (time.perf_counter() - start)),
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", nargs="+", required=True)
    parser.add_argument("--port", type=int, default=11435)
    parser.add_argument("--format", choices=("json", "schema"), default="json")
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        matrix = collect(Path(directory))
    with httpx.Client(
        base_url=f"http://127.0.0.1:{args.port}", trust_env=False, timeout=90
    ) as local:
        for name in args.models:
            for result in evaluate(local, name, matrix, args.format):
                print(json.dumps(result), flush=True)
