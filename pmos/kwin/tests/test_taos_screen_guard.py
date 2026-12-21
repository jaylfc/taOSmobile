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

# Captured at import so the clock-preservation test (card item h) can prove the
# daemon tests never leave a fake clock installed on the real time module.
_REAL_MONOTONIC = time.monotonic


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
        name = f"taos_screen_guard_{abs(hash((tuple(sorted(env.items())), time.time())))}"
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


def _fake_swayidle():
    return type("P", (), {
        "poll": lambda self: None,
        "terminate": lambda self: None,
        "wait": lambda self, timeout=None: 0,
        "kill": lambda self: None,
    })()


def _inject_clock(monkeypatch, mod, monotonic_fn, sleep_fn):
    # Contract: the daemon reads its clock from the module globals
    # _monotonic/_sleep (bound at import), so tests never patch the real
    # time module. On the base daemon these globals do not exist yet, so
    # this assert is the fast, honest RED for every daemon test.
    assert hasattr(mod, "_monotonic") and hasattr(mod, "_sleep"), (
        "daemon must expose an injectable clock (_monotonic/_sleep)")
    # Card DESIGN item 4: tests replace the clock with pytest monkeypatch
    # only, so the real time module is never assigned and monkeypatch
    # restores the daemon's original bindings after each test.
    monkeypatch.setattr(mod, "_monotonic", monotonic_fn)
    monkeypatch.setattr(mod, "_sleep", sleep_fn)


def _run_daemon(monkeypatch, mod, clock, max_ticks=200):
    # Inject the clock through the module's own _monotonic/_sleep globals.
    # Never patch mod.time.* or time.time: the daemon must read those globals.
    real_sleep = clock.sleep
    ticks = {"n": 0}

    def sleep_then_maybe_stop(secs):
        real_sleep(secs)
        ticks["n"] += 1
        if ticks["n"] >= max_ticks:
            raise SystemExit(0)

    _inject_clock(monkeypatch, mod, clock.monotonic, sleep_then_maybe_stop)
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
        "TAOS_SCREEN_GUARD_DRM_DPMS_GLOB": str(tmp_path / "drm" / "*" / "dpms"),
    }


def _dpms(tmp_path):
    d = tmp_path / "drm" / "card0"
    d.mkdir(parents=True, exist_ok=True)
    f = d / "dpms"
    return f


def test_module_loads():
    mod = _load()
    assert mod is not None


def test_retry_and_logs(monkeypatch, tmp_path, capsys):
    mod = _load(_base_env(tmp_path))
    _dpms(tmp_path).write_text("On\n")
    calls = {"n": 0}

    def fake_run(argv, **kw):
        calls["n"] += argv[0] == mod.KSCREEN_DOCTOR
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
    _dpms(tmp_path).write_text("On\n")
    calls = {"n": 0}

    def fake_run(argv, **kw):
        calls["n"] += argv[0] == mod.KSCREEN_DOCTOR
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod, "_sleep", lambda s: None)
    rc = mod.turn_off()
    assert rc == 0
    assert calls["n"] == 1


def test_resume_turns_on(monkeypatch, tmp_path):
    mod = _load(_base_env(tmp_path))
    _dpms(tmp_path).write_text("Off\n")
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


# Blocker 2 (PR #66 local review): _INHIBITOR_ACTIVE must be set only after
# Popen succeeds. If the first Popen raises, the inhibitor is not active and
# the next tick retries; once a Popen succeeds, ACTIVE is set and no further
# Popen happens. RED on the old daemon: it set ACTIVE unconditionally, so the
# first raise left ACTIVE True and the retry never happened.
def test_inhibitor_active_only_after_popen_succeeds(monkeypatch, tmp_path):
    mod = _load(_base_env(tmp_path))
    udc = tmp_path / "udc" / "u1"
    udc.mkdir(parents=True)
    (udc / "state").write_text("configured\n")
    mod.UDC_CLASS = str(tmp_path / "udc")
    mod._INHIBITOR_ACTIVE = False
    mod._INHIBITOR_PROC = None

    class P:
        def __init__(self, argv, **kw):
            self.argv = list(argv)
        def poll(self): return None
        def terminate(self): pass
        def wait(self, timeout=None): return 0
        def kill(self): pass

    attempts = {"n": 0}

    def fake_popen(argv, **kw):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise OSError("spawn failed")
        return P(argv, **kw)

    monkeypatch.setattr(mod.subprocess, "Popen", fake_popen)

    # First call: Popen raises, so the inhibitor must NOT be marked active.
    mod.update_inhibitor()
    assert mod._INHIBITOR_ACTIVE is False, (
        "ACTIVE must stay False when Popen raises, so the next tick retries")
    assert mod._INHIBITOR_PROC is None

    # Second call: Popen succeeds, so ACTIVE is set and no further Popen.
    mod.update_inhibitor()
    assert mod._INHIBITOR_ACTIVE is True
    assert mod._INHIBITOR_PROC is not None
    assert attempts["n"] == 2

    # Third call: already active, so no further Popen.
    mod.update_inhibitor()
    assert attempts["n"] == 2, "no further Popen once the inhibitor is active"


# Item 3: a failed systemd-inhibit spawn is retried each tick, but the failure
# is logged at most once per 60 s (fake clock).
def test_inhibitor_failed_spawn_retried_rate_limited(monkeypatch, tmp_path, capsys):
    mod = _load(_base_env(tmp_path))
    udc = tmp_path / "udc" / "u1"
    udc.mkdir(parents=True)
    (udc / "state").write_text("configured\n")
    mod.UDC_CLASS = str(tmp_path / "udc")
    mod._INHIBITOR_ACTIVE = False
    mod._INHIBITOR_PROC = None
    mod._INHIBITOR_LOG_AT = 0.0

    t = {"now": 1000.0}
    monkeypatch.setattr(mod, "_monotonic", lambda: t["now"])

    attempts = {"n": 0}

    def fake_popen(argv, **kw):
        attempts["n"] += 1
        raise OSError("spawn failed")

    monkeypatch.setattr(mod.subprocess, "Popen", fake_popen)

    # Tick 1: spawn fails -> logged, not active, retried next tick
    mod.update_inhibitor()
    assert mod._INHIBITOR_ACTIVE is False
    assert mod._INHIBITOR_PROC is None
    assert attempts["n"] == 1
    err = capsys.readouterr().err
    assert "systemd-inhibit start failed" in err

    # Tick 2: 30s later (< 60s since last log) -> retried, not logged again
    t["now"] += 30
    capsys.readouterr()
    mod.update_inhibitor()
    assert mod._INHIBITOR_ACTIVE is False
    assert attempts["n"] == 2
    err = capsys.readouterr().err
    assert "systemd-inhibit start failed" not in err

    # Tick 3: 60s more (>= 60s since last log) -> retried, logged again
    t["now"] += 60
    capsys.readouterr()
    mod.update_inhibitor()
    assert mod._INHIBITOR_ACTIVE is False
    assert attempts["n"] == 3
    err = capsys.readouterr().err
    assert "systemd-inhibit start failed" in err


# --- Lane failures: base daemon bugs, RED on base, GREEN on the fix ---

# e1. turn_off() with dpms already Off calls kscreen-doctor zero times.
# RED on base: base tracks a PANEL_ON flag (defaults True) so it calls
# kscreen-doctor even when the panel is physically off.
def test_turn_off_already_off(monkeypatch, tmp_path):
    mod = _load(_base_env(tmp_path))
    _dpms(tmp_path).write_text("Off\n")
    calls = {"n": 0}

    def fake_run(argv, **kw):
        calls["n"] += 1
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    rc = mod.turn_off()
    assert rc == 0
    assert calls["n"] == 0, "kscreen-doctor should not be called when panel already off"


# e2. turn_off() retries three times when kscreen-doctor fails, via the
# injectable _sleep so the retry runs in fake time.
# RED on base: base sleeps with time.sleep (real) and has no _sleep to patch.
def test_turn_off_fails_three_times(monkeypatch, tmp_path, capsys):
    mod = _load(_base_env(tmp_path))
    _dpms(tmp_path).write_text("On\n")
    calls = {"n": 0}

    def fake_run(argv, **kw):
        calls["n"] += argv[0] == mod.KSCREEN_DOCTOR
        return subprocess.CompletedProcess(argv, 1, "", "fail")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod, "_sleep", lambda s: None)
    rc = mod.turn_off()
    err = capsys.readouterr().err
    assert rc == 1
    assert calls["n"] == 3, f"expected 3 calls, got {calls['n']!r}"
    assert err.count("failed") >= 3, f"expected 3 log lines, got {err!r}"


# e3. A locked phone is asked to lock again just before the panel goes off: the
# lock screen drops half-typed PIN digits then. Not when unlocked, and the panel
# goes off whatever the lock request does.
def _lock_calls(monkeypatch, tmp_path, active, lock_result):
    mod = _load(_base_env(tmp_path))
    _dpms(tmp_path).write_text("On\n")
    order = []

    def fake_run(argv, **kw):
        if argv[-1] == "GetActive":
            return subprocess.CompletedProcess(argv, 0, "b %s\n" % active, "")
        if argv[-1] == "Lock":
            order.append("lock")
            if isinstance(lock_result, Exception):
                raise lock_result
            return subprocess.CompletedProcess(argv, lock_result, "", "")
        assert argv == [mod.KSCREEN_DOCTOR, "--dpms", "off"]
        order.append("off")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    assert mod.turn_off() == 0
    return order


@pytest.mark.parametrize("lock_result", [
    0, 1, subprocess.TimeoutExpired("busctl", 5), FileNotFoundError("busctl")])
def test_turn_off_relocks_a_locked_phone_first(monkeypatch, tmp_path, lock_result):
    assert _lock_calls(monkeypatch, tmp_path, "true", lock_result) == ["lock", "off"]


def test_turn_off_does_not_lock_an_unlocked_phone(monkeypatch, tmp_path):
    assert _lock_calls(monkeypatch, tmp_path, "false", 0) == ["off"]


# f. turn_on() returns kscreen-doctor's exit code (non-zero on failure).
# RED on base: base turn_on() always returns 0 even when kscreen-doctor fails.
def test_turn_on_failure(monkeypatch, tmp_path):
    mod = _load(_base_env(tmp_path))
    _dpms(tmp_path).write_text("Off\n")

    def fake_run(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, "", "boom")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    rc = mod.turn_on()
    assert rc != 0


def test_turn_on_failure_logged(monkeypatch, tmp_path, capsys):
    mod = _load(_base_env(tmp_path))
    _dpms(tmp_path).write_text("Off\n")

    def fake_run(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, "", "boom")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    mod.turn_on()
    err = capsys.readouterr().err
    assert "failed" in err.lower()


# Item 2: get_lock_state() parses busctl STDOUT only. A stderr warning must
# not flip the lock state.
def test_get_lock_state_stdout_only(monkeypatch, tmp_path):
    mod = _load(_base_env(tmp_path))
    calls = []

    def fake_run(argv, **kw):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "b false\n", "warning: true\n")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    assert mod.get_lock_state() is False
    assert mod.LOCKED is False
    assert calls, "busctl was not called"


def test_main_unknown_arg_exits_2(tmp_path):
    env = _base_env(tmp_path)
    # run in subprocess so old code that wrongly enters daemon does not hang test
    r = subprocess.run([sys.executable, str(SCRIPT), "--bogus"],
                       capture_output=True, text=True, timeout=5, env={**os.environ, **env},
                       check=False)
    assert r.returncode == 2


def test_main_only_known_args(tmp_path):
    mod = _load(_base_env(tmp_path))
    # --input should not start daemon; just record
    rc = mod.main(["--input"])
    assert rc == 0
    inp = getattr(mod, "INPUT_FILE", None)
    assert inp and Path(inp).exists()


def test_unit_file():
    text = UNIT.read_text()
    assert "Restart=always" in text
    assert "RestartSec=2" in text
    assert "PartOf=graphical-session.target" in text
    assert "WantedBy=graphical-session.target" in text


# Item 4: taos-screen-guard.service is a systemd USER unit pulled in by the
# Plasma session (graphical-session.target). It must not run as a system user
# (no User= line) and must be wanted by graphical-session.target.
def test_unit_is_user_unit():
    text = UNIT.read_text()
    for line in text.splitlines():
        if line.strip().startswith("User="):
            raise AssertionError("user unit must not set User=: %r" % line)
    assert "WantedBy=graphical-session.target" in text


# --- Design tests: cap + wake + re-anchor, event-gated (not fixed ticks) ---

# a. Continuous use unlocked, no swayidle events: no off before the cap, one
# off at the cap. The daemon no longer tracks idle itself (swayidle owns idle),
# so RED on base: base turns off at UNLOCKED_IDLE (60s).
def test_cap_fires_at_300_unlocked_no_idle(monkeypatch, tmp_path):
    env = _base_env(tmp_path)
    env["TAOS_SCREEN_GUARD_UNLOCKED_IDLE"] = "60"
    env["TAOS_SCREEN_GUARD_CAP"] = "300"
    env["TAOS_SCREEN_GUARD_UNLOCKED_CAP"] = "1"
    mod = _load(env)
    clock = FakeClock(1000.0)
    offs = []
    dpms_file = _dpms(tmp_path)
    dpms_file.write_text("On\n")

    def fake_run(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"]:
            return subprocess.CompletedProcess(argv, 0, "b false\n", "")
        if cmd[:2] == [mod.KSCREEN_DOCTOR, "--dpms"]:
            if "off" in cmd:
                offs.append(clock.monotonic())
                dpms_file.write_text("Off\n")
            if "on" in cmd:
                dpms_file.write_text("On\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: _fake_swayidle())
    _run_daemon(monkeypatch, mod, clock, max_ticks=350)
    early_offs = [t for t in offs if t < 1300]
    assert len(early_offs) == 0, f"expected no off before cap, got {early_offs!r}"
    late_offs = [t for t in offs if t >= 1300]
    assert len(late_offs) == 1, f"expected one off at cap, got {late_offs!r}"


# b. After the cap-off the stub flips dpms back to On (KWin wake) on the first
# loop iteration where the panel reads off after an off was recorded (event
# gate, NOT a fixed tick count). A second off happens a full cap later.
# RED on base: base never re-reads dpms, so it cannot see the wake.
def test_second_off_after_kwin_wake(monkeypatch, tmp_path):
    env = _base_env(tmp_path)
    env["TAOS_SCREEN_GUARD_LOCKED_IDLE"] = "30"
    env["TAOS_SCREEN_GUARD_CAP"] = "300"
    mod = _load(env)
    clock = FakeClock(1000.0)
    offs = []
    dpms_file = _dpms(tmp_path)
    dpms_file.write_text("On\n")
    state = {"wake_sent": False}
    wake = {"t": None}

    def fake_run(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"]:
            return subprocess.CompletedProcess(argv, 0, "b true\n", "")
        if cmd[:2] == [mod.KSCREEN_DOCTOR, "--dpms"]:
            if "off" in cmd:
                offs.append(clock.monotonic())
                dpms_file.write_text("Off\n")
            if "on" in cmd:
                dpms_file.write_text("On\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: _fake_swayidle())

    real_sleep = clock.sleep
    ticks = {"n": 0}

    def sleep_step(secs):
        real_sleep(secs)
        ticks["n"] += 1
        # Event gate: once an off has been recorded and the panel reads off,
        # simulate the KWin wake by flipping dpms back to On. No fixed tick.
        if offs and not state["wake_sent"] and dpms_file.read_text().strip() == "Off":
            dpms_file.write_text("On\n")
            state["wake_sent"] = True
            wake["t"] = clock.monotonic()
        if ticks["n"] >= 700:
            raise SystemExit(0)

    _inject_clock(monkeypatch, mod, clock.monotonic, sleep_step)
    with pytest.raises(SystemExit):
        mod.daemon()

    assert len(offs) >= 2, f"expected second off after wake, got {offs!r}"
    assert wake["t"] is not None, "the KWin wake was never simulated"
    # the wake re-anchors the cap, so the second off is a full cap (300s)
    # after the wake, not merely 1500s after daemon start
    assert offs[1] >= wake["t"] + 300, (
        f"second off too early (wake did not re-anchor): {offs[1]!r} < {wake['t'] + 300!r}")
    assert offs[1] < wake["t"] + 302, (
        f"second off too late: {offs[1]!r} >= {wake['t'] + 302!r}")


# c. Locked, panel on, inhibitor held, no input: the cap still turns the panel
# off (cap is independent of inhibitors). Control: UNLOCKED_CAP=0 means no off.
# RED on base for the locked case only if base never caps; base does cap when
# locked, so this test is a regression guard (must be able to fail: it fails if
# the cap stops firing while the inhibitor is held).
def test_cap_fires_locked_with_inhibitor(monkeypatch, tmp_path):
    env = _base_env(tmp_path)
    env["TAOS_SCREEN_GUARD_LOCKED_IDLE"] = "30"
    env["TAOS_SCREEN_GUARD_CAP"] = "300"
    mod = _load(env)
    clock = FakeClock(1000.0)
    offs = []
    inhibit_starts = []
    dpms_file = _dpms(tmp_path)
    dpms_file.write_text("On\n")

    class P:
        def __init__(self, argv, **kw):
            self.argv = list(argv)
            inhibit_starts.append(self.argv)
        def poll(self): return None
        def terminate(self): pass
        def wait(self, timeout=None): return 0
        def kill(self): pass

    def fake_run(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"]:
            return subprocess.CompletedProcess(argv, 0, "b true\n", "")
        if cmd[:2] == [mod.KSCREEN_DOCTOR, "--dpms"]:
            if "off" in cmd:
                offs.append(clock.monotonic())
                dpms_file.write_text("Off\n")
            if "on" in cmd:
                dpms_file.write_text("On\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    udc = tmp_path / "udc" / "u1"
    udc.mkdir(parents=True)
    (udc / "state").write_text("configured\n")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod.subprocess, "Popen", P)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: _fake_swayidle())
    _run_daemon(monkeypatch, mod, clock, max_ticks=350)

    assert inhibit_starts, "expected inhibitor to be held"
    argv0 = inhibit_starts[0]
    assert "--what=sleep" in argv0
    assert "shutdown" not in " ".join(argv0)
    assert "idle" not in " ".join(argv0)
    assert len(offs) >= 1, f"expected cap off while locked with inhibitor, got {offs!r}"
    assert offs[0] >= 1300, f"off too early: {offs[0]!r}"


# c2. Control: unlocked with UNLOCKED_CAP=0 and idle owned by swayidle (stubbed),
# the daemon never turns the panel off on its own.
def test_no_cap_unlocked_control(monkeypatch, tmp_path):
    env = _base_env(tmp_path)
    env["TAOS_SCREEN_GUARD_UNLOCKED_IDLE"] = "120"
    env["TAOS_SCREEN_GUARD_CAP"] = "45"
    env["TAOS_SCREEN_GUARD_UNLOCKED_CAP"] = "0"
    mod = _load(env)
    clock = FakeClock(1000.0)
    offs = []
    dpms_file = _dpms(tmp_path)
    dpms_file.write_text("On\n")

    def fake_run(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"]:
            return subprocess.CompletedProcess(argv, 0, "b false\n", "")
        if cmd[:2] == [mod.KSCREEN_DOCTOR, "--dpms"]:
            if "off" in cmd:
                offs.append(clock.monotonic())
                dpms_file.write_text("Off\n")
            if "on" in cmd:
                dpms_file.write_text("On\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: _fake_swayidle())
    _run_daemon(monkeypatch, mod, clock, max_ticks=100)
    assert len(offs) == 0, f"expected no off with UNLOCKED_CAP=0, got {offs!r}"


# d. Resume path through the real code: call main(["--input"]) at a known tick
# with the same fake clock; the daemon re-anchors so the cap off lands a full
# cap after the input, not before it.
def test_resume_reanchors_cap(monkeypatch, tmp_path):
    env = _base_env(tmp_path)
    env["TAOS_SCREEN_GUARD_CAP"] = "300"
    env["TAOS_SCREEN_GUARD_UNLOCKED_CAP"] = "1"
    mod = _load(env)
    clock = FakeClock(1000.0)
    offs = []
    dpms_file = _dpms(tmp_path)
    dpms_file.write_text("On\n")

    def fake_run(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"]:
            return subprocess.CompletedProcess(argv, 0, "b false\n", "")
        if cmd[:2] == [mod.KSCREEN_DOCTOR, "--dpms"]:
            if "off" in cmd:
                offs.append(clock.monotonic())
                dpms_file.write_text("Off\n")
            if "on" in cmd:
                dpms_file.write_text("On\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: _fake_swayidle())

    real_sleep = clock.sleep
    ticks = {"n": 0}

    def sleep_step(secs):
        real_sleep(secs)
        ticks["n"] += 1
        if ticks["n"] == 100:
            rc = mod.main(["--input"])
            assert rc == 0
        if ticks["n"] >= 450:
            raise SystemExit(0)

    _inject_clock(monkeypatch, mod, clock.monotonic, sleep_step)
    with pytest.raises(SystemExit):
        mod.daemon()

    assert len(offs) >= 1, f"expected off, got {offs!r}"
    # input at t=1100 re-anchors; cap off a full cap (300s) later, around 1400
    assert offs[0] >= 1390, f"off too early, expected ~1400 after re-anchor, got {offs[0]!r}"
    assert offs[0] < 1420, f"off too late: {offs[0]!r}"


# h. Order independence: the real time.monotonic builtin is unchanged after the
# daemon tests (the daemon must inject via _monotonic/_sleep, never patch time).
def test_time_monotonic_unchanged():
    assert time.monotonic is _REAL_MONOTONIC
    assert time.monotonic() > 0
