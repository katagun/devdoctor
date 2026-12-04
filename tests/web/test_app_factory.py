from pathlib import Path

from starlette.testclient import TestClient

from devdoctor import __version__
from devdoctor.web import app as web_app
from devdoctor.web.app import build_app
from tests.conftest import FakeShell


def test_build_app_returns_fastapi_with_static_mount(tmp_path: Path):
    # Build the app with a custom static dir so we don't depend on the
    # packaged placeholder.
    (tmp_path / "index.html").write_text("<!doctype html><title>test</title>")
    app = build_app(FakeShell(), allowed_hosts={"testserver"}, static_dir=tmp_path)
    client = TestClient(app)

    r = client.get("/", headers={"Host": "testserver"})
    assert r.status_code == 200
    assert "test" in r.text


def test_spa_catch_all_serves_index_for_unknown_paths(tmp_path: Path):
    (tmp_path / "index.html").write_text("<!doctype html><title>spa</title>")
    app = build_app(FakeShell(), allowed_hosts={"testserver"}, static_dir=tmp_path)
    client = TestClient(app)

    r = client.get("/some/client-route", headers={"Host": "testserver"})
    assert r.status_code == 200
    assert "spa" in r.text


def test_api_route_not_shadowed_by_static(tmp_path: Path):
    (tmp_path / "index.html").write_text("<!doctype html><title>x</title>")
    app = build_app(FakeShell(), allowed_hosts={"testserver"}, static_dir=tmp_path)

    @app.get("/api/ping")
    def ping():
        return {"ok": True}

    client = TestClient(app)
    r = client.get("/api/ping", headers={"Host": "testserver"})
    assert r.status_code == 200
    assert r.json() == {"ok": True}


def test_health_route_supports_desktop_readiness(tmp_path: Path):
    (tmp_path / "index.html").write_text("<!doctype html><title>x</title>")
    app = build_app(FakeShell(), allowed_hosts={"testserver"}, static_dir=tmp_path)
    client = TestClient(app)

    r = client.get("/api/health", headers={"Host": "testserver"})
    assert r.status_code == 200
    assert r.json() == {"ok": True, "app": "DevDoctor", "version": __version__}


def test_app_disables_fastapi_telemetry_even_with_exporter_opt_in(tmp_path: Path, monkeypatch):
    (tmp_path / "index.html").write_text("<!doctype html><title>x</title>")
    fastapi = web_app.FastAPI
    options = {}

    def capture_fastapi(**kwargs):
        options.update(kwargs)
        return fastapi(**kwargs)

    monkeypatch.setenv("FASTAPI_OTEL_AUTO_CONFIGURE", "true")
    monkeypatch.setattr(web_app, "FastAPI", capture_fastapi)
    app = build_app(FakeShell(), allowed_hosts={"testserver"}, static_dir=tmp_path)

    assert options["telemetry"] == {
        "tracing": False,
        "metrics": False,
        "logs": False,
        "operation_spans": False,
        "auto_configure": False,
    }
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200


def test_unknown_api_route_is_404_not_spa(tmp_path: Path):
    (tmp_path / "index.html").write_text("<!doctype html><title>x</title>")
    app = build_app(FakeShell(), allowed_hosts={"testserver"}, static_dir=tmp_path)
    client = TestClient(app)

    r = client.get("/api/nope", headers={"Host": "testserver"})
    assert r.status_code == 404
