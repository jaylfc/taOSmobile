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
        # tsk-i5lhys: the switch-off lock step waits up to 3 s for KWin to say
        # so. The cap/panel timing tests pin it to 0 so the new lock step does
        # not shift the fake clock; the dedicated lock tests (_off_rig) set 3.
        "TAOS_SCREEN_GUARD_LOCK_WAIT": "0",
    }


def _connector(tmp_path, name, dpms, status):
    d = tmp_path / "drm" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "status").write_text(status + "\n")
    (d / "enabled").write_text("disabled\n")
    (d / "dpms").write_text(dpms + "\n")
    return d / "dpms"


def _dpms(tmp_path):
    """The handset's own layout, read on the phone: the panel, plus a Writeback node that always reads On."""
    _connector(tmp_path, "card0-Writeback-1", "On", "unknown")
    return _connector(tmp_path, "card0-DSI-1", "Off", "connected")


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
# lock screen drops half-typed PIN digits then. The panel goes off whatever the
# lock request does. The Lock call runs in the background (Popen), so the rig
# below models it as a process; lock_result is the exit code the Lock call ends
# with, or an exception it raises when it is started.
def _lock_calls(monkeypatch, tmp_path, active, lock_result):
    mod = _load({**_base_env(tmp_path), "TAOS_SCREEN_GUARD_LOCK_WAIT": "0"})
    _dpms(tmp_path).write_text("On\n")
    order = []

    class LockProc:
        def __init__(self, argv, **kw):
            self.argv = argv
            self.returncode = 0
            order.append("lock")
            if isinstance(lock_result, Exception):
                raise lock_result
            self.returncode = lock_result
        def poll(self):
            return self.returncode
        def terminate(self):
            pass
        def wait(self, timeout=None):
            return self.returncode
        def kill(self):
            pass

    def fake_run(argv, **kw):
        if argv[-1] == "Lock":
            # the round-1 guard called Lock through run() as well; record it so the
            # rig is a fair before/after, not red only because Lock moved to Popen
            order.append("lock")
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[-1] == "GetActive":
            return subprocess.CompletedProcess(argv, 0, "b %s\n" % active, "")
        assert argv == [mod.KSCREEN_DOCTOR, "--dpms", "off"]
        order.append("off")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod.subprocess, "Popen", LockProc)
    assert mod.turn_off() == 0
    return order


@pytest.mark.parametrize("lock_result", [0, 1])
def test_turn_off_relocks_a_locked_phone_first(monkeypatch, tmp_path, lock_result):
    assert _lock_calls(monkeypatch, tmp_path, "true", lock_result) == ["lock", "off"]


# test_turn_off_does_not_lock_an_unlocked_phone is deleted (card round 2,
# point 8): it had become a bare `pass`, a test that cannot fail. The switch-off
# lock behaviour it used to pin is covered by the tsk-i5lhys tests below.


# --- tsk-i5lhys: the switch-off path locks the session, locked or not ---
# "Locked" means KWin says so (GetActive `b true`), never that the Lock call
# came back. The 3 s is one limit for the whole switch-off (the Lock call and
# the GetActive answers together); the panel goes off in any case, and when it
# did not lock in time one log line says so. The clock is injected so the wait
# runs on the test clock, never the real one.

def _off_rig(monkeypatch, tmp_path, active_script, lock_behavior="ok",
             panel_start="On", lock_wait="3", getactive_delay=0.0,
             lock_rc=0, lock_spawn_raises=None, getactive_hang=False):
    """Load the guard with a fake busctl + panel for the switch-off lock tests.

    active_script: the GetActive answers, one per call (the last one repeats).
    lock_behavior: "ok" (ends rc 0), "refuse" (ends rc 1) or "hang" (still runs
    when the limit ends, then collected). Lock runs in the background (Popen),
    as it does in the guard.
    getactive_delay: seconds the test clock moves on every GetActive call.
    getactive_hang: the GetActive call never answers; the test clock moves by
    the timeout it was given (kw["timeout"]), so a hanging call is measured by
    the time it consumed, not free (card round 2, point 5).
    Returns (mod, order, clock); order records (kind, answer, clock) in call
    order, kind one of "active", "lock", "off", "on".
    """
    mod = _load({**_base_env(tmp_path), "TAOS_SCREEN_GUARD_LOCK_WAIT": lock_wait})
    dpms = _dpms(tmp_path)
    dpms.write_text(panel_start + "\n")
    clock = FakeClock(1000.0)
    order = []
    pos = {"n": 0}

    class LockProc:
        """The Lock call as a background process. poll() stays None while it
        runs, so _collect() terminates and collects it at the limit."""
        def __init__(self, argv, **kw):
            self.argv = argv
            order.append(("lock", None, clock.monotonic()))
            if lock_spawn_raises:
                raise lock_spawn_raises
            self._rc = 1 if lock_behavior == "refuse" else lock_rc
            self._done = lock_behavior != "hang"
            self.returncode = self._rc if self._done else None
        def poll(self):
            return self.returncode
        def terminate(self):
            self._done = True
            self.returncode = self._rc
        def wait(self, timeout=None):
            self._done = True
            if self.returncode is None:
                self.returncode = self._rc
            return self.returncode
        def kill(self):
            self._done = True
            self.returncode = self._rc

    def fake_run(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"]:
            method = cmd[-1]
            # the round-1 guard called Lock through run() as well; record it so
            # the rig is a fair before/after, not only red because Lock moved to
            # Popen
            if method == "Lock":
                order.append(("lock", None, clock.monotonic()))
            if method == "GetActive":
                i = min(pos["n"], len(active_script) - 1)
                pos["n"] += 1
                ans = active_script[i]
                order.append(("active", ans, clock.monotonic()))
                if getactive_hang:
                    # a call that never answers: the clock moves by the timeout
                    # it was given, so the wait is measured, not free
                    t = float(kw.get("timeout", 0) or 0)
                    clock.now += t
                    raise subprocess.TimeoutExpired("busctl", t)
                if getactive_delay:
                    clock.now += getactive_delay
                return subprocess.CompletedProcess(argv, 0, ans + "\n", "")
        if cmd[:2] == [mod.KSCREEN_DOCTOR, "--dpms"]:
            if "off" in cmd:
                order.append(("off", None, clock.monotonic()))
                dpms.write_text("Off\n")
            elif "on" in cmd:
                order.append(("on", None, clock.monotonic()))
                dpms.write_text("On\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod.subprocess, "Popen", LockProc)
    _inject_clock(monkeypatch, mod, clock.monotonic, clock.sleep)
    return mod, order, clock


def _kinds(order):
    return [k for k, _a, _t in order]


def _at(order, kind):
    """The clock recorded with the first entry of `kind`, or None."""
    for k, _a, t in order:
        if k == kind:
            return t
    return None


def test_switch_off_locks_before_the_panel_when_unlocked(monkeypatch, tmp_path):
    # RED on main: base relock() returns early when the session is unlocked, so
    # the switch-off path never asks for the lock.
    mod, order, _ = _off_rig(monkeypatch, tmp_path, ["b false"], "ok")
    assert mod.turn_off() == 0
    kinds = _kinds(order)
    assert "lock" in kinds, "the switch-off path must ask for the lock, unlocked too"
    assert kinds.index("lock") < kinds.index("off"), "Lock must come before the panel switch"


def test_switch_off_locks_when_already_locked(monkeypatch, tmp_path):
    # An already locked session behaves as today: the Lock call is made.
    mod, order, _ = _off_rig(monkeypatch, tmp_path, ["b true"], "ok")
    assert mod.turn_off() == 0
    kinds = _kinds(order)
    assert "lock" in kinds and "off" in kinds


@pytest.mark.parametrize("lock_behavior", ["refuse", "hang"])
def test_switch_off_panel_goes_off_when_the_lock_does_not_confirm(monkeypatch, tmp_path, lock_behavior):
    # A lock that refuses or hangs must never leave the panel lit.
    mod, order, _ = _off_rig(monkeypatch, tmp_path, ["b false"], lock_behavior)
    assert mod.turn_off() == 0
    assert _kinds(order)[-1] == "off", "the panel must go off in any case"


def test_switch_off_one_log_line_when_it_did_not_lock_in_time(monkeypatch, tmp_path, capsys):
    mod, order, _ = _off_rig(monkeypatch, tmp_path, ["b false"], "ok")
    assert mod.turn_off() == 0
    err = capsys.readouterr().err
    assert err.count("did not lock in time") == 1, err


def test_switch_off_no_late_log_line_when_the_lock_confirms(monkeypatch, tmp_path, capsys):
    mod, order, _ = _off_rig(monkeypatch, tmp_path, ["b false", "b true"], "ok")
    assert mod.turn_off() == 0
    kinds = _kinds(order)
    assert kinds.index("lock") < kinds.index("off")
    err = capsys.readouterr().err
    assert "did not lock in time" not in err


def test_on_when_unlocked_asks_the_lock_once_more(monkeypatch, tmp_path):
    # RED on main: base turn_on() never asks for the lock. Per the lead (12-30),
    # --on while the session is still unlocked asks once more, waits up to the
    # limit, then lights the panel in any case. --on never unlocks.
    mod, order, _ = _off_rig(monkeypatch, tmp_path, ["b false", "b true"], "ok",
                             panel_start="Off")
    assert mod.turn_on() == 0
    kinds = _kinds(order)
    assert "lock" in kinds, "--on while unlocked must ask for the lock once more"
    assert "on" in kinds


def test_on_when_unlocked_lights_the_panel_in_any_case(monkeypatch, tmp_path, capsys):
    mod, order, _ = _off_rig(monkeypatch, tmp_path, ["b false"], "ok",
                             panel_start="Off")
    assert mod.turn_on() == 0
    assert _kinds(order)[-1] == "on", "the panel is lit in any case"
    err = capsys.readouterr().err
    assert "came on unlocked" in err


def test_on_when_locked_does_not_ask_for_the_lock(monkeypatch, tmp_path):
    # "--on never calls Lock" holds when the session IS locked.
    mod, order, _ = _off_rig(monkeypatch, tmp_path, ["b true"], "ok",
                             panel_start="Off")
    assert mod.turn_on() == 0
    kinds = _kinds(order)
    assert "lock" not in kinds, "--on must not ask for the lock when already locked"
    assert "on" in kinds


def test_switch_off_panel_off_at_the_limit_when_lock_never_answers(monkeypatch, tmp_path, capsys):
    # RED on main (review, 12-30): a lock that never answers (GetActive stays
    # `b false`). The panel is dark at the latest 3 s after the tap, one log
    # line says so, and the guard keeps asking while it is dark. The off clock
    # is the one recorded with the off entry, not read after the run (round 2).
    mod, order, clock = _off_rig(monkeypatch, tmp_path, ["b false"], "ok")
    assert mod.turn_off() == 0
    kinds = _kinds(order)
    assert "off" in kinds
    off_at = _at(order, "off")
    assert off_at is not None and off_at <= 1003.0, (
        "the panel must be dark at the latest 3 s after the tap: %r" % (off_at,))
    assert "did not lock in time" in capsys.readouterr().err


def test_switch_off_panel_off_at_limit_when_lock_answers_after_5s(monkeypatch, tmp_path, capsys):
    # RED on main (review, 12-30): a lock that answers after 5 s (dark at 3 s,
    # locked at 5 s, locked when the panel comes on). The panel is dark at the
    # latest 3 s; the session is NOT locked then, but it IS by the time the
    # panel comes on. The off clock is the one recorded with the off entry.
    script = ["b false"] * 24 + ["b true"]
    mod, order, clock = _off_rig(monkeypatch, tmp_path, script, "ok")
    assert mod.turn_off() == 0
    kinds = _kinds(order)
    assert kinds.index("off") < len(kinds), "the panel must go off"
    # at the off moment the session was still not locked
    off_idx = kinds.index("off")
    locked_before_off = any(a == "b true" for k, a, _t in order[:off_idx] if k == "active")
    assert not locked_before_off, "the session must not be locked when the panel goes off"
    # dark at the latest 3 s
    off_at = _at(order, "off")
    assert off_at is not None and off_at <= 1003.5, (
        "the panel must be dark at the latest 3 s: %r" % (off_at,))
    # the panel comes on: --on asks once more and by then it is locked
    order.clear()
    assert mod.turn_on() == 0
    kinds = _kinds(order)
    assert kinds[-1] == "on", "the panel comes on"
    # and it really ended locked: KWin said `b true` before the panel came on
    on_idx = kinds.index("on")
    assert any(a == "b true" for k, a, _t in order[:on_idx] if k == "active"), (
        "--on must really end locked, not merely light the panel")


# --- tsk-i5lhys round 2, point 5: a hanging bus must not blow the limit ---
# The owner measured, with the real guard and key and busctl = `sleep 60`:
# --off took 8.1 s (Lock 3 + one GetActive 5) and --on 13.1 s. The fix is one
# limit for everything that talks to the bus in one switch, every call getting
# at most the time that is left. These six tests pin that: a hanging Lock, a
# hanging GetActive, and both hanging, for --off AND --on, finish within the
# limit + 0.5 s and leave the panel dark or lit. The rig moves the test clock by
# the timeout a hanging call was given, so the wait is measured, not free.

def test_off_lock_hangs_finishes_within_the_limit(monkeypatch, tmp_path):
    # Lock never answers (it is still running when the limit ends); GetActive
    # stays `b false`. The panel is dark at the latest the limit, not later.
    mod, order, clock = _off_rig(monkeypatch, tmp_path, ["b false"], "hang")
    assert mod.turn_off() == 0
    off_at = _at(order, "off")
    assert off_at is not None, "the panel must go off"
    assert off_at <= 1000.0 + 3.0 + 0.5, (
        "a hanging Lock must not push the off past the limit: %r" % (off_at,))
    assert dpms_off(tmp_path), "the panel is dark"


def test_off_getactive_hangs_finishes_within_the_limit(monkeypatch, tmp_path):
    # GetActive never answers (it consumes the whole limit on its first call).
    # The panel is dark at the latest the limit, not later.
    mod, order, clock = _off_rig(monkeypatch, tmp_path, ["b false"], "ok",
                                 getactive_hang=True)
    assert mod.turn_off() == 0
    off_at = _at(order, "off")
    assert off_at is not None, "the panel must go off"
    assert off_at <= 1000.0 + 3.0 + 0.5, (
        "a hanging GetActive must not push the off past the limit: %r" % (off_at,))
    assert dpms_off(tmp_path), "the panel is dark"


def test_off_both_hang_finishes_within_the_limit(monkeypatch, tmp_path):
    # Both the Lock call and GetActive hang. The panel is still dark at the
    # latest the limit: neither call may add its own timeout on top.
    mod, order, clock = _off_rig(monkeypatch, tmp_path, ["b false"], "hang",
                                 getactive_hang=True)
    assert mod.turn_off() == 0
    off_at = _at(order, "off")
    assert off_at is not None, "the panel must go off"
    assert off_at <= 1000.0 + 3.0 + 0.5, (
        "a hanging Lock and GetActive must not push the off past the limit: %r"
        % (off_at,))
    assert dpms_off(tmp_path), "the panel is dark"


def test_on_getactive_hangs_finishes_within_the_limit(monkeypatch, tmp_path):
    # The owner measured --on at 13.1 s with a hanging bus (GetActive 5 + Lock 3
    # + GetActive 5). The first GetActive of --on is now inside the one limit, so
    # a hanging bus makes --on finish within the limit + 0.5 s and the panel lit.
    mod, order, clock = _off_rig(monkeypatch, tmp_path, ["b false"], "ok",
                                 panel_start="Off", getactive_hang=True)
    assert mod.turn_on() == 0
    on_at = _at(order, "on")
    assert on_at is not None, "the panel must be lit"
    assert on_at <= 1000.0 + 3.0 + 0.5, (
        "a hanging bus must not push --on past the limit: %r" % (on_at,))
    assert dpms_on(tmp_path), "the panel is lit"


def test_on_lock_hangs_finishes_within_the_limit(monkeypatch, tmp_path):
    # --on with a session that is unlocked and a Lock call that never answers:
    # the panel is lit at the latest the limit, not later.
    mod, order, clock = _off_rig(monkeypatch, tmp_path, ["b false"], "hang",
                                 panel_start="Off")
    assert mod.turn_on() == 0
    on_at = _at(order, "on")
    assert on_at is not None, "the panel must be lit"
    assert on_at <= 1000.0 + 3.0 + 0.5, (
        "a hanging Lock must not push --on past the limit: %r" % (on_at,))
    assert dpms_on(tmp_path), "the panel is lit"


def test_on_both_hang_finishes_within_the_limit(monkeypatch, tmp_path):
    # --on with both the Lock call and GetActive hanging: the panel is lit at
    # the latest the limit; the first GetActive is inside the one limit too.
    mod, order, clock = _off_rig(monkeypatch, tmp_path, ["b false"], "hang",
                                 panel_start="Off", getactive_hang=True)
    assert mod.turn_on() == 0
    on_at = _at(order, "on")
    assert on_at is not None, "the panel must be lit"
    assert on_at <= 1000.0 + 3.0 + 0.5, (
        "a hanging Lock and GetActive must not push --on past the limit: %r"
        % (on_at,))
    assert dpms_on(tmp_path), "the panel is lit"


def dpms_off(tmp_path):
    return (tmp_path / "drm" / "card0-DSI-1" / "dpms").read_text().strip() == "Off"


def dpms_on(tmp_path):
    return (tmp_path / "drm" / "card0-DSI-1" / "dpms").read_text().strip() == "On"


def test_daemon_keeps_asking_while_dark(monkeypatch, tmp_path):
    # RED on main: base turn_off() only relocks a LOCKED session and the daemon
    # never asks again, so a phone that went dark unlocked stays unlocked. The
    # card: the guard KEEPS asking for the lock while it is dark. Run the real
    # daemon loop with the panel dark (dpms Off) and the session unlocked
    # (GetActive `b false`); the Lock call must repeat across ticks. Lock runs
    # in the background (Popen), so it is counted there, not through run().
    mod = _load({**_base_env(tmp_path), "TAOS_SCREEN_GUARD_LOCK_WAIT": "0"})
    dpms_file = _dpms(tmp_path)
    dpms_file.write_text("Off\n")  # the panel is already dark
    clock = FakeClock(1000.0)
    lock_calls = {"n": 0}

    class LockProc:
        def __init__(self, argv, **kw):
            lock_calls["n"] += 1
            self.returncode = 0
        def poll(self):
            return self.returncode
        def terminate(self):
            pass
        def wait(self, timeout=None):
            return self.returncode
        def kill(self):
            pass

    def fake_run(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"] and cmd[-1] == "GetActive":
            return subprocess.CompletedProcess(argv, 0, "b false\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod.subprocess, "Popen", LockProc)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: _fake_swayidle())
    _inject_clock(monkeypatch, mod, clock.monotonic, clock.sleep)

    ticks = {"n": 0}

    def sleep_stop(secs):
        clock.sleep(secs)
        ticks["n"] += 1
        if ticks["n"] >= 5:
            raise SystemExit(0)

    _inject_clock(monkeypatch, mod, clock.monotonic, sleep_stop)
    with pytest.raises(SystemExit):
        mod.daemon()
    assert lock_calls["n"] >= 2, (
        "the guard must keep asking for the lock while the phone is dark "
        "(got %d Lock calls over %d ticks)" % (lock_calls["n"], ticks["n"]))


def test_daemon_stops_asking_once_locked(monkeypatch, tmp_path):
    # Card round 2, point 10: the keep-asking STOPS once KWin says locked. The
    # panel is dark and the session starts unlocked; from the third tick on KWin
    # says `b true`, so the Lock call must stop being repeated.
    mod = _load({**_base_env(tmp_path), "TAOS_SCREEN_GUARD_LOCK_WAIT": "0"})
    dpms_file = _dpms(tmp_path)
    dpms_file.write_text("Off\n")
    clock = FakeClock(1000.0)
    lock_calls = {"n": 0}
    ticks_seen = {"n": 0}

    class LockProc:
        def __init__(self, argv, **kw):
            lock_calls["n"] += 1
            self.returncode = 0
        def poll(self):
            return self.returncode
        def terminate(self):
            pass
        def wait(self, timeout=None):
            return self.returncode
        def kill(self):
            pass

    def fake_run(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"] and cmd[-1] == "GetActive":
            # unlocked for the first two readings, locked from the third on
            locked = ticks_seen["n"] >= 2
            return subprocess.CompletedProcess(argv, 0, "b %s\n" % ("true" if locked else "false"), "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def step(secs):
        clock.sleep(secs)
        ticks_seen["n"] += 1
        if ticks_seen["n"] >= 6:
            raise SystemExit(0)

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod.subprocess, "Popen", LockProc)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: _fake_swayidle())
    _inject_clock(monkeypatch, mod, clock.monotonic, step)
    with pytest.raises(SystemExit):
        mod.daemon()
    # asked while dark and unlocked (tick 0 and 1), then it stops
    assert lock_calls["n"] >= 1, "the guard must ask at least once while dark and unlocked"
    # once KWin says locked (from tick 2 on) no further Lock call is made: the
    # count stays at the number of unlocked ticks (2), not the number of ticks (6)
    assert lock_calls["n"] <= 2, (
        "the keep-asking must stop once KWin says locked (got %d Lock calls)" % lock_calls["n"])


def test_daemon_asks_nothing_while_the_panel_is_lit(monkeypatch, tmp_path):
    # Card round 2, point 10: nothing is asked while the panel is lit. The panel
    # is on (On) and the session unlocked; across the ticks no Lock call is made.
    mod = _load({**_base_env(tmp_path), "TAOS_SCREEN_GUARD_LOCK_WAIT": "0"})
    dpms_file = _dpms(tmp_path)
    dpms_file.write_text("On\n")
    clock = FakeClock(1000.0)
    lock_calls = {"n": 0}

    class LockProc:
        def __init__(self, argv, **kw):
            lock_calls["n"] += 1
            self.returncode = 0
        def poll(self):
            return self.returncode
        def terminate(self):
            pass
        def wait(self, timeout=None):
            return self.returncode
        def kill(self):
            pass

    def fake_run(argv, **kw):
        cmd = list(argv)
        if cmd[:2] == [mod.BUSCTL, "--user"] and cmd[-1] == "GetActive":
            return subprocess.CompletedProcess(argv, 0, "b false\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod.subprocess, "Popen", LockProc)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: _fake_swayidle())
    _inject_clock(monkeypatch, mod, clock.monotonic, clock.sleep)

    ticks = {"n": 0}

    def sleep_stop(secs):
        clock.sleep(secs)
        ticks["n"] += 1
        if ticks["n"] >= 5:
            raise SystemExit(0)

    _inject_clock(monkeypatch, mod, clock.monotonic, sleep_stop)
    with pytest.raises(SystemExit):
        mod.daemon()
    assert lock_calls["n"] == 0, (
        "nothing is asked while the panel is lit (got %d Lock calls)" % lock_calls["n"])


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


# --- Which connector is the panel, and what the health file says ---

def _screen(monkeypatch, tmp_path, ticks, off_works=True, at=None, env=None):
    """Run the daemon on the handset's layout. Returns (off times, [(time, health line)], dpms file).

    at: {tick: function(dpms file)}, run after that tick.
    """
    mod = _load({**_base_env(tmp_path), **(env or {})})
    clock = FakeClock(1000.0)
    dpms_file = _dpms(tmp_path)
    dpms_file.write_text("On\n")
    offs, health, n = [], [], {"n": 0}

    def fake_run(argv, **kw):
        if argv[0] == mod.BUSCTL:
            return subprocess.CompletedProcess(argv, 0, "b false\n", "")
        if argv[0] == mod.KSCREEN_DOCTOR and "off" in argv:
            offs.append(clock.monotonic())
            if off_works:
                dpms_file.write_text("Off\n")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def step(secs):
        health.append((clock.monotonic(), Path(mod.HEALTH_FILE).read_text().split()))
        clock.sleep(secs)
        n["n"] += 1
        (at or {}).get(n["n"], lambda f: None)(dpms_file)
        if n["n"] >= ticks:
            raise SystemExit(0)

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: _fake_swayidle())
    _inject_clock(monkeypatch, mod, clock.monotonic, step)
    with pytest.raises(SystemExit):
        mod.daemon()
    return offs, health, dpms_file


def test_writeback_does_not_repeat_the_off_or_undo_a_wake(monkeypatch, tmp_path):
    offs, health, _ = _screen(monkeypatch, tmp_path, 750, at={400: lambda f: f.write_text("On\n")})
    assert offs[0] == 1300 and len(offs) == 2, offs
    assert 1700 <= offs[1] <= 1702, offs
    assert {h[2] for _, h in health} == {"ok"}


@pytest.mark.parametrize("connectors, state", [
    ([("card0-DSI-1", "On", "connected")], "on"),
    ([("card0-DSI-1", "Off", "connected"), ("card0-Writeback-1", "On", "unknown")], "off"),
    ([("card0-DSI-1", "On", "connected"), ("card0-Writeback-1", "On", "unknown")], "on"),
    ([("card0-DSI-1", "Off", "connected"), ("card0-DP-1", "On", "connected")], "on"),
    ([("card0-DSI-1", "Off", "connected"), ("card0-DP-1", "On", "disconnected")], "off"),
    ([("card0-Writeback-1", "On", "unknown")], None),
    ([("card0-DSI-1", "", "connected")], None),
    ([], None),
])
def test_panel_state(tmp_path, connectors, state):
    mod = _load(_base_env(tmp_path))
    for name, dpms, status in connectors:
        _connector(tmp_path, name, dpms, status)
    assert mod.panel_state() == state


def test_turn_off_still_tries_when_the_panel_cannot_be_read(monkeypatch, tmp_path):
    mod = _load(_base_env(tmp_path))
    calls = []
    monkeypatch.setattr(mod.subprocess, "run",
                        lambda argv, **kw: calls.append(argv[0]) or subprocess.CompletedProcess(argv, 0, "", ""))
    mod.turn_off()
    assert mod.KSCREEN_DOCTOR in calls


def test_health_moves_on_every_tick(monkeypatch, tmp_path):
    _, health, _ = _screen(monkeypatch, tmp_path, 50)
    counts = [int(h[1]) for _, h in health]
    assert counts == sorted(set(counts)) and len(counts) == 50
    assert {h[0] for _, h in health} == {str(os.getpid())}


def test_health_says_lit_when_the_off_does_not_work(monkeypatch, tmp_path):
    offs, health, _ = _screen(monkeypatch, tmp_path, 330, off_works=False)
    assert len(offs) > 1
    for t, h in health:
        assert h[2] == ("lit" if t >= 1300 else "ok"), (t, h)


def test_health_says_blind_when_the_panel_disappears(monkeypatch, tmp_path):
    _, health, _ = _screen(monkeypatch, tmp_path, 40, at={20: lambda f: f.unlink()})
    assert [h[2] for _, h in health] == ["ok"] * 20 + ["blind"] * 20


def test_health_is_written_before_the_first_slow_call(monkeypatch, tmp_path):
    mod = _load(_base_env(tmp_path))
    _dpms(tmp_path)

    seen = []

    def first_call(argv, **kw):
        # Only noted here: the daemon catches whatever a call raises, except SystemExit.
        seen.append(os.path.exists(tmp_path / "taos-screen-guard.health"))
        raise SystemExit(0)

    monkeypatch.setattr(mod.subprocess, "run", first_call)
    with pytest.raises(SystemExit):
        mod.daemon()
    assert seen == [True]


# --- A moment in which no panel state can be read must not start the cap again ---

def _unreadable(*ticks):
    at = {}
    for t in ticks:
        at[t] = lambda dpms: dpms.write_text("\n")
        at[t + 1] = lambda dpms: dpms.write_text("On\n")
    return at


@pytest.mark.parametrize("ticks", [(200, 400, 600, 800), (299,), (300,), (301,)])
def test_unreadable_moments_do_not_restart_the_cap(monkeypatch, tmp_path, ticks):
    offs, _, _ = _screen(monkeypatch, tmp_path, 900, off_works=False, at=_unreadable(*ticks))
    assert offs, "the panel stayed lit for 900 s and was never turned off"
    assert offs[0] <= 1000.0 + 302, offs[0]


def test_real_wake_still_restarts_the_cap(monkeypatch, tmp_path):
    at = {100: lambda dpms: dpms.write_text("Off\n"), 200: lambda dpms: dpms.write_text("On\n")}
    offs, _, _ = _screen(monkeypatch, tmp_path, 600, at=at)
    assert offs and 1000.0 + 495 <= offs[0] <= 1000.0 + 505, offs


# --- Readings that stay away for good: the panel may be lit, so an off is still due, but not on every tick ---

def _blind(dpms):
    dpms.write_text("\n")


def _touch(tmp_path):
    """What swayidle's resume (--input) leaves behind."""
    return lambda dpms: (tmp_path / "taos-screen-guard.input").write_text("wake %d" % time.monotonic_ns())


def _blind_screen(monkeypatch, tmp_path, ticks, at, start="On"):
    """Like _screen, but once the reading is gone an off does not bring it back."""
    mod = _load(_base_env(tmp_path))
    clock = FakeClock(1000.0)
    dpms_file = _dpms(tmp_path)
    dpms_file.write_text(start + "\n")
    offs, n = [], {"n": 0}

    def fake_run(argv, **kw):
        if argv[0] == mod.KSCREEN_DOCTOR and "off" in argv:
            offs.append(clock.monotonic() - 1000.0)
            if dpms_file.read_text().strip():
                dpms_file.write_text("Off\n")
        return subprocess.CompletedProcess(argv, 0, "b false\n", "")

    def step(secs):
        clock.sleep(secs)
        n["n"] += 1
        at.get(n["n"], lambda f: None)(dpms_file)
        if n["n"] >= ticks:
            raise SystemExit(0)

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod, "spawn_swayidle", lambda t: _fake_swayidle())
    _inject_clock(monkeypatch, mod, clock.monotonic, step)
    with pytest.raises(SystemExit):
        mod.daemon()
    return offs


def test_unreadable_from_the_start_still_gets_an_off(monkeypatch, tmp_path):
    offs = _blind_screen(monkeypatch, tmp_path, 900, {}, start="")
    assert offs and offs[0] <= 302, offs


def test_wake_while_unreadable_gets_its_five_minutes_and_then_an_off(monkeypatch, tmp_path):
    at = {100: lambda dpms: dpms.write_text("Off\n"), 110: _blind, 450: _touch(tmp_path)}
    offs = [t for t in _blind_screen(monkeypatch, tmp_path, 1200, at) if t >= 450]
    assert offs, "woken at 450 with no readings and never turned off"
    assert 748 <= offs[0] <= 752, offs


def test_wake_nobody_reported_while_unreadable_still_ends(monkeypatch, tmp_path):
    # Idle held off by a video: swayidle reports no resume, so nothing tells the guard about the wake at 450.
    at = {100: lambda dpms: dpms.write_text("Off\n"), 110: _blind}
    offs = [t for t in _blind_screen(monkeypatch, tmp_path, 1200, at) if t >= 450]
    assert offs and offs[0] <= 752, offs


def test_unreadable_offs_are_a_cap_apart(monkeypatch, tmp_path):
    offs = _blind_screen(monkeypatch, tmp_path, 900, {100: _blind})
    assert offs and offs[0] <= 302, offs
    assert len(offs) == 2 and offs[1] - offs[0] >= 300, (len(offs), offs[:5])


def test_own_wake_counts_as_input(monkeypatch, tmp_path):
    mod = _load(_base_env(tmp_path))
    rc = {"on": 0}
    monkeypatch.setattr(mod.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, rc["on"], "", ""))
    stamp = Path(mod.INPUT_FILE)
    rc["on"] = 1
    assert mod.main(["--on"]) == 1
    assert not stamp.exists(), "a wake that failed is no wake"
    rc["on"] = 0
    assert mod.main(["--on"]) == 0
    assert stamp.exists()


# --- real-process round-3 tests (card tsk-i5lhys round 3, bus 17904) ---
# The owner measured two faults with real processes: the Lock call was ended
# before it was sent (a phone already locked, --off: the Lock call arrived in
# 0 of 10 runs), and a first GetActive that fails quickly (rc 1) ended the
# wait at once (the Lock call arrived in 0 of 10, and the log said "no answer
# in time", which is not true). These tests run the REAL guard as a
# subprocess against stub busctl/kscreen-doctor. No module is patched at all:
# the stubs are handed over through the environment. The Lock stub is
# `sleep 0.05; touch sent`, so the `sent` file proves the Lock call really
# ran to the end before the wait ended.

def _round3_rig(tmp_path, getactive_true=False, first_fails=False,
                lock_delay=0.05):
    """Real-process rig for the round-3 tests.

    Returns (guard, env, dpms, sent, events, busctl_log). The busctl stub
    answers GetActive: always `b true` with getactive_true; with first_fails
    the FIRST call exits 1 and later ones answer by `sent` (`b true` once the
    Lock call has touched it, nothing before that). The kdoctor stub flips the
    panel and appends DPMS-OFF to the events file; a GetActive that answers
    true appends ACTIVE-TRUE, so the order of the two proves the session was
    seen locked before the panel went off.
    """
    connector = tmp_path / "drm" / "card0-DSI-1"
    connector.mkdir(parents=True)
    (connector / "status").write_text("connected\n")
    (connector / "enabled").write_text("disabled\n")
    dpms = connector / "dpms"
    dpms.write_text("On\n")

    events = tmp_path / "events"
    sent = tmp_path / "sent"
    count = tmp_path / "ga-count"
    busctl_log = tmp_path / "busctl.log"

    busctl = tmp_path / "busctl"
    if getactive_true:
        getactive_body = (
            "      echo 'b true'\n"
            "      echo ACTIVE-TRUE >> %s\n" % events)
    elif first_fails:
        getactive_body = (
            "      n=$(cat %s 2>/dev/null || echo 0)\n"
            "      n=$((n+1))\n"
            "      echo $n > %s\n"
            "      if [ \"$n\" = \"1\" ]; then exit 1; fi\n"
            "      if [ -f %s ]; then echo 'b true'; echo ACTIVE-TRUE >> %s; fi\n"
            % (count, count, sent, events))
    else:
        getactive_body = "      echo 'b false'\n"
    busctl.write_text(
        "#!/bin/sh\n"
        "echo \"$*\" >> %s\n"
        "case \"$*\" in\n"
        "  *GetActive*)\n"
        "%s"
        "    ;;\n"
        "  *Lock*)\n"
        "    sleep %s\n"
        "    touch %s\n"
        "    ;;\n"
        "esac\n"
        "exit 0\n" % (busctl_log, getactive_body, lock_delay, sent))
    busctl.chmod(0o755)

    kdoctor = tmp_path / "kscreen-doctor"
    kdoctor.write_text(
        "#!/bin/sh\n"
        "case \"$*\" in\n"
        "  *off*) printf 'Off\\n' > %s; echo DPMS-OFF >> %s ;;\n"
        "  *on*) printf 'On\\n' > %s ;;\n"
        "esac\n"
        "exit 0\n" % (dpms, events, dpms))
    kdoctor.chmod(0o755)

    env = {
        "XDG_RUNTIME_DIR": str(tmp_path),
        "TAOS_SCREEN_GUARD_BUSCTL": str(busctl),
        "TAOS_SCREEN_GUARD_KSCREEN_DOCTOR": str(kdoctor),
        "TAOS_SCREEN_GUARD_DRM_DPMS_GLOB": str(tmp_path / "drm" / "*" / "dpms"),
        "TAOS_SCREEN_GUARD_LOCK_WAIT": "3",
        "TAOS_SCREEN_GUARD_LOCK_POLL": "0.05",
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    }
    return str(SCRIPT), env, str(dpms), str(sent), str(events), str(busctl_log)


def _run_guard_off(guard, env):
    """Run the real guard --off as a subprocess; return (rc, stderr)."""
    r = subprocess.run([sys.executable, guard, "--off"],
                       capture_output=True, text=True, timeout=30,
                       env={**os.environ, **env})
    return r.returncode, r.stderr


def test_off_already_locked_still_sends_the_lock_call(tmp_path):
    # Fault A (card round 3, bus 17904): a phone that is ALREADY locked,
    # --off. The wait ended the moment KWin said locked and terminated the
    # Lock call, so a Lock that needs 50 ms arrived in 0 of 10 runs. The wait
    # now ends when KWin says locked AND the Lock call has ended by itself, so
    # `sent` must exist after --off.
    guard, env, dpms, sent, events, busctl_log = _round3_rig(
        tmp_path, getactive_true=True, lock_delay=0.05)
    rc, err = _run_guard_off(guard, env)
    assert rc == 0, "the switch-off must succeed, stderr was: %r" % err
    assert Path(sent).exists(), (
        "the Lock call must be allowed to finish before the wait ends; sent "
        "missing, busctl log was: %r" % Path(busctl_log).read_text())
    assert open(dpms).read().strip() == "Off", "the panel must be off"


def test_off_first_getactive_fails_quickly_still_sends_the_lock_call(tmp_path):
    # Fault B (card round 3, bus 17904): the FIRST GetActive fails quickly
    # (rc 1, no bool). The old loop took that for "limit used up", stopped at
    # once and ended the Lock call (arrived in 0 of 10, panel dark, phone
    # unlocked), and the log said "no answer in time", which is not true. Now
    # a GetActive that gives no answer sleeps one poll and asks again while
    # time is left: `sent` exists, GetActive said true before the panel went
    # off, and there is no "did not lock" line.
    guard, env, dpms, sent, events, busctl_log = _round3_rig(
        tmp_path, first_fails=True, lock_delay=0.05)
    rc, err = _run_guard_off(guard, env)
    assert rc == 0, "the switch-off must succeed, stderr was: %r" % err
    assert Path(sent).exists(), (
        "the Lock call must still be sent when the first GetActive fails; "
        "sent missing, busctl log was: %r" % Path(busctl_log).read_text())
    assert open(dpms).read().strip() == "Off", "the panel must be off"
    order = Path(events).read_text().splitlines()
    assert "ACTIVE-TRUE" in order, (
        "GetActive must have answered true; events were: %r" % order)
    assert order.index("ACTIVE-TRUE") < order.index("DPMS-OFF"), (
        "GetActive must say true before the panel goes off; events: %r" % order)
    assert "did not lock" not in err, (
        "the session locked, so there must be no did-not-lock line: %r" % err)


def test_the_shipped_idle_times_are_thirty_seconds():
    """OLED: dark after 30 s without input, locked or not, when nothing overrides it."""
    guard = Path(__file__).resolve().parents[1] / "bin" / "taos-screen-guard"
    env = {k: v for k, v in os.environ.items() if not k.startswith("TAOS_SCREEN_GUARD_")}
    code = ("import runpy, sys; g = runpy.run_path(sys.argv[1], run_name='guard'); "
            "print(g['LOCKED_IDLE'], g['UNLOCKED_IDLE'])")
    out = subprocess.run([sys.executable, "-c", code, str(guard)], env=env, capture_output=True, text=True)
    assert out.stdout.split() == ["30", "30"], out.stderr


def test_swayidle_gets_each_command_as_one_word(tmp_path):
    """The real swayidle ends at a word it does not know, so the display stayed lit up to the 300 s cap (phone, 31 Dec).
    The stand-in reads its arguments as swayidle does, and runs both commands through sh as swayidle does."""
    folder = tmp_path / "a folder"
    folder.mkdir()
    ran = tmp_path / "ran"
    me = folder / "guard"
    me.write_text('#!/bin/sh\necho "$@" >>"%s"\n' % ran)
    me.chmod(0o755)
    idle = tmp_path / "swayidle"
    idle.write_text("""#!/bin/sh
while [ $# -gt 0 ]; do
    case $1 in
        -w) shift ;;
        timeout) echo "after $2" >>"%(ran)s"; sh -c "$3"; shift 3 ;;
        resume) sh -c "$2"; shift 2 ;;
        *) echo "Unsupported command '$1'" >&2; exit 255 ;;
    esac
done
""" % {"ran": ran})
    idle.chmod(0o755)
    mod = _load({"TAOS_SCREEN_GUARD_SWAYIDLE": str(idle)})
    old, sys.argv = sys.argv, [str(me)]
    try:
        proc = mod.spawn_swayidle(30)
        assert proc.wait(timeout=10) == 0, "swayidle refused the command line"
    finally:
        sys.argv = old
    assert ran.read_text().splitlines() == ["after 30", "--off", "--input"]
