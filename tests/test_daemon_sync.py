import json
import os
import subprocess

import pytest

from codex_statebar import codex_launcher as launch, daemon_sync as ds

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX launcher")


@pytest.fixture
def packages(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_STATEBAR_NO_DAEMON_SYNC", raising=False)
    def package(name, version):
        root = tmp_path / "packages" / name / "current"
        (root / "bin").mkdir(parents=True, exist_ok=True)
        (root / "codex-package.json").write_text(json.dumps(dict(
            version=version, entrypoint="bin/codex", target="arm64")))
        cli = root / "bin/codex"
        cli.write_text("#!/bin/sh\nexit 1\n")
        cli.chmod(0o755)
        return cli
    package("app-server-daemon", "0.163.0")
    package("standalone", "0.177.4")
    return package


@pytest.mark.parametrize("version", ["0.163.0", "0.162.0", "0.177.4-beta.2"])
def test_no_unnecessary_probes(packages, version, monkeypatch):
    packages("standalone", version)
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: pytest.fail())
    assert ds.sync()


@pytest.mark.parametrize("idle,verified", [(True, True), (False, False), (True, False)])
def test_sync(packages, idle, verified, monkeypatch):
    calls = []
    def status(cmd, **kw):
        version = "0.177.4" if calls and verified else "0.163.0"
        return json.dumps(dict(cliVersion="0.177.4", status="running",
                               managedCodexVersion=version, appServerVersion=version))
    monkeypatch.setattr(ds, "_idle", lambda home: idle)
    monkeypatch.setattr(subprocess, "check_output", status)
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    assert ds.sync() is verified
    expected = [str(launch._standalone_bin_dir() / "codex"), "app-server", "daemon",
                "update", "--from-cli", "--yes"]
    assert calls == ([expected] if idle else [])


def test_manual_update_bypasses_alias(packages, monkeypatch):
    args = ["app-server", "daemon", "update", "--from-cli"]
    monkeypatch.setattr(launch, "_exec_chain", lambda paths, argv, env: (paths, argv))
    assert launch.launch(args) == ([launch._standalone_bin_dir() / "codex"], args)


@pytest.mark.parametrize("code", [0, 1])
def test_sync_only_after_success(packages, monkeypatch, code):
    from types import SimpleNamespace
    calls = []
    monkeypatch.setattr(launch, "inspect_install", lambda: SimpleNamespace(
        official=SimpleNamespace(path="official")))
    monkeypatch.setattr(subprocess, "call", lambda cmd, **kw: code)
    monkeypatch.setattr(ds, "sync", lambda: calls.append(1) or True)
    assert launch.launch(["update"]) == code
    assert calls == ([1] if code == 0 else [])


def test_busy_fallback(packages, monkeypatch):
    from types import SimpleNamespace
    from codex_statebar import guard, update_check
    monkeypatch.setattr(guard, "ensure_installed", lambda: None)
    monkeypatch.setattr(update_check, "schedule", lambda *a: None)
    binary = SimpleNamespace(path="official", patched=False)
    monkeypatch.setattr(launch, "inspect_install", lambda: SimpleNamespace(
        official=binary, selected=binary, patched=None))
    monkeypatch.setattr(ds, "sync", lambda: False)
    monkeypatch.setattr(launch, "_exec_chain", lambda paths, argv, env: argv)
    assert launch.launch(["--yolo"]) == ["--no-daemon", "--yolo"]
    assert launch.launch(["exec"]) == ["exec"]
    assert launch.launch(["--remote=ws://localhost"]) == ["--remote=ws://localhost"]


def test_connected_mac_client_defers_update(tmp_path, monkeypatch):
    state = tmp_path / "app-server-daemon"
    state.mkdir()
    (state / "daemon.pid").write_text('{"pid": 42}')
    sock = tmp_path / "app-server-control/app-server-control.sock"
    sock.parent.mkdir()
    sock.touch()
    monkeypatch.setattr(ds.sys, "platform", "darwin")
    def output(cmd, **kwargs):
        return f"n{sock.resolve()}\nn{sock.resolve()}\n" if cmd[0].endswith("lsof") else "42 1 ?? codex"
    monkeypatch.setattr(subprocess, "check_output", output)
    assert not ds._idle(tmp_path)


def test_guard_retries_even_without_launcher_change(monkeypatch, tmp_path):
    from codex_statebar import guard
    calls = []
    monkeypatch.setattr(guard, "_managed_dir", lambda: tmp_path)
    monkeypatch.setattr(ds, "sync", lambda: calls.append("sync"))
    assert guard.run() == 0
    assert calls == ["sync"]
