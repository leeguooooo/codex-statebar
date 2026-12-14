"""Keep an existing local daemon aligned with the standalone Codex installer."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys


def _manifest(root: Path) -> dict:
    data = json.loads((root / "codex-package.json").read_text())
    if not isinstance(data, dict) or data.get("entrypoint") != "bin/codex":
        raise ValueError("invalid Codex package")
    return data


def _version(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d+\.\d+\.\d+", value):
        raise ValueError("expected stable release")
    return tuple(map(int, value.split(".")))


def package_cli(root: Path) -> Path:
    root = root.resolve(strict=True)
    manifest = _manifest(root)
    cli = root / "bin/codex"
    if not cli.is_file() or not os.access(cli, os.X_OK):
        raise ValueError("missing Codex executable")
    for key in ("execServer", "pathDir", "resourcesDir"):
        if key in manifest and not (root / manifest[key]).exists():
            raise ValueError("incomplete Codex package")
    return cli


def _idle(home: Path) -> bool:
    # The CLI has no atomic "update when idle" option. Defer for remote
    # control, another terminal client, or a live worker under the daemon.
    state = home / "app-server-daemon"
    settings = state / "settings.json"
    if settings.exists() and json.loads(settings.read_text()).get("remoteControlEnabled", True):
        return False
    pid = int(json.loads((state / "daemon.pid").read_text())["pid"])
    if sys.platform == "darwin":
        # A listening Unix socket and each accepted connection have separate
        # descriptors with the same name. Count only this CODEX_HOME's socket.
        sock = (home / "app-server-control/app-server-control.sock").resolve(strict=True)
        names = subprocess.check_output(
            ["/usr/sbin/lsof", "-nP", "-a", "-p", str(pid), "-U", "-Fn"],
            text=True, timeout=4,
        )
        if names.splitlines().count("n" + str(sock)) != 1:
            return False
    rows = subprocess.check_output(
        ["ps", "-x", "-o", "pid=,ppid=,tty=,comm="], text=True, timeout=3
    )
    found = False
    for row in rows.splitlines():
        proc, parent, tty, command = row.split(None, 3)
        if int(proc) == pid:
            found = Path(command).name == "codex"
        elif int(parent) == pid:
            return False
        elif sys.platform != "darwin" and tty != "?" and Path(command).name in ("codex", "codex-cxs"):
            return False
    return found


def sync() -> bool:
    """Return False if a known upgrade is pending. Never create a daemon."""
    from .codex_launcher import _standalone_bin_dir, independent_process_environment

    if os.name != "posix" or os.environ.get("CODEX_STATEBAR_NO_DAEMON_SYNC") == "1":
        return True
    import fcntl

    root = _standalone_bin_dir().parent
    packages = root.parent.parent
    daemon = packages / "app-server-daemon/current"
    pending = False
    try:
        installed = _manifest(daemon)
        target = _manifest(root)
        version = _version(target["version"])
        if target["target"] != installed["target"] or version <= _version(installed["version"]):
            return True
        pending = True
        with (daemon.parent / ".cxs-sync.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            cli = package_cli(root)
            if _manifest(cli.parent.parent) != target or _manifest(daemon) != installed:
                return False
            env = independent_process_environment()
            env.pop("CODEX_STATEBAR_STATUS_COMMAND", None)
            command = [str(cli), "app-server", "daemon"]

            def status():
                return json.loads(subprocess.check_output(
                    [*command, "version"], env=env, text=True,
                    stderr=subprocess.DEVNULL, timeout=5,
                ))

            state = packages.parent / "app-server-daemon"
            try:
                before = status()
            except subprocess.CalledProcessError:
                # Some CLI versions return nonzero when no daemon is installed
                # in memory. Never infer this from a failed probe alone.
                if ((state / "daemon.pid").exists()
                        or (packages.parent / "app-server-control/app-server-control.sock").exists()):
                    return False
                before = dict(status="stopped", cliVersion=target["version"],
                              managedCodexVersion=installed["version"])
            if (before.get("cliVersion") != target["version"]
                    or before.get("managedCodexVersion") != installed["version"]
                    or before.get("status") not in ("running", "stopped")):
                return False
            if before["status"] == "running" and (
                before.get("appServerVersion") != installed["version"]
                or not _idle(packages.parent)
            ):
                return False
            subprocess.run(
                [*command, "update", "--from-cli", "--yes"], env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, check=True, timeout=120,
            )
            if before["status"] == "stopped":
                return _manifest(daemon)["version"] == target["version"]
            after = status()
            return (after.get("managedCodexVersion") == target["version"]
                    and after.get("appServerVersion") == target["version"])
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        return not pending
