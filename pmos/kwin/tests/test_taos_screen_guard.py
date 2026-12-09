import importlib.machinery
import importlib.util
import os
import subprocess
import sys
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


def _nil_proc():
    return type("P", (), {"poll": lambda self: None, "terminate": lambda self: None,
                          "wait": lambda self, timeout=None: 0, "kill": lambda self: None})()


def _dpms_on(tmp_path):
    dpms = tmp_path / "drm" / "card0" / "dpms"
    dpms.parent.mkdir(parents=True, exist_ok=True)
    dpms.write_text("On\n")
    return dpms


def _clear_input(mod):
    try:
        os.remove(mod.INPUT_FILE)
    except OSError:
        pass


def _run_daemon(mod, clock, monkeypatch, max_ticks=200, on_tick=None):
    monkeypatch.setattr(mod, "_monotonic", clock.monotonic)
    ticks = {"n": 0}
    real_sleep = clock.sleep

    def step(secs):
        real_sleep(secs)
        ticks["n"] += 1
        if on_tick is not None:
            on_tick(mod, clock, ticks)
        if ticks["n"] >= max_ticks:
            raise SystemExit(0)

    monkeypatch.setattr(mod, "_sleep", step)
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
        "TAOS_SCREEN_GUARD_DRM_DPMS_GLOB": str(tmp_path / "drm" / "*" / "dpms"),
    }


def test_module_loads():
    mod = _load()
    assert mod is not None


def test_retry_and_logs(monkeypatch, tmp_path, capsys):
    mod = _load(_base_env(tmp_path))
    _dpms_on(tmp_path)
    calls = {"n": 0}

    def fake_run(argv, **kw):
        calls["n"] += 1
        return subprocess.CompletedProcess(argv, 1, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod, "_sleep", lambda s: None)
    rc = mod.turn_off()
    err = capsys.readouterr().err
    assert rc != 0
    assert calls["n"] == 3
    assert "failed" in err.lower()
    assert "attempt" in err.lower()


def test_no_retry_on_success(monkeypatch, tmp_path):
    mod = _load(_base_env(tmp_path))
    _dpms_on(tmp_path)
    calls = {"n": 0}

    def fake_run(argv, **kw):
        calls["n"] += 1
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod, "_sleep", lambda s: None)
    rc = mod.turn_off()
    assert rc == 0
    assert calls["n"] == 1


def test_turn_off_already_off_no_calls(monkeypatch, tmp_path):
    mod = _load(_base_env(tmp_path))
    dpms = tmp_path / "drm" / "card0" / "dpms"
    dpms.parent.mkdir(parents=True, exist_ok=True)
    dpms.write_text("Off\n")
    calls = {"n": 0}

    def fake_run(argv, **kw):
        calls["n"] += 1
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    rc = mod.turn_off()
    assert rc == 0
    assert calls["n"] == 0


def test_turn_off_stub_failing_three_calls_returns_1(monkeypatch, tmp_path, capsys):
    mod = _load(_base_env(tmp_path))
    _dpms_on(tmp_path)
    calls = {"n": 0}

    def fake_run(argv, **kw):
        calls["n"] += 1
        return subprocess.CompletedProcess(argv, 1, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod, "_sleep", lambda s: None)
    rc = mod.turn_off()
    err = capsys.readouterr().err
    assert rc == 1
    assert calls["n"] == 3
    assert err.lower().count("failed") >= 3


def test_turn_on_returns_stub_rc(monkeypatch, tmp_path, capsys):
    mod = _load(_base_env(tmp_path))

    def fake_run(argv, **kw):
        return subprocess.CompletedProcess(argv, 3, "", "boom")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    rc = mod.turn_on()
    err = capsys.readouterr().err
    assert rc == 3
    assert "failed" in err.lower()

    def ok_run(argv, **kw):
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", ok_run)
    assert mod.turn_on() == 0


def test_resume_turns_on(monkeypatch, tmp_path):
    mod = _load(_base_env(tmp_path))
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
    assert "idle" not in " ".join(started[0])

    (udc / "state").write_text("not configured\n")
    mod.update_inhibitor()
    assert mod._INHIBITOR_ACTIVE is False


def test_cap_unlocked_continuous_use(monkeypatch, tmp_path):
    # no swayidle events: no off between t=0 and t=299; one off at t>=300 (cap)
    mod = _load(_base_env(tmp_path))
    _dpms_on(tmp_path)
    clock = FakeClock(0.0)
    offs = []

    def fake_run(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"]:
            return subprocess.CompletedProcess(argv, 0, "b false\n", "")
        if cmd[:2] == [mod.KSCREEN_DOCTOR, "--dpms"]:
            if "off" in cmd:
                offs.append(clock.monotonic())
                dpms.write_text("Off\n")
            if "on" in cmd:
                dpms.write_text("On\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    dpms = tmp_path / "drm" / "card0" / "dpms"
    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: _nil_proc())
    _clear_input(mod)
    _run_daemon(mod, clock, monkeypatch, max_ticks=320)
    assert len(offs) == 1, offs
    assert offs[0] >= 300
    assert all(o >= 300 for o in offs)


def test_second_off_after_kwin_wake(monkeypatch, tmp_path):
    # after the cap-off the stub flips dpms back to On (KWin wake): a second
    # off happens 300 s after that wake
    mod = _load(_base_env(tmp_path))
    _dpms_on(tmp_path)
    clock = FakeClock(0.0)
    offs = []
    wake = {"t": None}
    dpms = tmp_path / "drm" / "card0" / "dpms"

    def fake_run(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"]:
            return subprocess.CompletedProcess(argv, 0, "b false\n", "")
        if cmd[:2] == [mod.KSCREEN_DOCTOR, "--dpms"]:
            if "off" in cmd:
                offs.append(clock.monotonic())
                dpms.write_text("Off\n")
            if "on" in cmd:
                dpms.write_text("On\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def on_tick(mod, clock, ticks):
        if len(offs) == 1 and wake["t"] is None:
            dpms.write_text("On\n")
            wake["t"] = clock.monotonic()

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: _nil_proc())
    _clear_input(mod)
    _run_daemon(mod, clock, monkeypatch, max_ticks=700, on_tick=on_tick)
    assert len(offs) == 2, offs
    assert wake["t"] is not None
    assert offs[1] == wake["t"] + 300, (offs, wake)


def test_cap_locked_after_lock_activation_and_unlocked_cap_off_control(monkeypatch, tmp_path):
    # locked, panel on, inhibitor held, no input: off at 300 s after lock
    # activation
    env = _base_env(tmp_path)
    mod = _load(env)
    _dpms_on(tmp_path)
    udc = tmp_path / "udc" / "u1"
    udc.mkdir(parents=True)
    (udc / "state").write_text("configured\n")
    mod.UDC_CLASS = str(tmp_path / "udc")
    clock = FakeClock(0.0)
    offs = []
    inhibit_starts = []
    dpms = tmp_path / "drm" / "card0" / "dpms"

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
                dpms.write_text("Off\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod.subprocess, "Popen", P)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: _nil_proc())
    _clear_input(mod)
    _run_daemon(mod, clock, monkeypatch, max_ticks=320)
    assert inhibit_starts
    assert "--what=sleep" in inhibit_starts[0]
    assert "shutdown" not in " ".join(inhibit_starts[0])
    assert "idle" not in " ".join(inhibit_starts[0])
    assert len(offs) == 1, offs
    assert offs[0] == 300, offs

    # control: unlocked with cap disabled: no off
    env = _base_env(tmp_path)
    env["TAOS_SCREEN_GUARD_UNLOCKED_CAP"] = "0"
    mod = _load(env)
    _dpms_on(tmp_path)
    clock = FakeClock(0.0)
    offs = []
    dpms = tmp_path / "drm" / "card0" / "dpms"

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
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: _nil_proc())
    _clear_input(mod)
    _run_daemon(mod, clock, monkeypatch, max_ticks=400)
    assert len(offs) == 0, offs


def test_dash_input_reanchors_cap(monkeypatch, tmp_path):
    # main(["--input"]) re-anchors: cap off lands at t=400, not 300
    mod = _load(_base_env(tmp_path))
    _dpms_on(tmp_path)
    clock = FakeClock(0.0)
    offs = []
    input_written = {"t": None}
    dpms = tmp_path / "drm" / "card0" / "dpms"

    def fake_run(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"]:
            return subprocess.CompletedProcess(argv, 0, "b false\n", "")
        if cmd[:2] == [mod.KSCREEN_DOCTOR, "--dpms"]:
            if "off" in cmd:
                offs.append(clock.monotonic())
                dpms.write_text("Off\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def on_tick(mod, clock, ticks):
        if ticks["n"] == 100:
            input_written["t"] = clock.monotonic()
            assert mod.main(["--input"]) == 0

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: _nil_proc())
    _clear_input(mod)
    _run_daemon(mod, clock, monkeypatch, max_ticks=420, on_tick=on_tick)
    assert input_written["t"] == 100
    assert len(offs) == 1, offs
    assert offs[0] == 400, offs


def test_usb_inhibitor_sleep_only_and_panel_off_while_held(monkeypatch, tmp_path):
    env = _base_env(tmp_path)
    env["TAOS_SCREEN_GUARD_LOCKED_IDLE"] = "10"
    env["TAOS_SCREEN_GUARD_CAP"] = "300"
    mod = _load(env)
    _dpms_on(tmp_path)
    udc = tmp_path / "udc" / "u1"
    udc.mkdir(parents=True)
    (udc / "state").write_text("configured\n")
    mod.UDC_CLASS = str(tmp_path / "udc")
    clock = FakeClock(0.0)
    offs = []
    inhibit_starts = []
    dpms = tmp_path / "drm" / "card0" / "dpms"
    woke = {"done": False}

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
                dpms.write_text("Off\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def on_tick(mod, clock, ticks):
        if len(offs) == 1 and not woke["done"]:
            woke["done"] = True
            # KWin wake: panel Off->On, plus a resume/input stamp
            dpms.write_text("On\n")
            with open(mod.INPUT_FILE, "w") as f:
                f.write(str(clock.monotonic()))
        if ticks["n"] >= 700:
            raise SystemExit(0)

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod.subprocess, "Popen", P)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: _nil_proc())
    _clear_input(mod)
    _run_daemon(mod, clock, monkeypatch, max_ticks=700, on_tick=on_tick)

    assert inhibit_starts
    argv0 = inhibit_starts[0]
    assert "--what=sleep" in argv0
    assert "shutdown" not in " ".join(argv0)
    assert "idle" not in " ".join(argv0)
    # panel still turned off while the inhibitor is held
    assert len(offs) >= 2, offs
    assert mod._INHIBITOR_ACTIVE is True


def test_time_monotonic_is_the_builtin():
    # daemon tests patch module attributes via monkeypatch only; the real
    # time.monotonic is never touched
    assert time.monotonic is __import__("time").monotonic


def test_main_unknown_arg_exits_2(tmp_path):
    env = _base_env(tmp_path)
    # run in subprocess so old code that wrongly enters daemon does not hang test
    r = subprocess.run([sys.executable, str(SCRIPT), "--bogus"],
                       capture_output=True, text=True, timeout=5, env={**os.environ, **env})
    assert r.returncode == 2


def test_main_only_known_args(tmp_path):
    env = _base_env(tmp_path)
    # --input should not start the daemon; just record the stamp
    mod = _load(env)
    rc = mod.main(["--input"])
    assert rc == 0
    assert mod.INPUT_FILE and Path(mod.INPUT_FILE).exists()


def test_unit_file():
    text = UNIT.read_text()
    assert "Restart=always" in text
    assert "RestartSec=2" in text
    assert "PartOf=graphical-session.target" in text
    assert "WantedBy=graphical-session.target" in text
