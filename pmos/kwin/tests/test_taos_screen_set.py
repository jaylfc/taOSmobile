"""tsk-d3ujgq: taos-screen-set, the only writer of /var/lib/taos/screen."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import stat
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parents[0] / "bin" / "taos-screen-set"

VALUES = ("kiosk", "native", "native-once", "status")
FIXED = "/var/lib/taos/screen"
LOGGER_STUB = '#!/bin/sh\nprintf "%s\\n" "$*" >> "$TAOS_TEST_LOGGER_LOG"\n'

# TAOS_SCREEN_FILE counts only when the program does not run as root, so the
# tests that run the script as a subprocess skip under root (the product rule).
# The module-level tests patch the euid and run everywhere.
needs_no_root = pytest.mark.skipif(
    os.geteuid() == 0, reason="TAOS_SCREEN_FILE counts only when not root")


def _load():
    loader = importlib.machinery.SourceFileLoader("taos_screen_set_under_test", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _stub_logger(bindir):
    logger = bindir / "logger"
    logger.write_text(LOGGER_STUB)
    logger.chmod(0o755)


class Rig:
    """A screen file under tmp_path, a stub logger on PATH, recorded lines."""

    def __init__(self, tmp_path):
        self.dir = tmp_path
        self.screen = tmp_path / "screen"
        self.log = tmp_path / "logger.log"
        self.bindir = tmp_path / "stub-bin"
        self.bindir.mkdir()
        _stub_logger(self.bindir)

    def env(self, **extra):
        e = dict(os.environ)
        e["PATH"] = str(self.bindir) + os.pathsep + e.get("PATH", "")
        e["TAOS_SCREEN_FILE"] = str(self.screen)
        e["TAOS_TEST_LOGGER_LOG"] = str(self.log)
        for key, val in extra.items():
            if val is None:
                e.pop(key, None)
            else:
                e[key] = str(val)
        return e

    def run(self, *args, **extra):
        return subprocess.run(
            [str(SCRIPT), *args], env=self.env(**extra),
            capture_output=True, text=True, timeout=60)

    def lines(self):
        if not self.log.exists():
            return []
        return self.log.read_text().splitlines()


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


@needs_no_root
def test_each_value_is_written(rig):
    for value in VALUES:
        r = rig.run(value)
        assert r.returncode == 0, r.stderr
        assert rig.screen.read_text() == value + "\n"
        assert stat.S_IMODE(rig.screen.stat().st_mode) == 0o644


@needs_no_root
def test_refusals_leave_the_old_bytes(rig):
    rig.run("native")
    old = rig.screen.read_bytes()
    cases = [
        (),
        ("kiosk", "native"),
        ("bogus",),
        ("",),
        ("native; reboot",),
        ("kiosk\n",),
    ]
    for args in cases:
        r = rig.run(*args)
        assert r.returncode == 2, (args, r.returncode, r.stderr)
        assert r.stderr.strip(), args
        assert rig.screen.read_bytes() == old, args
    assert not list(rig.dir.glob("screen.tmp.*"))


@needs_no_root
def test_refusal_does_not_create_the_file(rig):
    assert not rig.screen.exists()
    r = rig.run("bogus")
    assert r.returncode == 2
    assert not rig.screen.exists()
    assert not rig.log.exists()


@needs_no_root
def test_twenty_parallel_calls_leave_one_whole_word(rig):
    procs = [
        subprocess.Popen(
            [str(SCRIPT), VALUES[i % len(VALUES)]], env=rig.env(),
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        for i in range(20)
    ]
    rcs = [p.wait(timeout=60) for p in procs]
    bad = [(i, p.stderr.read()) for i, p in enumerate(procs) if p.returncode != 0]
    assert not bad, bad
    content = rig.screen.read_text()
    assert content in [v + "\n" for v in VALUES], repr(content)
    assert len(rig.lines()) == 20
    assert not list(rig.dir.glob("screen.tmp.*"))


@needs_no_root
def test_log_line_names_value_and_caller(rig):
    rig.run("kiosk", SUDO_UID="4321")
    lines = rig.lines()
    assert len(lines) == 1
    assert "-t taos-screen" in lines[0]
    assert "value=kiosk" in lines[0]
    assert "caller=4321" in lines[0]

    rig.run("native", SUDO_UID=None, PKEXEC_UID=None)
    lines = rig.lines()
    assert len(lines) == 2
    assert "value=native" in lines[1]
    assert "caller=%d" % os.getuid() in lines[1]

    rig.run("status", SUDO_UID=None, PKEXEC_UID="5555")
    lines = rig.lines()
    assert len(lines) == 3
    assert "value=status" in lines[2]
    assert "caller=5555" in lines[2]


def test_path_function_root_wins(monkeypatch):
    mod = _load()
    monkeypatch.setenv("TAOS_SCREEN_FILE", "/tmp/should-not-count")
    assert mod.screen_file(0) == FIXED
    assert mod.screen_file(1000) == "/tmp/should-not-count"
    monkeypatch.delenv("TAOS_SCREEN_FILE")
    assert mod.screen_file(1000) == FIXED
    assert mod.screen_file(0) == FIXED


def test_failing_rename_keeps_old_file_and_leaves_no_temp(tmp_path, monkeypatch):
    mod = _load()
    screen = tmp_path / "screen"
    screen.write_text("kiosk\n")
    bindir = tmp_path / "stub-bin"
    bindir.mkdir()
    _stub_logger(bindir)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("TAOS_TEST_LOGGER_LOG", str(tmp_path / "logger.log"))
    monkeypatch.setenv("TAOS_SCREEN_FILE", str(screen))
    # The hook counts for a non-root run; the module reads the euid at call time.
    monkeypatch.setattr(mod.os, "geteuid", lambda: 1000)

    def boom(src, dst):
        raise OSError(18, "Invalid cross-device link")

    monkeypatch.setattr(mod.os, "replace", boom)
    rc = mod.main(["kiosk"])
    assert rc != 0
    assert screen.read_text() == "kiosk\n"
    assert not list(tmp_path.glob("screen.tmp.*"))
