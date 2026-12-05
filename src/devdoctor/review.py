"""Create a recommendation link to an already running local web UI."""

from __future__ import annotations

import http.client
import json
import re
from http import HTTPStatus

import click

_TOKEN = re.compile(r"[A-Za-z0-9_-]{32}")
_RESPONSE_LIMIT = 4096


def create_review_link(port: int, providers: tuple[str, ...]) -> str:
    # The CLI talks directly to loopback. Proxy variables and HTTP redirects
    # must never send the recommendation to another host.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    try:
        conn.request(
            "POST",
            "/api/clean/reviews",
            json.dumps({"providers": providers}),
            {"Content-Type": "application/json"},
        )
        response = conn.getresponse()
        payload = response.read(_RESPONSE_LIMIT)
    except (OSError, http.client.HTTPException) as exc:
        raise click.ClickException(
            f"Could not reach DevDoctor. Start the local UI with devdoctor serve --port {port} "
            "and try again."
        ) from exc
    finally:
        conn.close()

    if response.status in (HTTPStatus.BAD_REQUEST, HTTPStatus.UNPROCESSABLE_ENTITY):
        raise click.ClickException(
            "Use up to six valid provider IDs. Run devdoctor providers to list them."
        )
    if response.status != HTTPStatus.CREATED:
        raise click.ClickException(
            "The local server could not create a review. Check that the running DevDoctor "
            "supports recommendation links."
        )

    try:
        data = json.loads(payload)
    except ValueError:
        data = None
    token = data.get("token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise click.ClickException("The local server did not return a valid review link.")
    return f"http://127.0.0.1:{port}/disk/review/{token}"
