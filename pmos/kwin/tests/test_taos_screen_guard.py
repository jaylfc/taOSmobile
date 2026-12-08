import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parents[0] / "bin" / "taos-screen-guard"
UNIT = HERE.parents[0] / "systemd" / "taos-screen-guard.service"


def _load(env=None):
    env = env or {}
    old = {}
    for k, v in env.items():
        old[k] = os.environ.get(k)
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = str(v)
    try:
        # ensure a clean module name per load
        name = "taos_screen_guard_%s" % abs(hash((tuple(sorted(env.items())), time.time())))
        loader = importlib.machinery.SourceFileLoader(name, str(SCRIPT))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class FakeClock:
    def __init__(self, start=1000.0):
        self.now = float(start)
        self.sleep_calls = []

    def monotonic(self):
        return self.now

    def sleep(self, secs):
        self.sleep_calls.append(secs)
        self.now += float(secs)


def _run_daemon(mod, clock, max_ticks=200):
    # patch time
    mod.time.monotonic = clock.monotonic
    mod.time.sleep = clock.sleep
    ticks = {"n": 0}
    real_sleep = clock.sleep

    def sleep_then_maybe_stop(secs):
        real_sleep(secs)
        ticks["n"] += 1
        if ticks["n"] >= max_ticks:
            raise SystemExit(0)

    mod.time.sleep = sleep_then_maybe_stop
    with pytest.raises(SystemExit):
        mod.daemon()


def _base_env(tmp_path):
    return {
        "XDG_RUNTIME_DIR": str(tmp_path),
        "TAOS_SCREEN_GUARD_LOCKED_IDLE": "30",
        "TAOS_SCREEN_GUARD_UNLOCKED_IDLE": "60",
        "TAOS_SCREEN_GUARD_CAP": "300",
        "TAOS_SCREEN_GUARD_RETRY_DELAY": "0",
        "TAOS_SCREEN_GUARD_MAX_RETRIES": "3",
        "TAOS_SCREEN_GUARD_TICK": "1",
        "TAOS_SCREEN_GUARD_UNLOCKED_CAP": "1",
        "TAOS_SCREEN_GUARD_UDC_CLASS": str(tmp_path / "udc"),
    }


def test_module_loads():
    mod = _load()
    assert mod is not None


def test_retry_and_logs(monkeypatch, tmp_path, capsys):
    mod = _load(_base_env(tmp_path))
    mod.PANEL_ON = True
    calls = {"n": 0}

    def fake_run(argv, **kw):
        calls["n"] += 1
        return subprocess.CompletedProcess(argv, 1, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    rc = mod.turn_off()
    err = capsys.readouterr().err
    assert rc != 0
    assert calls["n"] == 3
    assert "failed" in err.lower()
    assert "attempt" in err.lower()


def test_no_retry_on_success(monkeypatch, tmp_path):
    mod = _load(_base_env(tmp_path))
    mod.PANEL_ON = True
    calls = {"n": 0}

    def fake_run(argv, **kw):
        calls["n"] += 1
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    rc = mod.turn_off()
    assert rc == 0
    assert calls["n"] == 1


def test_resume_turns_on(monkeypatch, tmp_path):
    mod = _load(_base_env(tmp_path))
    mod.PANEL_ON = False
    calls = []

    def fake_run(argv, **kw):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    rc = mod.turn_on()
    assert rc == 0
    assert any("--dpms" in c and "on" in c for c in calls)


def test_udc_inhibitor(monkeypatch, tmp_path):
    mod = _load(_base_env(tmp_path))
    udc = tmp_path / "udc" / "u1"
    udc.mkdir(parents=True)
    (udc / "state").write_text("configured\n")
    mod.UDC_CLASS = str(tmp_path / "udc")
    mod._INHIBITOR_ACTIVE = False
    mod._INHIBITOR_PROC = None
    started = []

    class P:
        def __init__(self, argv, **kw):
            self.argv = argv
            started.append(list(argv))
        def poll(self):
            return None
        def terminate(self):
            pass
        def wait(self, timeout=None):
            return 0
        def kill(self):
            pass

    monkeypatch.setattr(mod.subprocess, "Popen", P)
    mod.update_inhibitor()
    assert mod._INHIBITOR_ACTIVE is True
    assert started
    # sleep inhibitor only
    assert "--what=sleep" in started[0]
    assert "shutdown" not in " ".join(started[0])
    assert "idle" not in started[0]

    (udc / "state").write_text("not configured\n")
    mod.update_inhibitor()
    assert mod._INHIBITOR_ACTIVE is False


def test_locked_30s_one_off_unlocked_30s_none_60s_one(monkeypatch, tmp_path):
    # locked 30s -> exactly one off
    env = _base_env(tmp_path)
    mod = _load(env)
    clock = FakeClock(1000.0)
    offs = []
    ons = []

    def fake_run(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"]:
            # locked
            return subprocess.CompletedProcess(argv, 0, "b true\n", "")
        if cmd[:2] == [mod.KSCREEN_DOCTOR, "--dpms"]:
            if "off" in cmd:
                offs.append(clock.monotonic())
            if "on" in cmd:
                ons.append(clock.monotonic())
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod.subprocess, "Popen", lambda *a, **k: None)
    # no swayidle
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: type("P", (), {"poll": lambda self: None, "terminate": lambda self: None, "wait": lambda self, timeout=None: 0, "kill": lambda self: None})())
    # prevent input file from existing side effects
    inp = getattr(mod, 'INPUT_FILE', getattr(mod, '_lastinput_file', None))
    if inp:
        try:
            os.remove(inp)
        except OSError:
            pass
    _run_daemon(mod, clock, max_ticks=80)
    assert len(offs) == 1

    # unlocked 30s -> none (idle is 60 unlocked)
    env = _base_env(tmp_path)
    mod = _load(env)
    clock = FakeClock(1000.0)
    offs = []

    def fake_run2(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"]:
            return subprocess.CompletedProcess(argv, 0, "b false\n", "")
        if cmd[:2] == [mod.KSCREEN_DOCTOR, "--dpms"]:
            if "off" in cmd:
                offs.append(clock.monotonic())
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run2)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: type("P", (), {"poll": lambda self: None, "terminate": lambda self: None, "wait": lambda self, timeout=None: 0, "kill": lambda self: None})())
    inp = getattr(mod, 'INPUT_FILE', getattr(mod, '_lastinput_file', None))
    if inp:
        try:
            os.remove(inp)
        except OSError:
            pass
    _run_daemon(mod, clock, max_ticks=35)  # 35 ticks * 1s = 35s
    assert len(offs) == 0

    # unlocked 60s -> one off
    env = _base_env(tmp_path)
    mod = _load(env)
    clock = FakeClock(1000.0)
    offs = []

    def fake_run3(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"]:
            return subprocess.CompletedProcess(argv, 0, "b false\n", "")
        if cmd[:2] == [mod.KSCREEN_DOCTOR, "--dpms"]:
            if "off" in cmd:
                offs.append(clock.monotonic())
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run3)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: type("P", (), {"poll": lambda self: None, "terminate": lambda self: None, "wait": lambda self, timeout=None: 0, "kill": lambda self: None})())
    inp = getattr(mod, 'INPUT_FILE', getattr(mod, '_lastinput_file', None))
    if inp:
        try:
            os.remove(inp)
        except OSError:
            pass
    _run_daemon(mod, clock, max_ticks=90)
    assert len(offs) == 1


def test_second_off_after_resume(monkeypatch, tmp_path):
    env = _base_env(tmp_path)
    env["TAOS_SCREEN_GUARD_LOCKED_IDLE"] = "30"
    mod = _load(env)
    clock = FakeClock(1000.0)
    offs = []

    def fake_run(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"]:
            return subprocess.CompletedProcess(argv, 0, "b true\n", "")
        if cmd[:2] == [mod.KSCREEN_DOCTOR, "--dpms"]:
            if "off" in cmd:
                offs.append(clock.monotonic())
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: type("P", (), {"poll": lambda self: None, "terminate": lambda self: None, "wait": lambda self, timeout=None: 0, "kill": lambda self: None})())
    inp = getattr(mod, 'INPUT_FILE', getattr(mod, '_lastinput_file', None))
    if inp:
        try:
            os.remove(inp)
        except OSError:
            pass

    ticks = {"n": 0}
    real_sleep = clock.sleep

    def sleep_step(secs):
        real_sleep(secs)
        ticks["n"] += 1
        # after first off happens, simulate resume input event
        if len(offs) == 1 and ticks["n"] == 40:
            # write input stamp as --input would
            inp = getattr(mod, 'INPUT_FILE', getattr(mod, '_lastinput_file', None))
            with open(inp, "w") as f:
                f.write(str(clock.monotonic()))
        if ticks["n"] >= 120:
            raise SystemExit(0)

    mod.time.monotonic = clock.monotonic
    mod.time.sleep = sleep_step
    with pytest.raises(SystemExit):
        mod.daemon()

    assert len(offs) >= 2, "expected a second off after resume + idle, got %r" % (offs,)


def test_cap_with_inhibitor_held_and_control(monkeypatch, tmp_path):
    # lock screen: cap fires even while inhibitor held (no input arrives)
    env = _base_env(tmp_path)
    env["TAOS_SCREEN_GUARD_LOCKED_IDLE"] = "30"
    env["TAOS_SCREEN_GUARD_CAP"] = "45"
    mod = _load(env)
    clock = FakeClock(1000.0)
    offs = []
    inhibit_starts = []

    class P:
        def __init__(self, argv, **kw):
            self.argv = list(argv)
            inhibit_starts.append(self.argv)
        def poll(self):
            return None
        def terminate(self):
            pass
        def wait(self, timeout=None):
            return 0
        def kill(self):
            pass

    def fake_run(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"]:
            return subprocess.CompletedProcess(argv, 0, "b true\n", "")
        if cmd[:2] == [mod.KSCREEN_DOCTOR, "--dpms"]:
            if "off" in cmd:
                offs.append(clock.monotonic())
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    # make udc configured so inhibitor is held
    udc = tmp_path / "udc" / "u1"
    udc.mkdir(parents=True)
    (udc / "state").write_text("configured\n")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod.subprocess, "Popen", P)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: type("P", (), {"poll": lambda self: None, "terminate": lambda self: None, "wait": lambda self, timeout=None: 0, "kill": lambda self: None})())
    inp = getattr(mod, 'INPUT_FILE', getattr(mod, '_lastinput_file', None))
    if inp:
        try:
            os.remove(inp)
        except OSError:
            pass
    _run_daemon(mod, clock, max_ticks=70)

    assert inhibit_starts, "expected inhibitor to be held"
    # inhibitor must be --what=sleep only
    argv0 = inhibit_starts[0]
    assert "--what=sleep" in argv0
    assert "shutdown" not in " ".join(argv0)
    assert "idle" not in " ".join(argv0)
    # cap/off must have happened despite inhibitor
    assert len(offs) >= 1

    # control: with input arriving (unlocked, no inhibitor), cap anchor resets on input so no premature cap
    env = _base_env(tmp_path)
    env["TAOS_SCREEN_GUARD_LOCKED_IDLE"] = "120"
    env["TAOS_SCREEN_GUARD_UNLOCKED_IDLE"] = "120"
    env["TAOS_SCREEN_GUARD_CAP"] = "45"
    env["TAOS_SCREEN_GUARD_UNLOCKED_CAP"] = "1"
    mod = _load(env)
    clock = FakeClock(1000.0)
    offs = []

    def fake_run2(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"]:
            return subprocess.CompletedProcess(argv, 0, "b false\n", "")
        if cmd[:2] == [mod.KSCREEN_DOCTOR, "--dpms"]:
            if "off" in cmd:
                offs.append(clock.monotonic())
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run2)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: type("P", (), {"poll": lambda self: None, "terminate": lambda self: None, "wait": lambda self, timeout=None: 0, "kill": lambda self: None})())
    inp = getattr(mod, 'INPUT_FILE', getattr(mod, '_lastinput_file', None))
    if inp:
        try:
            os.remove(inp)
        except OSError:
            pass

    ticks = {"n": 0}
    def sleep_step2(secs):
        clock.sleep(secs)
        ticks["n"] += 1
        # provide input every 10s so cap anchor resets
        if ticks["n"] % 10 == 0:
            inp = getattr(mod, 'INPUT_FILE', getattr(mod, '_lastinput_file', None))
            with open(inp, "w") as f:
                f.write(str(clock.monotonic()))
        if ticks["n"] >= 80:
            raise SystemExit(0)

    mod.time.monotonic = clock.monotonic
    mod.time.sleep = sleep_step2
    with pytest.raises(SystemExit):
        mod.daemon()
    # with continuous input and unlocked cap enabled, cap can still fire by design? 
    # The review states: "measured from when the lock became active or the panel was last turned on, whichever is later" and
    # "unlocked ... cap can fire during continuous use while an inhibitor is held. That is accepted for bring-up."
    # But this control has no inhibitor and input DOES arrive; input resets CAP_ANCHOR in our impl.
    # That means no cap fire. This is the control.
    assert len(offs) == 0


def test_usb_inhibitor_sleep_only_and_panel_off_while_held(monkeypatch, tmp_path):
    env = _base_env(tmp_path)
    env["TAOS_SCREEN_GUARD_LOCKED_IDLE"] = "10"
    env["TAOS_SCREEN_GUARD_CAP"] = "300"
    mod = _load(env)
    clock = FakeClock(1000.0)
    offs = []
    inhibit_starts = []

    class P:
        def __init__(self, argv, **kw):
            self.argv = list(argv)
            inhibit_starts.append(self.argv)
        def poll(self):
            return None
        def terminate(self):
            pass
        def wait(self, timeout=None):
            return 0
        def kill(self):
            pass

    def fake_run(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"]:
            return subprocess.CompletedProcess(argv, 0, "b true\n", "")
        if cmd[:2] == [mod.KSCREEN_DOCTOR, "--dpms"]:
            if "off" in cmd:
                offs.append(clock.monotonic())
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    udc = tmp_path / "udc" / "u1"
    udc.mkdir(parents=True)
    (udc / "state").write_text("configured\n")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod.subprocess, "Popen", P)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: type("P", (), {"poll": lambda self: None, "terminate": lambda self: None, "wait": lambda self, timeout=None: 0, "kill": lambda self: None})())
    inp = getattr(mod, 'INPUT_FILE', getattr(mod, '_lastinput_file', None))
    if inp:
        try:
            os.remove(inp)
        except OSError:
            pass

    ticks = {"n": 0}
    def sleep_step(secs):
        clock.sleep(secs)
        ticks["n"] += 1
        # after first off, simulate resume input; daemon must see it and allow second off
        if len(offs) == 1 and ticks["n"] == 20:
            inp = getattr(mod, 'INPUT_FILE', getattr(mod, '_lastinput_file', None))
            with open(inp, "w") as f:
                f.write(str(clock.monotonic()))
        if ticks["n"] >= 60:
            raise SystemExit(0)

    mod.time.monotonic = clock.monotonic
    mod.time.sleep = sleep_step
    with pytest.raises(SystemExit):
        mod.daemon()

    assert inhibit_starts
    argv0 = inhibit_starts[0]
    # must be sleep inhibitor only
    assert "--what=sleep" in argv0
    assert "shutdown" not in " ".join(argv0)
    assert "idle" not in " ".join(argv0)
    # panel still turned off while inhibitor is held
    assert len(offs) >= 1
    assert mod._INHIBITOR_ACTIVE is True
    # and a resume/input reaches the daemon so a second off can happen later
    assert len(offs) >= 2


def test_turn_on_failure_logged(monkeypatch, tmp_path, capsys):
    mod = _load(_base_env(tmp_path))
    mod.PANEL_ON = False
    def fake_run(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, "", "boom")
    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    mod.turn_on()
    err = capsys.readouterr().err
    assert "failed" in err.lower()


def test_main_unknown_arg_exits_2(tmp_path):
    env = _base_env(tmp_path)
    # run in subprocess so old code that wrongly enters daemon does not hang test
    r = subprocess.run([sys.executable, str(SCRIPT), "--bogus"],
                       capture_output=True, text=True, timeout=5, env={**os.environ, **env})
    assert r.returncode == 2


def test_main_only_known_args(tmp_path):
    mod = _load(_base_env(tmp_path))
    # --input should not start daemon; just record
    rc = mod.main(["--input"])
    assert rc == 0
    inp = getattr(mod, 'INPUT_FILE', getattr(mod, '_lastinput_file', None))
    assert inp and Path(inp).exists()


def test_unit_file():
    text = UNIT.read_text()
    assert "Restart=always" in text
    assert "RestartSec=2" in text
    assert "PartOf=graphical-session.target" in text
    assert "WantedBy=graphical-session.target" in text
