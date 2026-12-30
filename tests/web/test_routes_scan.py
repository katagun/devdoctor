import asyncio
import json
import socket
import threading
from pathlib import Path

import pytest
from httpx import AsyncClient
from httpx_sse import aconnect_sse
from starlette.testclient import TestClient

from devdoctor import coverage
from devdoctor.discovery import ProviderFinished, ProviderStarted, ScanStarted
from devdoctor.types import ProviderTiming, SnapshotKind
from devdoctor.web.app import build_app
from tests.conftest import FakeShell
from tests.web.sse_server import run_server


def _client(tmp_path: Path, monkeypatch) -> TestClient:
    yaml = tmp_path / "paths.yaml"
    yaml.write_text("[]\n")
    monkeypatch.setenv("DEVDOCTOR_PATHS_YAML", str(yaml))
    (tmp_path / "index.html").write_text("<!doctype html><title>t</title>")
    shell = FakeShell(which_table={"ollama": None, "docker": None})
    app = build_app(shell, allowed_hosts={"testserver"}, static_dir=tmp_path)
    return TestClient(app)


def test_scan_returns_report_json(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    r = client.get("/api/scan", headers={"Host": "testserver"})
    assert r.status_code == 200
    body = r.json()
    assert "entries" in body
    assert "scanned_at" in body
    assert isinstance(body["entries"], list)


def test_disk_scan_alias_returns_report_json(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    r = client.get("/api/disk/scan", headers={"Host": "testserver"})
    assert r.status_code == 200
    body = r.json()
    assert "entries" in body
    assert "scanned_at" in body


def test_coverage_measures_unclassified_paths_without_saving_scan_state(tmp_path, monkeypatch):
    home = tmp_path / "home"
    sizes = {"largest": 16_384, "smaller": 4_096, "provider-data": 32_768}
    for name, size in sizes.items():
        path = home / name
        path.mkdir(parents=True)
        (path / "file").write_bytes(b"x" * size)
    locked = home / "locked"
    locked.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("DEVDOCTOR_PROJECT_ROOTS", str(home))
    client = _client(tmp_path, monkeypatch)
    (tmp_path / "paths.yaml").write_text(
        "- name: fixture-cache\n"
        "  platforms: [darwin, linux]\n"
        "  risk: safe\n"
        f"  paths: ['{home / 'provider-data'}']\n"
        "  recipe: 'rm -rf {path}'\n"
    )
    real_list = coverage._list

    def unreadable_listing(directory, *args):
        if Path(directory) == locked.resolve():
            return None
        return real_list(directory, *args)

    monkeypatch.setattr(coverage, "_list", unreadable_listing)

    response = client.get("/api/disk/coverage")

    assert response.status_code == 200
    body = response.json()
    assert body["classified_bytes"] == sizes["provider-data"]
    assert [(Path(row["path"]).name, row["bytes"]) for row in body["unclassified"]] == [
        ("largest", sizes["largest"]),
        ("smaller", sizes["smaller"]),
    ]
    assert body["skipped"] == 1
    assert body["skipped_paths"] == [str(locked.resolve())]
    assert client.get("/api/dashboard/disk-summary").json() is None
    assert client.get("/api/snapshots").json() == []
    assert all((home / name / "file").stat().st_size == size for name, size in sizes.items())


def test_scan_respects_risk_filter(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    r = client.get("/api/scan?risk=safe", headers={"Host": "testserver"})
    assert r.status_code == 200


def test_scan_bad_risk_is_422(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    r = client.get("/api/scan?risk=maybe", headers={"Host": "testserver"})
    assert r.status_code == 422


def test_scan_min_size_parsed(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    r = client.get("/api/scan?min_size=100M", headers={"Host": "testserver"})
    assert r.status_code == 200


def test_providers_lists_registered(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    r = client.get("/api/providers", headers={"Host": "testserver"})
    assert r.status_code == 200
    names = {p["name"] for p in r.json()}
    assert {"ollama", "docker", "lm-studio-models", "huggingface-hub"} <= names


def test_recipe_returns_commented_script(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    r = client.post("/api/recipe", json={}, headers={"Host": "testserver"})
    assert r.status_code == 200
    body = r.json()
    assert body["script"].startswith("#!/usr/bin/env bash")


def test_recipe_respects_provider_filter(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    r = client.post(
        "/api/recipe",
        json={"providers": ["ollama"]},
        headers={"Host": "testserver"},
    )
    assert r.status_code == 200


def test_scan_without_snapshot_flag_writes_nothing(tmp_path, monkeypatch) -> None:
    from devdoctor import history

    client = _client(tmp_path, monkeypatch)
    resp = client.get("/api/scan", headers={"Host": "testserver"})
    assert resp.status_code == 200
    snapshot_dir = history.default_snapshot_dir()
    assert not snapshot_dir.exists() or list(snapshot_dir.glob("*.json")) == []


def test_scan_with_snapshot_flag_writes_auto(tmp_path, monkeypatch) -> None:
    from devdoctor import history

    client = _client(tmp_path, monkeypatch)
    resp = client.get("/api/scan?snapshot=true", headers={"Host": "testserver"})
    assert resp.status_code == 200
    files = list(history.default_snapshot_dir().glob("*.json"))
    assert len(files) == 1
    assert files[0].name.endswith("--auto.json")


def test_scan_skips_auto_snapshot_inside_min_interval(tmp_path, monkeypatch) -> None:
    """Filter-chip changes on the disk page send `snapshot=true` on every fetch.
    Without server-side rate limiting, a daily-cadence user would still see
    one auto-snapshot per click. The min-interval param is the cadence."""
    from devdoctor import history

    client = _client(tmp_path, monkeypatch)
    snapshot_dir = history.default_snapshot_dir()
    # First call: writes (no prior auto-snapshot exists).
    r1 = client.get(
        "/api/scan?snapshot=true&snapshot_min_interval_ms=86400000",
        headers={"Host": "testserver"},
    )
    assert r1.status_code == 200
    assert len(list(snapshot_dir.glob("*--auto.json"))) == 1

    # Second call moments later with daily interval (86,400,000 ms): skipped.
    r2 = client.get(
        "/api/scan?snapshot=true&snapshot_min_interval_ms=86400000",
        headers={"Host": "testserver"},
    )
    assert r2.status_code == 200
    assert len(list(snapshot_dir.glob("*--auto.json"))) == 1


def test_scan_writes_auto_snapshot_when_min_interval_zero(tmp_path, monkeypatch) -> None:
    """Live cadence (staleTime=0) opts out of rate-limiting — every scan should
    still record. Backward-compat with the no-param case."""
    from devdoctor import history

    client = _client(tmp_path, monkeypatch)
    snapshot_dir = history.default_snapshot_dir()
    for _ in range(3):
        client.get(
            "/api/scan?snapshot=true&snapshot_min_interval_ms=0",
            headers={"Host": "testserver"},
        )
    assert len(list(snapshot_dir.glob("*--auto.json"))) == 3


def test_scan_with_snapshot_flag_prunes_to_retention(tmp_path, monkeypatch) -> None:
    from datetime import UTC, datetime

    from devdoctor import history
    from devdoctor.types import ProviderTiming, Report, SnapshotKind

    monkeypatch.setattr(history, "AUTO_SNAPSHOT_RETENTION", 3)
    client = _client(tmp_path, monkeypatch)
    snapshot_dir = history.default_snapshot_dir()

    # Seed 5 existing auto-snapshots.
    for i in range(5):
        ts = datetime(2026, 4, 24, 10, 0, i, tzinfo=UTC)
        r = Report(
            entries=[],
            scanned_at=ts,
            hostname="h",
            platform="darwin",
            kind=SnapshotKind.AUTO,
            started_at=ts,
            duration_ms=10,
            per_provider=[ProviderTiming("p", 0, 0, 10)],
        )
        history.write_snapshot(r, snapshot_dir)

    resp = client.get("/api/scan?snapshot=true", headers={"Host": "testserver"})
    assert resp.status_code == 200
    remaining = sorted(p.name for p in snapshot_dir.glob("*--auto.json"))
    # 5 seeded + 1 new = 6; prune(keep=3) leaves 3.
    assert len(remaining) == 3


def test_filtered_scans_never_write_an_auto_snapshot(tmp_path, monkeypatch) -> None:
    """A filtered report covers part of the disk; storing it reads as a drop (#103)."""
    from devdoctor import history

    client = _client(tmp_path, monkeypatch)
    snapshot_dir = history.default_snapshot_dir()
    for query in ("risk=safe", "min_size=100M", "provider=ollama"):
        resp = client.get(
            f"/api/scan?snapshot=true&snapshot_min_interval_ms=0&{query}",
            headers={"Host": "testserver"},
        )
        assert resp.status_code == 200
    assert not snapshot_dir.exists() or list(snapshot_dir.glob("*.json")) == []

    resp = client.get("/api/scan?snapshot=true", headers={"Host": "testserver"})
    assert resp.status_code == 200
    assert len(list(snapshot_dir.glob("*--auto.json"))) == 1


def _app_for_port(tmp_path: Path, monkeypatch, port: int):
    yaml = tmp_path / "paths.yaml"
    yaml.write_text("[]\n")
    monkeypatch.setenv("DEVDOCTOR_PATHS_YAML", str(yaml))
    (tmp_path / "index.html").write_text("<!doctype html><title>t</title>")
    shell = FakeShell(which_table={"ollama": None, "docker": None})
    return build_app(shell, allowed_hosts={f"127.0.0.1:{port}"}, static_dir=tmp_path)


def _bind_loopback_socket() -> tuple[socket.socket, int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    return sock, sock.getsockname()[1]


async def _progress_events(frames, limit: int, timeout: float = 5.0) -> list[dict]:
    """Read up to `limit` progress frames from one long-lived `aiter_sse()` generator.

    httpx allows one pass over a response body, so each test creates the
    generator once (`frames = es.aiter_sse()`) and resumes it here; breaking out
    of `async for` leaves an async generator suspended, not closed.
    """
    seen: list[dict] = []

    async def read() -> None:
        async for sse in frames:
            if sse.event != "progress":
                continue
            seen.append(json.loads(sse.data))
            if len(seen) >= limit:
                return

    await asyncio.wait_for(read(), timeout)
    return seen


async def test_scan_progress_stream_sends_the_current_snapshot_first(tmp_path, monkeypatch):
    sock, port = _bind_loopback_socket()
    app = _app_for_port(tmp_path, monkeypatch, port)

    with run_server(app, sock):
        async with AsyncClient(base_url=f"http://127.0.0.1:{port}") as c:
            async with aconnect_sse(c, "GET", "/api/scan/progress", timeout=10) as es:
                assert es.response.headers["content-type"].startswith("text/event-stream")
                frames = es.aiter_sse()
                (first,) = await _progress_events(frames, 1)
    assert first["status"] == "idle"
    assert first["scan_id"] == 0


async def test_scan_progress_stream_follows_the_hub_and_ends_on_done(tmp_path, monkeypatch):
    sock, port = _bind_loopback_socket()
    app = _app_for_port(tmp_path, monkeypatch, port)
    report = app.state.scan_progress.observer()

    with run_server(app, sock):
        async with AsyncClient(base_url=f"http://127.0.0.1:{port}") as c:
            async with aconnect_sse(c, "GET", "/api/scan/progress", timeout=10) as es:
                frames = es.aiter_sse()
                (first,) = await _progress_events(frames, 1)
                assert first["status"] == "idle"

                report(ScanStarted(providers=("a",)))
                (running,) = await _progress_events(frames, 1)
                assert (running["status"], running["total"], running["done"]) == (
                    "running",
                    1,
                    0,
                )

                report(ProviderStarted("a"))
                report(
                    ProviderFinished(ProviderTiming(name="a", bytes=42, entries=1, duration_ms=3))
                )
                latest = await _progress_events(frames, 2)
                assert latest[-1]["status"] == "done"
                assert latest[-1]["bytes"] == 42

                # The generator ends after the transition it observed: the stream is exhausted.
                rest = []
                async for frame in frames:
                    rest.append(frame)
                assert rest == []


async def test_scan_progress_stream_stays_open_after_an_initial_done(tmp_path, monkeypatch):
    sock, port = _bind_loopback_socket()
    app = _app_for_port(tmp_path, monkeypatch, port)
    hub = app.state.scan_progress
    earlier = hub.observer()
    earlier(ScanStarted(providers=("a",)))
    earlier(ProviderStarted("a"))
    earlier(ProviderFinished(ProviderTiming(name="a", bytes=1, entries=1, duration_ms=1)))
    assert hub.snapshot().status == "done"

    with run_server(app, sock):
        async with AsyncClient(base_url=f"http://127.0.0.1:{port}") as c:
            async with aconnect_sse(c, "GET", "/api/scan/progress", timeout=10) as es:
                frames = es.aiter_sse()
                (first,) = await _progress_events(frames, 1)
                assert first["status"] == "done"

                # A new scan starting afterwards still reaches this stream.
                hub.observer()(ScanStarted(providers=("b", "c")))
                (running,) = await _progress_events(frames, 1)
                assert (running["status"], running["scan_id"], running["total"]) == (
                    "running",
                    2,
                    2,
                )


def test_scan_route_reports_progress_to_the_hub(tmp_path, monkeypatch) -> None:
    client = _client(tmp_path, monkeypatch)
    hub = client.app.state.scan_progress
    assert hub.snapshot().status == "idle"

    resp = client.get("/api/scan", headers={"Host": "testserver"})

    assert resp.status_code == 200
    snap = hub.snapshot()
    assert snap.scan_id == 1
    assert snap.status == "done"
    assert snap.done == snap.total == len(resp.json()["per_provider"])


def _count_scan_writes(app, monkeypatch, snapshots):
    storage_type = type(app.state.storage)
    real_write = storage_type.write_disk_dashboard_summary
    save = storage_type.write_disk_snapshot
    saved = []

    def counting_save(self, report):
        saved.append(report)
        return save(self, report)

    if snapshots == 2:
        # One caller is inside its retention interval, the other requests a fresh snapshot.
        from datetime import UTC, datetime

        from devdoctor.types import Report

        app.state.storage.write_disk_snapshot(
            Report([], datetime.now(UTC), "test", "linux", kind=SnapshotKind.AUTO)
        )
    monkeypatch.setattr(storage_type, "write_disk_snapshot", counting_save)
    writes: list[object] = []

    def counting_write(self, report):
        writes.append(report)
        return real_write(self, report)

    monkeypatch.setattr(storage_type, "write_disk_dashboard_summary", counting_write)

    return writes, saved


@pytest.mark.parametrize(
    ("first_path", "second_path", "snapshots"),
    [
        ("/api/scan", "/api/scan", 0),
        ("/api/scan", "/api/disk/coverage", 0),
        ("/api/scan", "/api/scan?snapshot=true", 1),
        ("/api/scan?snapshot=true", "/api/scan", 1),
        ("/api/scan?snapshot=true", "/api/scan?snapshot=true", 1),
        (
            "/api/scan?snapshot=true&snapshot_min_interval_ms=86400000",
            "/api/scan?snapshot=true&snapshot_min_interval_ms=0",
            2,
        ),
        (
            "/api/scan?snapshot=true&snapshot_min_interval_ms=0",
            "/api/scan?snapshot=true&snapshot_min_interval_ms=86400000",
            2,
        ),
    ],
)
async def test_concurrent_requests_share_unfiltered_discovery(
    tmp_path, monkeypatch, first_path, second_path, snapshots
):
    """Two identical full scans used to run at once and slow each other about 5x."""
    from devdoctor.web import routes_scan, scan_coalescer

    # A second request has joined only once it waits on the leader's future.
    joined = threading.Event()

    class ObservedFuture(scan_coalescer.Future):
        def result(self, timeout=None):
            joined.set()
            return super().result(timeout)

    monkeypatch.setattr(scan_coalescer, "Future", ObservedFuture)
    sock, port = _bind_loopback_socket()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    app = _app_for_port(tmp_path, monkeypatch, port)
    real_scan = routes_scan.discovery.scan
    entered, release = threading.Event(), threading.Event()
    calls: list[int] = []

    def gated_scan(*args, **kwargs):
        calls.append(1)
        entered.set()
        release.wait(10)
        return real_scan(*args, **kwargs)

    monkeypatch.setattr(routes_scan.discovery, "scan", gated_scan)
    writes, saved = _count_scan_writes(app, monkeypatch, snapshots)

    with run_server(app, sock):
        async with AsyncClient(base_url=f"http://127.0.0.1:{port}") as c:
            first = asyncio.create_task(c.get(first_path, timeout=15))
            second = None
            try:
                assert await asyncio.to_thread(entered.wait, 10)
                second = asyncio.create_task(c.get(second_path, timeout=15))
                assert await asyncio.to_thread(joined.wait, 10), "the second scan did not join"
            finally:
                release.set()
                one = await first
                two = await second if second is not None else None

    assert one.status_code == 200
    assert two is not None and two.status_code == 200
    if second_path == "/api/disk/coverage":
        assert two.json()["unclassified"] == []
    else:
        assert one.json()["entries"] == two.json()["entries"]
    assert len(calls) == 1
    assert len(writes) == 1
    assert len(app.state.storage.list_disk_snapshots()) == snapshots
    assert len(saved) == min(snapshots, 1)


@pytest.mark.parametrize("refresh_while_pending", [False, True])
async def test_scan_started_before_cleanup_cannot_restore_saved_state(
    tmp_path, monkeypatch, refresh_while_pending
):
    from devdoctor.web import routes_scan

    sock, port = _bind_loopback_socket()
    app = _app_for_port(tmp_path, monkeypatch, port)
    real_scan = routes_scan.discovery.scan
    scanned, release = threading.Event(), threading.Event()

    def gated_scan(*args, **kwargs):
        report = real_scan(*args, **kwargs)
        if not scanned.is_set():
            scanned.set()
            assert release.wait(10), "test did not release the scan"
        return report

    monkeypatch.setattr(routes_scan.discovery, "scan", gated_scan)
    with run_server(app, sock):
        async with AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
            url = "/api/scan?snapshot=true&snapshot_min_interval_ms=86400000"
            pending = asyncio.create_task(client.get(url, timeout=15))
            try:
                assert await asyncio.to_thread(scanned.wait, 10), "scan never reached storage"
                app.state.disk_dashboard_cache.invalidate(app.state.storage)
                if refresh_while_pending:
                    # A refresh must not join the pre-cleanup scan.
                    fresh = await client.get(url, timeout=5)
                    assert fresh.status_code == 200
            finally:
                release.set()
                result = await pending

            assert result.status_code == 200
            storage = app.state.storage
            if not refresh_while_pending:
                assert (await client.get("/api/dashboard/disk-summary")).json() is None
                assert not storage.list_disk_snapshots(kind=SnapshotKind.AUTO)
                fresh = await client.get(url)
                assert fresh.status_code == 200
            assert (await client.get("/api/dashboard/disk-summary")).json() is not None
            [saved] = storage.list_disk_snapshots(kind=SnapshotKind.AUTO)
            assert saved.scanned_at == fresh.json()["scanned_at"]
            assert saved.scanned_at != result.json()["scanned_at"]


def test_duplicate_search_is_on_demand_and_does_not_store_snapshots(tmp_path, monkeypatch):
    from devdoctor import duplicates

    client = _client(tmp_path, monkeypatch)
    home = tmp_path / "home"
    downloads = home / "Downloads"
    downloads.mkdir(parents=True)
    for name in ("first", "second"):
        (downloads / name).write_bytes(b"test")
    calls = []
    real = duplicates.find_duplicates

    def search(root):
        calls.append(root)
        return real(root, minimum=4)

    monkeypatch.setattr(duplicates, "find_duplicates", search)
    assert client.get("/api/scan").status_code == 200
    assert not calls
    result = client.get("/api/disk/duplicates")
    assert result.status_code == 200
    assert calls == [home]
    body = result.json()
    assert body["risk"] == "dangerous"
    assert body["repeated_bytes"] == 4
    assert body["groups"][0]["paths"] == [str(downloads / n) for n in ("first", "second")]
    assert not client.app.state.storage.list_disk_snapshots()
