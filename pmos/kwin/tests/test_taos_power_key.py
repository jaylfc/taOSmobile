"""tsk-p2zetl: taos-power-key, the power key of the native phone session.

Tap = screen on/off, hold 1.5 s = power menu only when unlocked. The decision
lives in PowerKey: events and a clock go in, actions come out, no I/O.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "bin" / "taos-power-key"

# The kernel prints a capability bitmap as hex WORDS of sizeof(long)*8 bits,
# the highest word first, with leading zero words left out. KEY_POWER 116 is
# word 1 counted from the right, bit 52. These are the real lines a power
# button prints (tsk-zn5z3x).
POWER_KEY_WORDS_3 = ["8000", "10000000000000", "0"]
POWER_KEY_WORDS_2 = ["10000000000000", "0"]
# A keyboard bitmap with KEY_POWER cleared, so it must NOT be found. The card's
# original example had bit 52 of word 1 set (0xfebeffdfffefffff), which would
# make it a keyboard WITH a power key; bit 52 is cleared here (febe -> feae).
NO_POWER_KEY_WORDS = ["1000000000007", "ff9f207ac14057ff",
                      "feaeffdfffefffff", "fffffffffffffffe"]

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
        _load.next_n += 1
        name = f"taos_power_key_{_load.next_n}"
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

_load.next_n = 0


def _device_block(name, handlers, ev_groups, key_groups):
    return "\n".join([
        "I: Bus=0019 Vendor=0001 Product=0001 Version=0100",
        'N: Name="%s"' % name,
        "H: Handlers=%s" % handlers,
        "B: EV=%s" % " ".join(ev_groups),
        "B: KEY=%s" % " ".join(key_groups),
    ]) + "\n"


class Rig:
    """A loaded taos-power-key module with a ready PowerKey and no sampling."""

    def __init__(self, mod):
        self.mod = mod
        self.pk = mod.PowerKey()
        self.pk.next_sample = 1e9

    def down(self, device="event0", now=1000.0):
        return self.pk.key_down(device, now)

    def up(self, device="event0", now=None):
        if now is None:
            now = 1000.0 + 0.5
        return self.pk.key_up(device, now)

    def repeat(self, device="event0", now=1000.1):
        return self.pk.key_repeat(device, now)

    def tick(self, now):
        return self.pk.tick(now)

    def gone(self, device="event0", now=1001.0):
        return self.pk.device_gone(device, now)

    def sample(self, state, now=1000.0):
        return self.pk.panel_sample(state, now)

    def lock(self, text, now=None, reason="hold"):
        if now is None:
            now = 1001.5
        return self.pk.lock_state(text, now, reason)

    def menu_state(self, text, now=None):
        if now is None:
            now = 1002.0
        return self.pk.menu_state(text, now)


def test_module_loads():
    mod = _load()
    assert mod is not None
    assert mod.KEY_POWER == 116
    assert mod.EV_KEY == 0x01


def test_tap_panel_off_turns_on():
    mod = _load()
    rig = Rig(mod)
    rig.sample("off")
    assert rig.down() == []
    assert rig.up(now=1000.5) == [("screen", "on")]


def test_tap_panel_on_turns_off():
    mod = _load()
    rig = Rig(mod)
    rig.sample("on")
    assert rig.down() == []
    assert rig.up(now=1000.5) == [("screen", "off")]


def test_tap_unknown_panel_turns_on():
    mod = _load()
    rig = Rig(mod)
    rig.sample(None)
    assert rig.down() == []
    assert rig.up(now=1000.5) == [("screen", "on")]
    assert not rig.pk.menu_open


def test_tap_works_locked_and_unlocked():
    mod = _load()
    for panel, action in (("off", "on"), ("on", "off"), (None, "on")):
        rig = Rig(mod)
        rig.sample(panel)
        rig.down()
        actions = rig.up(now=1000.5)
        assert actions == [("screen", action)], panel
        assert not any(a[0] == "ask_lock" for a in actions)


def test_panel_lit_by_kwin_during_press_still_counts_as_off():
    mod = _load()
    rig = Rig(mod)
    rig.sample("off", now=1000.0)
    rig.down(now=1000.0)
    rig.sample("on", now=1000.5)  # KWin lit the panel during the press
    assert rig.up(now=1001.0) == [("screen", "on")]


def test_hold_asks_lock_then_shows_menu_when_unlocked():
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    assert rig.tick(now=1001.5) == [("ask_lock", "hold")]
    assert rig.pk.hold_done
    assert rig.lock(text="b false\n", now=1001.5) == [("menu", "show")]
    assert rig.pk.menu_open


def test_hold_locked_does_nothing():
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    assert rig.tick(now=1001.5) == [("ask_lock", "hold")]
    assert rig.lock(text="b true\n", now=1001.5) == []
    assert not rig.pk.menu_open


@pytest.mark.parametrize("text", [
    None, "", "   ", "b true", "uint64 1", "garbage", "b false extra"])
def test_lock_state_error_timeout_empty_anything_else_is_nothing(text):
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    assert rig.tick(now=1001.5) == [("ask_lock", "hold")]
    assert rig.lock(text=text, now=1001.5) == []
    assert not rig.pk.menu_open


def test_pressed_before_1_5_starts_no_hold():
    mod = _load()
    rig = Rig(mod)
    rig.sample("off")
    rig.down(now=1000.0)
    assert rig.tick(now=1001.49) == []
    actions = rig.up(now=1001.49)
    assert actions == [("screen", "on")]
    assert not any(a[0] == "ask_lock" for a in actions)


def test_release_after_a_hold_does_nothing():
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    assert rig.tick(now=1001.5) == [("ask_lock", "hold")]
    assert rig.lock(text="b false\n", now=1001.5) == [("menu", "show")]
    assert rig.up(now=1002.0) == []
    assert rig.pk.menu_open


def test_key_repeat_is_ignored():
    mod = _load()
    rig = Rig(mod)
    rig.sample("off")
    rig.down(now=1000.0)
    assert rig.repeat(now=1000.1) == []
    assert rig.repeat(now=1001.0) == []
    assert rig.up(now=1001.4) == [("screen", "on")]


def test_second_device_during_a_press_starts_no_second_hold():
    mod = _load()
    rig = Rig(mod)
    rig.down(device="event0", now=1000.0)
    rig.down(device="event1", now=1000.5)
    actions = rig.tick(now=1001.5)
    assert actions == [("ask_lock", "hold")], actions
    assert rig.up(device="event1", now=1002.0) == []
    assert rig.up(device="event0", now=1002.5) == []
    assert rig.lock(text="b false\n", now=1001.5) == [("menu", "show")]
    assert rig.pk.menu_open


def test_device_lost_while_held_cancels_the_press():
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    assert rig.gone(now=1001.0) == []
    assert rig.tick(now=1002.5) == []
    assert not rig.pk.hold_done


def test_1_49_seconds_is_a_tap():
    mod = _load()
    rig = Rig(mod)
    rig.sample("off")
    rig.down(now=1000.0)
    assert rig.tick(now=1001.49) == []
    assert rig.up(now=1001.49) == [("screen", "on")]
    assert not rig.pk.hold_done


def test_tap_after_a_hold_detected_on_release_is_not_swallowed():
    mod = _load()
    rig = Rig(mod)
    assert rig.down(now=1000.0) == []
    # the long press returns nothing on release: the hold is asked while the
    # key is still down, never when it comes up (tsk-zn5z3x defect 3)
    assert rig.up(now=1002.0) == []
    assert rig.down(now=1003.0) == []
    # a tap right after it still switches the screen
    assert rig.up(now=1003.2) == [("screen", "on")]


def test_1_5_seconds_is_a_hold():
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    assert rig.tick(now=1001.5) == [("ask_lock", "hold")]
    assert rig.up(now=1001.5) == []
    assert rig.lock(text="b true\n", now=1001.5) == []


def test_menu_open_then_locked_hides():
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    assert rig.tick(now=1001.5) == [("ask_lock", "hold")]
    assert rig.lock(text="b false\n", now=1001.5) == [("menu", "show")]
    assert rig.pk.menu_open
    assert rig.pk.next_lock == 1002.0
    assert rig.tick(now=1002.0) == [("ask_lock", "recheck")]
    # a locked recheck hides but does NOT close the menu: only menu_state()
    # ends the rechecks (the mirror case), so a menu still opening keeps being
    # hidden until its status answer says otherwise
    assert rig.lock(text="b true\n", now=1002.0, reason="recheck") == [("menu", "hide"), ("menu_status",)]
    assert rig.pk.menu_open


def test_menu_stays_open_while_still_unlocked():
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    assert rig.tick(now=1001.5) == [("ask_lock", "hold")]
    assert rig.lock(text="b false\n", now=1001.5) == [("menu", "show")]
    assert rig.pk.menu_open
    assert rig.tick(now=1002.0) == [("ask_lock", "recheck")]
    # a recheck that is still unlocked asks the menu's own status, it does not
    # hide and it does not close the menu on its own (tsk-zn5z3x defect 4)
    assert rig.lock(text="b false\n", now=1002.0, reason="recheck") == [("menu_status",)]
    rig.pk.menu_state('{"open": true}', 1002.0)
    assert rig.pk.menu_open
    assert rig.pk.next_lock == 1002.5


# --- /proc/bus/input/devices parsing ---

def test_find_devices_by_capability(tmp_path):
    mod = _load()
    content = "\n".join([
        _device_block("AT keyboard", "kbd0 event0", ["3"], NO_POWER_KEY_WORDS),
        _device_block("Power button", "event1", ["3"], POWER_KEY_WORDS_3),
        _device_block("EV_SYN only", "event2", ["1"], POWER_KEY_WORDS_3),
        _device_block("No KEY_POWER", "event3", ["3"], NO_POWER_KEY_WORDS),
        _device_block("Two handlers", "kbd4 event4 event5", ["3"], POWER_KEY_WORDS_3),
    ]) + "\n"
    p = tmp_path / "devices"
    p.write_text(content)
    assert mod.find_devices(path=str(p)) == [
        "/dev/input/event1", "/dev/input/event4", "/dev/input/event5"]


def test_find_devices_reads_the_kernel_word_format(tmp_path):
    # tsk-zn5z3x defect 1: the kernel prints hex words of sizeof(long)*8 bits,
    # highest word first. The old code read hex bytes lowest first and found
    # no power key on a real device.
    mod = _load()
    content = "\n".join([
        _device_block("Power Button", "kbd event2", ["3"],
                      ["8000", "10000000000000", "0"]),
        _device_block("Power Button", "event3", ["3"],
                      ["10000000000000", "0"]),
        # a keyboard without KEY_POWER (bit 52 of word 1 cleared): not found
        _device_block("AT Keyboard", "kbd event4", ["3"], NO_POWER_KEY_WORDS),
    ]) + "\n"
    p = tmp_path / "devices"
    p.write_text(content)
    assert mod.find_devices(path=str(p)) == ["/dev/input/event2", "/dev/input/event3"]


def test_find_devices_missing_file(tmp_path):
    mod = _load()
    assert mod.find_devices(path=str(tmp_path / "does-not-exist")) == []


# --- the hold fires while the key is still down (one clock) ---

def test_run_hold_fires_while_the_key_is_down(tmp_path, monkeypatch):
    # tsk-zn5z3x defect 2: run() passed the event's wall-clock stamp to
    # key_down/key_up but time.monotonic() to tick(), so the hold never fired
    # while the key was down and only came on the release. One monotonic clock,
    # taken when the event is read, for every PowerKey call.
    mod = _load()
    fifo = tmp_path / "input-event"
    os.mkfifo(fifo)
    recorded = []
    press_written = []
    release_written = []

    def recorder(pk, action, now):
        recorded.append((action, time.monotonic()))
        return []

    monkeypatch.setattr(mod, "perform", recorder)

    def writer():
        # a press and a release exactly as the kernel writes them: struct
        # llHHi with a wall-clock timeval stamp
        with open(fifo, "wb", buffering=0) as f:
            stamp = time.time()
            press_written.append(time.monotonic())
            f.write(struct.pack("llHHi", int(stamp), int((stamp % 1) * 1e6),
                                mod.EV_KEY, mod.KEY_POWER, 1))
            time.sleep(2.0)
            release_written.append(time.monotonic())
            stamp = time.time()
            f.write(struct.pack("llHHi", int(stamp), int((stamp % 1) * 1e6),
                                mod.EV_KEY, mod.KEY_POWER, 0))

    t = threading.Thread(target=writer, daemon=True)
    t.start()
    mod.run([str(fifo)])
    t.join()

    holds = [(a, at) for a, at in recorded if a[0] == "ask_lock"]
    assert holds, "the hold must fire while the key is still down"
    action, at = holds[0]
    assert release_written, "the release must have been written"
    assert at < release_written[0], "ask_lock must be recorded before the release"
    dt = at - press_written[0]
    assert 1.4 <= dt <= 1.9, "hold fired %.2f s after the press, want 1.4-1.9" % dt


def test_late_release_opens_no_menu():
    # tsk-zn5z3x defect 3: a release of a long press opens nothing; the hold is
    # asked while the key is still down.
    mod = _load()
    rig = Rig(mod)
    assert rig.down(now=1000.0) == []
    # no tick in between
    assert rig.up(now=1002.0) == []
    assert not rig.pk.menu_open


# --- the menu opens again after the person closes it (tsk-zn5z3x defect 4) ---

def test_second_hold_shows_the_menu_again():
    mod = _load()
    # the person closed the menu between the holds: a status answer said so
    rig = Rig(mod)
    rig.down(now=1000.0)
    assert rig.tick(now=1001.5) == [("ask_lock", "hold")]
    assert rig.lock(text="b false\n", now=1001.5) == [("menu", "show")]
    assert rig.up(now=1002.0) == []
    assert rig.pk.menu_open
    assert rig.tick(now=1002.0) == [("ask_lock", "recheck")]
    assert rig.lock(text="b false\n", now=1002.0, reason="recheck") == [("menu_status",)]
    # the menu is seen open, then the person closes it: the rechecks end
    rig.pk.menu_state('{"open": true}', 1002.0)
    rig.pk.menu_state('{"open": false}', 1002.0)
    assert not rig.pk.menu_open
    # the second hold shows the menu again
    rig.down(now=1003.0)
    assert rig.tick(now=1004.5) == [("ask_lock", "hold")]
    assert rig.lock(text="b false\n", now=1004.5) == [("menu", "show")]
    assert rig.pk.menu_open
    # and again with no status answer in between: a hold always shows, show on
    # an open menu is harmless
    rig2 = Rig(mod)
    rig2.down(now=1000.0)
    rig2.tick(now=1001.5)
    rig2.lock(text="b false\n", now=1001.5)
    assert rig2.up(now=1002.0) == []
    assert rig2.pk.menu_open  # stale: nothing confirmed the menu closed
    rig2.down(now=1003.0)
    actions = rig2.tick(now=1004.5)
    assert ("ask_lock", "hold") in actions
    assert rig2.lock(text="b false\n", now=1004.5) == [("menu", "show")]
    assert rig2.pk.menu_open


def test_closed_menu_ends_the_rechecks():
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    rig.tick(now=1001.5)
    rig.lock(text="b false\n", now=1001.5)
    assert rig.pk.menu_open
    assert rig.tick(now=1002.0) == [("ask_lock", "recheck")]
    assert rig.lock(text="b false\n", now=1002.0, reason="recheck") == [("menu_status",)]
    # the menu is seen open, then only a JSON object whose "open" is exactly
    # false closes it
    rig.pk.menu_state('{"open": true}', 1002.0)
    rig.pk.menu_state('{"open": false}', 1002.0)
    assert not rig.pk.menu_open
    # the rechecks end: nothing more is scheduled
    assert rig.tick(now=1003.0) == []
    assert rig.tick(now=1005.0) == []


@pytest.mark.parametrize("text", [
    None, "", "   ", "[]", '{"open": true}', '{"open": "false"}', "garbage"])
def test_rechecks_do_not_end_without_closed_answer(text):
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    rig.tick(now=1001.5)
    rig.lock(text="b false\n", now=1001.5)
    assert rig.pk.menu_open
    assert rig.tick(now=1002.0) == [("ask_lock", "recheck")]
    rig.lock(text="b false\n", now=1002.0, reason="recheck")
    rig.pk.menu_state(text, 1002.0)
    assert rig.pk.menu_open, "a non-closed answer must keep the rechecks: %r" % (text,)
    assert rig.pk.next_lock == 1002.5
    assert rig.tick(now=1002.5) == [("ask_lock", "recheck")]


# --- the menu-open wait: a slow menu must not be closed by an early answer ---

def test_slow_menu_keeps_the_rechecks():
    # a menu that needs longer than 0.5 s to open answers {"open": false}
    # before it is up; that must not end the rechecks, or nothing would hide
    # the menu when the phone locks (the gap in the card)
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    assert rig.tick(now=1001.5) == [("ask_lock", "hold")]
    assert rig.lock(text="b false\n", now=1001.5) == [("menu", "show")]
    assert rig.pk.menu_open
    # the first recheck at 0.5 s after the show: still opening, still false
    assert rig.tick(now=1002.0) == [("ask_lock", "recheck")]
    assert rig.lock(text="b false\n", now=1002.0, reason="recheck") == [("menu_status",)]
    rig.pk.menu_state('{"open": false}', 1002.0)
    assert rig.pk.menu_open, 'an early {"open": false} must not end the rechecks'
    # and again at 1.0 s after the show: still rechecking
    assert rig.tick(now=1002.5) == [("ask_lock", "recheck")]
    assert rig.lock(text="b false\n", now=1002.5, reason="recheck") == [("menu_status",)]
    rig.pk.menu_state('{"open": false}', 1002.5)
    assert rig.pk.menu_open
    # the phone locks: the recheck hides and asks the menu's state, but does not
    # close the menu on its own (only menu_state() ends the rechecks), so a menu
    # still opening keeps getting hidden
    assert rig.tick(now=1003.0) == [("ask_lock", "recheck")]
    assert rig.lock(text="b true\n", now=1003.0, reason="recheck") == [("menu", "hide"), ("menu_status",)]
    assert rig.pk.menu_open


def test_menu_seen_open_then_closed_ends_the_rechecks():
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    rig.tick(now=1001.5)
    rig.lock(text="b false\n", now=1001.5)
    assert rig.pk.menu_open
    assert rig.tick(now=1002.0) == [("ask_lock", "recheck")]
    assert rig.lock(text="b false\n", now=1002.0, reason="recheck") == [("menu_status",)]
    # the menu is seen open, then the person closes it
    rig.pk.menu_state('{"open": true}', 1002.0)
    assert rig.pk.menu_open
    rig.pk.menu_state('{"open": false}', 1002.0)
    assert not rig.pk.menu_open
    # the rechecks end
    assert rig.tick(now=1003.0) == []


def test_menu_that_never_opens_ends_after_the_wait():
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    rig.tick(now=1001.5)
    rig.lock(text="b false\n", now=1001.5)  # show at 1001.5
    assert rig.pk.menu_open
    # 9.5 s after the show, still inside the wait: {"open": false} does not end
    rig.pk.menu_state('{"open": false}', 1001.5 + 9.5)
    assert rig.pk.menu_open, "9.5 s after the show the wait is not over"
    assert rig.tick(now=1001.5 + 9.5) == [("ask_lock", "recheck")]
    # at 10 s or more after the show the wait is over: {"open": false} ends it
    rig.pk.menu_state('{"open": false}', 1001.5 + 10.0)
    assert not rig.pk.menu_open, "10 s after the show the menu must be considered gone"
    assert rig.tick(now=1001.5 + 10.0) == []


def test_second_show_starts_a_new_wait():
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    rig.tick(now=1001.5)
    rig.lock(text="b false\n", now=1001.5)  # first show at 1001.5
    rig.pk.menu_state('{"open": true}', 1002.0)  # seen open
    assert rig.pk.menu_open
    # a second hold shows again: a new wait starts, seen open is cleared
    rig.up(now=1002.5)
    rig.down(now=1003.0)
    actions = rig.tick(now=1004.5)
    assert ("ask_lock", "hold") in actions
    assert rig.lock(text="b false\n", now=1004.5) == [("menu", "show")]
    assert rig.pk.menu_open
    # 0.5 s later {"open": false} must not end the rechecks: the new wait runs
    rig.pk.menu_state('{"open": false}', 1005.0)
    assert rig.pk.menu_open, "a second show starts a new wait"
    assert rig.tick(now=1005.0) == [("ask_lock", "recheck")]


# --- the mirror case: only menu_state() ends the rechecks (16544) ---

def test_lock_while_the_menu_is_opening_keeps_hiding():
    # a menu that needs 1.0 s to open and a phone that locks 0.3 s after the
    # show: the recheck at 0.5 s hides a menu that is not up yet, and that hide
    # must NOT end the rechecks, or the menu opens at 1.0 s on a locked phone
    # with nothing to hide it
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    assert rig.tick(now=1001.5) == [("ask_lock", "hold")]
    assert rig.lock(text="b false\n", now=1001.5) == [("menu", "show")]  # show at 1001.5
    assert rig.pk.menu_open
    # recheck at 0.5 s: the phone is locked, so hide AND ask the menu's state;
    # the menu is not up yet, so the hide must not close it
    assert rig.tick(now=1002.0) == [("ask_lock", "recheck")]
    assert rig.lock(text="b true\n", now=1002.0, reason="recheck") == [("menu", "hide"), ("menu_status",)]
    assert rig.pk.menu_open, "a locked recheck hides a menu still opening, it does not close it"
    # the menu's own answer is still false (opening): the rechecks go on
    rig.pk.menu_state('{"open": false}', 1002.0)
    assert rig.pk.menu_open
    # the next recheck hides again
    assert rig.tick(now=1002.5) == [("ask_lock", "recheck")]
    assert rig.lock(text="b true\n", now=1002.5, reason="recheck") == [("menu", "hide"), ("menu_status",)]
    assert rig.pk.menu_open
    # 10 s after the show the wait is over: {"open": false} ends the rechecks
    rig.pk.menu_state('{"open": false}', 1001.5 + 10.0)
    assert not rig.pk.menu_open, "10 s after the show the menu is considered gone"
    assert rig.tick(now=1001.5 + 10.0) == []


def test_hide_of_an_open_menu_ends_the_rechecks():
    # a menu that is up and a phone that locks: the hide is sent, the menu's own
    # answer then says it is closed, and only that answer ends the rechecks
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    rig.tick(now=1001.5)
    rig.lock(text="b false\n", now=1001.5)  # show at 1001.5
    assert rig.pk.menu_open
    assert rig.tick(now=1002.0) == [("ask_lock", "recheck")]
    # the phone is locked: hide and ask the menu's state
    assert rig.lock(text="b true\n", now=1002.0, reason="recheck") == [("menu", "hide"), ("menu_status",)]
    assert rig.pk.menu_open
    # the menu was seen open, then its answer says closed: only then the
    # rechecks end
    rig.pk.menu_state('{"open": true}', 1002.0)
    rig.pk.menu_state('{"open": false}', 1002.0)
    assert not rig.pk.menu_open
    assert rig.tick(now=1003.0) == []


def test_hide_that_did_not_work_is_repeated():
    # a hide of a menu that does not close it: the rechecks go on and hide again
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    rig.tick(now=1001.5)
    rig.lock(text="b false\n", now=1001.5)
    assert rig.pk.menu_open
    # a locked recheck: hide and ask
    assert rig.tick(now=1002.0) == [("ask_lock", "recheck")]
    assert rig.lock(text="b true\n", now=1002.0, reason="recheck") == [("menu", "hide"), ("menu_status",)]
    # the menu is still open after the hide: the rechecks go on
    rig.pk.menu_state('{"open": true}', 1002.0)
    assert rig.pk.menu_open
    assert rig.tick(now=1002.5) == [("ask_lock", "recheck")]
    assert rig.lock(text="b true\n", now=1002.5, reason="recheck") == [("menu", "hide"), ("menu_status",)]
    assert rig.pk.menu_open


def test_locked_hold_on_an_open_menu_keeps_hiding():
    # a hold while the menu is open and the phone is locked: the same two
    # actions, and menu_open stays True (only menu_state() closes it)
    mod = _load()
    rig = Rig(mod)
    rig.down(now=1000.0)
    rig.tick(now=1001.5)
    rig.lock(text="b false\n", now=1001.5)
    assert rig.pk.menu_open
    # a second hold while the menu is open, the phone is locked: hide and ask,
    # menu_open stays True
    rig.up(now=1002.5)
    rig.down(now=1003.0)
    actions = rig.tick(now=1004.5)
    assert ("ask_lock", "hold") in actions
    assert rig.lock(text="b true\n", now=1004.5) == [("menu", "hide"), ("menu_status",)]
    assert rig.pk.menu_open, "a locked hold on an open menu hides it but keeps the rechecks"


# --- panel_state (same sysfs reading as taos-screen-guard) ---

@pytest.mark.parametrize("connectors, state", [
    ([("card0-DSI-1", "On", "connected")], "on"),
    ([("card0-DSI-1", "Off", "connected")], "off"),
    ([("card0-DSI-1", "Off", "connected"), ("card0-Writeback-1", "On", "unknown")], "off"),
    ([("card0-DSI-1", "On", "connected"), ("card0-Writeback-1", "On", "unknown")], "on"),
    ([("card0-DSI-1", "Off", "connected"), ("card0-DP-1", "On", "disconnected")], "off"),
    ([("card0-Writeback-1", "On", "unknown")], None),
    ([("card0-DSI-1", "", "connected")], None),
    ([], None),
])
def test_panel_state(tmp_path, connectors, state):
    mod = _load()
    for name, dpms, status in connectors:
        d = tmp_path / "drm" / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "status").write_text(status + "\n")
        (d / "dpms").write_text(dpms + "\n")
    mod.DRM_DPMS_GLOB = str(tmp_path / "drm" / "*" / "dpms")
    assert mod.panel_state() == state


# --- busctl lock-state parsing ---

def _run_stub(monkeypatch, mod, out=None, exc=None):
    def fake_run(argv, **kw):
        if exc is not None:
            raise exc
        return subprocess.CompletedProcess(argv, 0, out or "", "")
    monkeypatch.setattr(mod.subprocess, "run", fake_run)


def test_ask_lock_state_false_is_unlocked(monkeypatch):
    mod = _load()
    _run_stub(monkeypatch, mod, out="b false\n")
    assert mod.ask_lock_state() == "b false"


def test_ask_lock_state_failures_are_none(monkeypatch):
    mod = _load()
    _run_stub(monkeypatch, mod, out="b true\n")
    assert mod.ask_lock_state() == "b true"
    _run_stub(monkeypatch, mod, out="")
    assert mod.ask_lock_state() == ""
    for exc in [
        subprocess.TimeoutExpired("busctl", 3),
        FileNotFoundError("busctl"),
        OSError("down")]:
        _run_stub(monkeypatch, mod, out=None, exc=exc)
        assert mod.ask_lock_state() is None, exc


# --- no readable device: say so once, exit 1 ---

def test_no_readable_device_exits_one(tmp_path, capsys):
    p = tmp_path / "devices"
    p.write_text("")
    env = {"TAOS_POWER_KEY_INPUT_DEVICES": str(p)}
    mod = _load(env)
    r = subprocess.run(
        [sys.executable, str(SCRIPT)],
        env={**os.environ, **env},
        capture_output=True, text=True, timeout=30, check=False)
    assert r.returncode == 1
    assert "KEY_POWER" in (r.stderr + r.stdout)


# --- tsk-uubqb5: no command may stop the key ---

def _hanging(tmp_path, monkeypatch, mod):
    p = tmp_path / "hangs"
    p.write_text("#!/bin/sh\nexec sleep 30\n")
    p.chmod(0o755)
    return str(p)


def test_run_command_gives_up_on_a_hanging_command(tmp_path, monkeypatch, capsys):
    mod = _load()
    cmd = _hanging(tmp_path, monkeypatch, mod)
    t = time.monotonic()
    assert mod.run_command([cmd, "--off"], 0.3) is False
    assert time.monotonic() - t < 5
    err = capsys.readouterr().err.splitlines()
    assert len(err) == 1 and "hangs" in err[0]
    assert mod.run_command(["true"], 0.3) is True


def test_guard_and_menu_hide_have_different_limits(tmp_path, monkeypatch):
    # Card round 2, point 2: the guard's room is the whole switch (the one lock
    # limit + one kscreen-doctor call + slack), the menu's hide is the README's
    # 3 s. run_command must give each its own limit, so a hang in one never
    # takes the limit of the other.
    mod = _load()
    assert mod.GUARD_TIMEOUT == (mod.GUARD_LOCK_WAIT_SECONDS
                                 + mod.KSCREEN_DOCTOR_TIMEOUT
                                 + mod.GUARD_SLACK_SECONDS)
    assert mod.GUARD_TIMEOUT == 3 + 10 + 2
    assert mod.MENU_HIDE_TIMEOUT == 3
    seen = []
    real_run = mod.subprocess.run

    def spy(argv, **kw):
        seen.append((list(argv), kw.get("timeout")))
        return real_run(argv, **kw)

    monkeypatch.setattr(mod.subprocess, "run", spy)
    mod.perform(mod.PowerKey(), ("screen", "off"), 1000.0)
    mod.perform(mod.PowerKey(), ("menu", "hide"), 1000.0)
    guard_t = [t for a, t in seen if a[0] == mod.SCREEN_GUARD]
    menu_t = [t for a, t in seen if a[0] == mod.POWER_MENU]
    assert guard_t == [mod.GUARD_TIMEOUT], guard_t
    assert menu_t == [mod.MENU_HIDE_TIMEOUT], menu_t


def test_a_hanging_screen_guard_does_not_stop_the_key(tmp_path, monkeypatch):
    mod = _load()
    monkeypatch.setattr(mod, "GUARD_TIMEOUT", 0.3)
    monkeypatch.setattr(mod, "SCREEN_GUARD", _hanging(tmp_path, monkeypatch, mod))
    t = time.monotonic()
    assert mod.perform(mod.PowerKey(), ("screen", "off"), 1000.0) == []
    assert time.monotonic() - t < 5


def test_a_hanging_menu_hide_does_not_stop_the_key(tmp_path, monkeypatch):
    mod = _load()
    monkeypatch.setattr(mod, "MENU_HIDE_TIMEOUT", 0.3)
    monkeypatch.setattr(mod, "POWER_MENU", _hanging(tmp_path, monkeypatch, mod))
    t = time.monotonic()
    assert mod.perform(mod.PowerKey(), ("menu", "hide"), 1000.0) == []
    assert time.monotonic() - t < 5


def test_a_menu_that_is_not_there_ends_the_rechecks(tmp_path, monkeypatch):
    mod = _load()
    monkeypatch.setattr(mod, "POWER_MENU", str(tmp_path / "missing"))
    pk = mod.PowerKey()
    assert pk.lock_state("b false", 1000.0) == [("menu", "show")]
    assert mod.perform(pk, ("menu", "show"), 1000.0) == []
    assert pk.menu_open is False
    pk.panel_sample("on", 1001.0)
    pk.key_down("a", 1001.0)
    assert pk.key_up("a", 1001.2) == [("screen", "off")], "a tap still works"


def test_device_lost_after_the_hold_resets_it():
    mod = _load()
    pk = mod.PowerKey()
    pk.key_down("a", 1000.0)
    assert ("ask_lock", "hold") in pk.tick(1001.5)
    pk.device_gone("a", 1001.6)
    assert pk.hold_done is False
    pk.key_down("a", 1002.0)
    assert ("ask_lock", "hold") in pk.tick(1003.5)


# --- tsk-i5lhys: a tap ends locked AND dark; a slow lock does not kill the guard ---

def _guard_rig(tmp_path, lock_delay=0.0, lock_hang=False,
               kdoctor_delay=0.0, kdoctor_hang=False, bus_hang=False):
    """The real taos-screen-guard + stub busctl/kscreen-doctor for a tap test.

    busctl answers GetActive `b false` until lock_delay seconds have passed,
    then `b true`; the Lock call sets the locked flag. kscreen-doctor --dpms
    off flips the panel node to Off and logs the order. Returns (guard_path,
    env, busctl_log, dpms_file). No real busctl, systemctl or DRM.

    The hang/slow knobs model the owner's measurement (card round 2): bus_hang
    makes every busctl call `sleep 60`; lock_hang makes the Lock call `sleep 60`
    and never set the locked flag; kdoctor_hang makes kscreen-doctor `sleep 60`;
    kdoctor_delay makes every kscreen-doctor call take that many seconds.
    """
    log_file = tmp_path / "busctl.log"
    busctl = tmp_path / "busctl"
    # the hang stubs exec sleep: the sleep replaces the stub shell, so when the
    # guard kills the stub at the limit the sleep dies with it and no orphan is
    # left behind (a plain `sleep 60` would survive as a child of init and out
    # live the test). bus_hang hangs every busctl call, as the owner measured.
    bus_sleep = "exec sleep 60" if bus_hang else "true"
    lock_sleep = "exec sleep 60" if (lock_hang or bus_hang) else ("sleep %s" % lock_delay)
    busctl.write_text(
        "#!/bin/sh\n"
        "echo \"$*\" >> %s\n"
        "case \"$*\" in\n"
        "  *GetActive*)\n"
        "    %s\n"
        "    if [ -f %s/locked ]; then echo 'b true'; else echo 'b false'; fi\n"
        "    ;;\n"
        "  *Lock*)\n"
        "    %s\n"
        "    %s\n"
        "    touch %s/locked\n"
        "    ;;\n"
        "esac\n"
        "exit 0\n" % (log_file, bus_sleep, tmp_path, lock_sleep,
                      ("true" if lock_hang else "true"), tmp_path))
    busctl.chmod(0o755)

    guard = HERE.parent / "bin" / "taos-screen-guard"
    dpms = tmp_path / "dpms"
    dpms.write_text("On\n")

    kdoctor = tmp_path / "kscreen-doctor"
    kd_sleep = "exec sleep 60" if kdoctor_hang else ("sleep %s" % kdoctor_delay)
    kdoctor.write_text(
        "#!/bin/sh\n"
        "echo \"$*\" >> %s\n"
        "%s\n"
        "case \"$*\" in\n"
        "  *off*) printf 'Off\\n' > %s ;;\n"
        "  *on*) printf 'On\\n' > %s ;;\n"
        "esac\n"
        "exit 0\n" % (tmp_path / "kdoctor.log", kd_sleep, dpms, dpms))
    kdoctor.chmod(0o755)

    env = {
        "XDG_RUNTIME_DIR": str(tmp_path),
        "TAOS_SCREEN_GUARD_BUSCTL": str(busctl),
        "TAOS_SCREEN_GUARD_KSCREEN_DOCTOR": str(kdoctor),
        "TAOS_SCREEN_GUARD_DRM_DPMS_GLOB": str(dpms),
        "TAOS_SCREEN_GUARD_LOCK_WAIT": "3",
        "TAOS_SCREEN_GUARD_LOCK_POLL": "0.05",
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    }
    return str(guard), env, str(log_file), str(dpms)


def _tap_off(mod, now0=1000.0):
    """A tap on the power key with the panel lit: down + up = screen off."""
    pk = mod.PowerKey()
    pk.panel_sample("on", now0)
    pk.key_down("event0", now0)
    return pk.key_up("event0", now0 + 0.3)


def _perform_screen_off(mod, guard, genv):
    """Run one tap (screen off) through the key's own perform + run_command,
    with the real guard as a subprocess (card round 2, point 7)."""
    mod.SCREEN_GUARD = guard
    mod.GUARD_ENV = genv
    # run_command must hand the guard's environment down, so the stub busctl and
    # kscreen-doctor are the ones the guard uses.
    real_popen_run = mod.subprocess.run

    def run_with_env(argv, **kw):
        return real_popen_run(argv, env={**os.environ, **genv}, **kw)

    mod.subprocess.run = run_with_env
    try:
        pk = mod.PowerKey()
        pk.panel_sample("on", 1000.0)
        pk.key_down("event0", 1000.0)
        actions = pk.key_up("event0", 1000.3)
        for action in actions:
            mod.perform(pk, action, 1000.3)
        return actions
    finally:
        mod.subprocess.run = real_popen_run


def test_tap_ends_locked_and_dark(tmp_path):
    # RED on main: base relock() returns early when the session is unlocked, so
    # the tap (panel off) never locks. The card: a phone that goes dark must be
    # locked, at once. The tap runs through the key's own perform + run_command
    # (card round 2, point 7), so the key's limit is the one under test.
    mod = _load()
    guard, genv, busctl_log, dpms = _guard_rig(tmp_path, lock_delay=0.0)
    actions = _perform_screen_off(mod, guard, genv)
    assert actions == [("screen", "off")], "a tap on a lit panel turns it off"
    bus = open(busctl_log).read()
    assert "Lock" in bus, "the switch-off must ask for the lock, unlocked too"
    assert open(dpms).read().strip() == "Off", "the panel must be off"
    # the session ended locked: the stub's Lock call set the locked marker, which
    # is what makes GetActive answer `b true` from then on
    assert (tmp_path / "locked").exists(), "the session must end locked"


def test_slow_lock_does_not_kill_the_guard(tmp_path):
    # RED on main: the key's guard limit was 3 s (COMMAND_TIMEOUT = 3) and killed
    # the guard mid-switch, leaving the panel in the wrong state (the owner
    # measured this on the phone). The guard now needs room for the whole switch:
    # a slow (2 s) lock AND a slow kscreen-doctor (2 s) together take ~4 s, over
    # the old 3 s limit. The tap runs through the key's perform + run_command
    # (point 7), so this test is RED with the old 3 s limit (the guard is killed,
    # the panel stays On) and GREEN with the new one (the panel is Off).
    mod = _load()
    assert mod.GUARD_TIMEOUT > 3, (
        "the guard now locks for up to 3 s plus a panel switch, so it needs room "
        "past 3 s; the old COMMAND_TIMEOUT = 3 killed it mid-switch")
    guard, genv, busctl_log, dpms = _guard_rig(tmp_path, lock_delay=2.0,
                                               kdoctor_delay=2.0)
    t0 = time.monotonic()
    _perform_screen_off(mod, guard, genv)
    elapsed = time.monotonic() - t0
    assert open(dpms).read().strip() == "Off", (
        "the guard must finish the switch, not be killed mid-way (the panel is Off)")
    assert (tmp_path / "locked").exists(), "the 2 s lock must have finished"
    assert elapsed < 20, "the guard must not hang"


def test_hanging_bus_never_leaves_the_phone_dark(tmp_path):
    # The owner measured, with the real guard and key and busctl = `sleep 60`:
    # --off took 8.1 s and, with a kscreen-doctor that needs 3 s, the key killed
    # the guard at 15 s and THE PHONE STAYED DARK. That must never happen. With a
    # bus that never answers and a kscreen-doctor that needs 3 s, a tap (off)
    # still ends dark within the guard's room, and a tap (on) still ends lit.
    mod = _load()
    # --off: bus hangs, kscreen-doctor needs 3 s -> the panel is dark
    guard, genv, busctl_log, dpms = _guard_rig(
        tmp_path, bus_hang=True, kdoctor_delay=3.0)
    t0 = time.monotonic()
    _perform_screen_off(mod, guard, genv)
    elapsed = time.monotonic() - t0
    assert open(dpms).read().strip() == "Off", "the panel must be dark"
    assert elapsed < mod.GUARD_TIMEOUT + 5, (
        "a hanging bus must not leave the phone dark past the guard's room: %r"
        % elapsed)
    # --on: bus hangs, kscreen-doctor needs 3 s -> the panel is lit. The stub
    # kscreen-doctor writes to the one dpms node it was built with, so the panel
    # is set dark first and the same node is read back.
    open(dpms, "w").write("Off\n")
    pk = mod.PowerKey()
    pk.panel_sample("off", 1000.0)
    pk.key_down("event0", 1000.0)
    actions = pk.key_up("event0", 1000.3)
    real_run = mod.subprocess.run
    mod.subprocess.run = _with_env(real_run, genv)
    try:
        for action in actions:
            mod.perform(pk, action, 1000.3)
    finally:
        mod.subprocess.run = real_run
    assert open(dpms).read().strip() == "On", "the panel must be lit"


def _with_env(real_run, genv):
    def run_with_env(argv, **kw):
        kw["env"] = {**os.environ, **genv}
        return real_run(argv, **kw)
    return run_with_env


def test_on_never_unlocks(tmp_path):
    # --on never calls Lock or an unlock when the session IS locked; when it is
    # still unlocked it asks once more (the review's rule) but never unlocks.
    mod = _load()
    guard, genv, busctl_log, dpms = _guard_rig(tmp_path, lock_delay=0.0)
    import subprocess as _sp
    # locked session: no Lock call on --on
    (tmp_path / "locked").write_text("")
    open(dpms, "w").write("Off\n")
    open(busctl_log, "w").write("")
    r = _sp.run([sys.executable, guard, "--on"], env={**os.environ, **genv},
                capture_output=True, text=True, timeout=30)
    assert r.returncode == 0
    assert "Lock" not in open(busctl_log).read(), "--on must not call Lock when locked"
