"""Exercise local tool responses with incomplete or inconsistent data."""

import json

from devdoctor.providers import docker, mobile
from devdoctor.types import Risk, ShellResult
from tests.conftest import FakeShell


def test_docker_mixed_output():
    assert not docker._parse_df('\n{"Type":"unknown"}\n{"other":1}\n[]')
    assert not docker._parse_df("[]")
    assert docker._parse_df('{\n"Type": "Images"\n}')
    assert docker._parse_size(None) == 0
    assert docker._parse_volume_details("oops") is None
    assert docker._parse_volume_details('{"Volumes":[null,{}]}') == [{}]
    assert not docker._volume_is_unused({})
    assert not docker._volume_is_unused({"UsageData": {}})


def test_docker_only_offers_individually_verified_volumes():
    shell = FakeShell()
    provider = docker.DockerProvider(shell)

    def scan(rows):
        shell.responses[tuple(docker._VOLUME_DETAILS_COMMAND)] = ShellResult(
            0, json.dumps(rows), ""
        )
        return provider._discover_unused_volumes(8000000, "docker")

    assert not scan({})
    assert not scan([{"Links": 0}])
    [entry] = scan(
        [
            {"Links": 0, "Name": "unreadable"},
            {"UsageData": {"RefCount": 0}, "Name": "test", "Size": "2MB"},
        ]
    )
    assert entry.risk is Risk.DANGEROUS
    assert any("skipped 1" in msg for msg in provider.diagnostics)
    assert any("summary reported" in msg for msg in provider.diagnostics)


def test_simulator_probe_ignores_invalid_data(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    derived = tmp_path / "Library/Developer/Xcode/DerivedData"
    (derived / "empty").mkdir(parents=True)
    (derived / "index").touch()
    shell = FakeShell(which_table={"xcrun": "xcrun"})
    provider = mobile.XcodeProvider(shell)
    for code, output in [(1, ""), (0, "?"), (0, "[]"), (0, '{"devices":{"a":false,"b":[{}]}}')]:
        shell.responses[("xcrun", "simctl", "list", "devices", "unavailable", "-j")] = ShellResult(
            code, output, ""
        )
        assert not provider.discover()
    assert len(provider.diagnostics) == 2


def test_missing_android_sdk(tmp_path, monkeypatch):
    # Hosted Linux runners preinstall the SDK and export both paths.
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("ANDROID_HOME", "ANDROID_SDK_ROOT", "ANDROID_AVD_HOME"):
        monkeypatch.delenv(name, raising=False)
    provider = mobile.AndroidSdkProvider(FakeShell())
    assert provider._sdk_root() is None
    assert provider.discover() == []


def test_empty_android_sdk(tmp_path, monkeypatch):
    monkeypatch.setenv("ANDROID_SDK_ROOT", str(tmp_path))
    monkeypatch.setenv("ANDROID_AVD_HOME", str(tmp_path))
    provider = mobile.AndroidSdkProvider(FakeShell())
    assert not provider.discover()
    manager = tmp_path / "tools/bin/sdkmanager"
    manager.parent.mkdir(parents=True)
    manager.touch()
    assert provider._sdkmanager(tmp_path) == str(manager)
    package = tmp_path / "system-images/v1/api/x86/package.xml"
    package.parent.mkdir(parents=True)
    package.touch()
    (tmp_path / "example.avd").mkdir()
    assert not provider.discover()


def test_failed_cache_queries(monkeypatch):
    from devdoctor.providers import tool_caches as caches

    assert caches._path_from_output("undefined\noff\nnull\n") is None
    for cls in (
        caches.PnpmStoreProvider,
        caches.BunCacheProvider,
        caches.YarnCacheProvider,
        caches.GoCachesProvider,
        caches.NuGetCacheProvider,
        caches.CondaCacheProvider,
    ):
        provider = cls(FakeShell())
        monkeypatch.setattr(provider, "_probe", lambda _: ShellResult(1, "", "failed"))
        assert not provider.discover()
        assert provider.diagnostics


def test_cache_queries_with_no_usable_paths(tmp_path, monkeypatch):
    from devdoctor.providers import tool_caches as caches

    for cls, outputs in (
        (caches.GoCachesProvider, ["?", "[]", json.dumps({"GOCACHE": str(tmp_path)})]),
        (caches.NuGetCacheProvider, [f"warning\nhttp-cache: {tmp_path}"]),
        (
            caches.CondaCacheProvider,
            ["?", '{"pkgs_dirs":[]}', json.dumps({"pkgs_dirs": [str(tmp_path)]})],
        ),
        (caches.CondaEnvironmentsProvider, ["[]", "{}", json.dumps({"envs": [str(tmp_path)]})]),
    ):
        provider = cls(FakeShell())
        for output in outputs:
            monkeypatch.setattr(provider, "_probe", lambda _, text=output: ShellResult(0, text, ""))
            assert not provider.discover()
    (tmp_path / "archive").write_bytes(b"x" * 4096)
    shell = FakeShell()
    shell.responses[("yarn", "config", "get", "cacheFolder")] = ShellResult(0, "undefined", "")
    shell.responses[("yarn", "cache", "dir")] = ShellResult(0, str(tmp_path), "")
    [cache] = caches.YarnCacheProvider(shell).discover()
    assert cache.risk is Risk.SAFE
