"""tsk-d3ujgq: taos-screen-set, the only writer of /var/lib/taos/screen."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parents[0] / "bin" / "taos-screen-set"

VALUES = ("kiosk", "native", "native-once", "status")
FIXED = "/var/lib/taos/screen"
LOGGER_STUB = '#!/bin/sh\nprintf "%s\\n" "$*" >> "$TAOS_TEST_LOGGER_LOG"\n'

# TAOS_SCREEN_FILE counts only when the program does not run as root, so the
# tests that run the script as a subprocess skip when pytest itself runs as
# root (the product rule). CI runs the suite as a normal user (ubuntu-latest,
# no container), so they run there. The module-level tests patch the euid and
# run everywhere.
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


def _run_under_fsize(rig, fsize, value):
    """Run the real script with RLIMIT_FSIZE=fsize, SIGXFSZ ignored."""
    code = "\n".join([
        "import resource, runpy, signal, sys",
        "signal.signal(signal.SIGXFSZ, signal.SIG_IGN)",
        "resource.setrlimit(resource.RLIMIT_FSIZE, (%d, %d))" % (fsize, fsize),
        "sys.argv = ['taos-screen-set', %r]" % value,
        "runpy.run_path(%r, run_name='__main__')" % str(SCRIPT),
    ])
    return subprocess.run([sys.executable, "-c", code], env=rig.env(),
                          capture_output=True, text=True, timeout=60)


def _module_env(tmp_path, monkeypatch):
    """Env for module-level main() calls: stub logger on PATH, screen file set."""
    screen = tmp_path / "screen"
    bindir = tmp_path / "stub-bin"
    bindir.mkdir(exist_ok=True)
    _stub_logger(bindir)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("TAOS_SCREEN_FILE", str(screen))
    monkeypatch.setenv("TAOS_TEST_LOGGER_LOG", str(tmp_path / "logger.log"))
    return screen


# ---- the card's own tests ------------------------------------------------------------------------------------------------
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
    assert not list(rig.dir.glob("screen.tmp*"))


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
    assert not list(rig.dir.glob("screen.tmp*"))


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
    screen = _module_env(tmp_path, monkeypatch)
    screen.write_text("kiosk\n")
    monkeypatch.setattr(mod.os, "geteuid", lambda: 1000)

    def boom(src, dst):
        raise OSError(18, "Invalid cross-device link")

    monkeypatch.setattr(mod.os, "replace", boom)
    rc = mod.main(["kiosk"])
    assert rc != 0
    assert screen.read_text() == "kiosk\n"
    assert not list(tmp_path.glob("screen.tmp*"))


# ---- the lead's three measured faults, red against 1281d42f ----------------------------------------------------------------
@needs_no_root
def test_short_write_is_not_half_a_word(rig):
    rig.run("native")
    old = rig.screen.read_bytes()
    r = _run_under_fsize(rig, 3, "native-once")
    assert r.returncode != 0, "short write exited 0 with a half word"
    assert rig.screen.read_bytes() == old
    assert not list(rig.dir.glob("screen.tmp*"))


@needs_no_root
def test_no_room_leaves_no_temp(rig):
    rig.run("native")
    old = rig.screen.read_bytes()
    r = _run_under_fsize(rig, 0, "kiosk")
    assert r.returncode != 0
    assert rig.screen.read_bytes() == old
    assert not list(rig.dir.glob("screen.tmp*"))


def test_fsync_failure_leaves_no_temp(tmp_path, monkeypatch):
    mod = _load()
    screen = _module_env(tmp_path, monkeypatch)
    screen.write_text("kiosk\n")
    monkeypatch.setattr(mod.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(mod.os, "fsync",
                        lambda fd: (_ for _ in ()).throw(OSError(5, "Input/output error")))
    rc = mod.main(["native"])
    assert rc != 0
    assert screen.read_text() == "kiosk\n"
    assert not list(tmp_path.glob("screen.tmp*"))


@needs_no_root
def test_leftover_temp_from_before_does_not_block(rig):
    (rig.dir / "screen.tmp").write_text("stale\n")
    r = rig.run("kiosk")
    assert r.returncode == 0, r.stderr
    assert rig.screen.read_text() == "kiosk\n"
    assert not (rig.dir / "screen.tmp").exists()


@needs_no_root
def test_lock_file_is_mode_0600_even_when_it_existed(rig):
    lock = rig.dir / "screen.lock"
    lock.write_text("")
    lock.chmod(0o644)
    r = rig.run("kiosk")
    assert r.returncode == 0, r.stderr
    assert stat.S_IMODE(lock.stat().st_mode) == 0o600
    lock.unlink()
    r = rig.run("native")
    assert r.returncode == 0
    assert stat.S_IMODE(lock.stat().st_mode) == 0o600


@needs_no_root
def test_lock_held_by_another_process_exits_1_quickly(rig):
    rig.run("native")
    old = rig.screen.read_bytes()
    lock = rig.dir / "screen.lock"
    holder = subprocess.Popen([sys.executable, "-c",
        "import fcntl, os, time\n"
        "fd = os.open(%r, os.O_RDONLY)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX)\n"
        "print('held', flush=True)\n"
        "time.sleep(30)\n" % str(lock)], stdout=subprocess.PIPE, text=True)
    assert holder.stdout.readline() == "held\n"
    t0 = time.monotonic()
    try:
        r = subprocess.run([str(SCRIPT), "kiosk"], env=rig.env(),
                           capture_output=True, text=True, timeout=8)
    except subprocess.TimeoutExpired:
        holder.terminate()
        holder.wait()
        pytest.fail("the helper blocked forever on a lock held by another process")
    elapsed = time.monotonic() - t0
    holder.terminate()
    holder.wait()
    assert r.returncode == 1, r.stderr
    assert elapsed < 6, elapsed
    assert rig.screen.read_bytes() == old


def test_folder_fsync_failure_reports_value_in_place(tmp_path, monkeypatch, capsys):
    mod = _load()
    screen = _module_env(tmp_path, monkeypatch)
    screen.write_text("kiosk\n")
    monkeypatch.setattr(mod.os, "geteuid", lambda: 1000)
    real_fsync = os.fsync
    calls = {"n": 0}

    def flaky(fd):
        calls["n"] += 1
        if calls["n"] == 1:
            return real_fsync(fd)
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(mod.os, "fsync", flaky)
    rc = mod.main(["native"])
    err = capsys.readouterr().err
    assert rc == 1
    assert screen.read_text() == "native\n", "the new value must be in place"
    assert "in place" in err, err
    lines = (tmp_path / "logger.log").read_text().splitlines()
    assert len(lines) == 1, lines
    assert "value=native" in lines[0]


@needs_no_root
def test_hanging_logger_does_not_hold_the_helper(rig):
    hang = rig.bindir / "logger"
    # exec so the stuck logger is ONE process, like a real stuck logger: the
    # helper's timeout must kill it and return. A stub that forks a child
    # holding the pipes would keep the wait alive past the kill.
    hang.write_text("#!/bin/sh\nexec sleep 12\n")
    hang.chmod(0o755)
    t0 = time.monotonic()
    r = rig.run("kiosk")
    elapsed = time.monotonic() - t0
    assert r.returncode == 0, r.stderr
    assert elapsed < 10, "a stuck logger held the helper for %.1f s" % elapsed
    assert rig.screen.read_text() == "kiosk\n"
