"""tsk-qdfpc4: taos-screen-boot moves the boot choice between the two screen units.

The order is the point: at every moment at least one of taos-screen.service and
taos-kiosk.service stays enabled. A stub systemctl keeps the enabled state in a
file (enable and disable change it, is-enabled reads it) and logs every call, so
the tests can replay the log and check that no step ever left both units off.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parents[0] / "bin" / "taos-screen-boot"

# TAOS_ROOT counts only when the program does not run as root, so the tests that
# run the script as a subprocess skip when pytest itself runs as root (the
# product rule). CI runs the suite as a normal user, so they run there.
needs_no_root = pytest.mark.skipif(
    os.geteuid() == 0, reason="TAOS_ROOT counts only when not root")

# The stub systemctl KEEPS state in a file (one "unit enabled" line per enabled
# unit) and logs every call as one line. enable adds a unit, disable removes it,
# is-enabled greps for the unit asked, show -p LoadState answers from a per-unit
# env so a test can say a unit is not loaded.
SYSTEMCTL_STUB = """#!/bin/sh
printf "%s\\n" "$*" >> "$TAOS_TEST_SYSTEMCTL_LOG"
state_file="$TAOS_TEST_STATE"
unit=""
for a in "$@"; do case "$a" in *.service) unit="$a" ;; esac; done
case "$1" in
    enable)
        grep -vx "$unit enabled" "$state_file" 2>/dev/null > "$state_file.new"
        printf "%s enabled\\n" "$unit" >> "$state_file.new"
        mv "$state_file.new" "$state_file" ;;
    disable)
        if [ -n "$TAOS_TEST_KEEP" ] && [ -f "$TAOS_TEST_KEEP/$unit" ]; then
            exit 0
        fi
        grep -vx "$unit enabled" "$state_file" 2>/dev/null > "$state_file.new"
        mv "$state_file.new" "$state_file" ;;
    is-enabled)
        if grep -qx "$unit enabled" "$state_file" 2>/dev/null; then
            echo enabled; exit 0
        fi
        echo disabled; exit 1 ;;
    show)
        # show -p LoadState --value <unit>: answer from a per-unit file
        # TAOS_TEST_LOADDIR/<unit>; default loaded when the file is absent.
        if [ -n "$TAOS_TEST_LOADDIR" ] && [ -f "$TAOS_TEST_LOADDIR/$unit" ]; then
            cat "$TAOS_TEST_LOADDIR/$unit"
        else
            echo loaded
        fi ;;
esac
exit 0
"""


class Rig:
    """A root under tmp_path, a stateful stub systemctl, the screen file set."""

    def __init__(self, tmp_path, screen="kiosk", *,
                 service=True, start=True, set_bin=True):
        self.dir = tmp_path
        self.root = tmp_path / "root"
        (self.root / "etc/systemd/system").mkdir(parents=True)
        (self.root / "usr/local/bin").mkdir(parents=True)
        (self.root / "var/lib/taos").mkdir(parents=True)
        if service:
            (self.root / "etc/systemd/system/taos-screen.service").write_text("[Unit]\n")
        if start:
            (self.root / "usr/local/bin/taos-screen-start").write_text("#!/bin/sh\n")
        if set_bin:
            (self.root / "usr/local/bin/taos-screen-set").write_text("#!/bin/sh\n")
        if screen is not None:
            (self.root / "var/lib/taos/screen").write_text(screen + "\n")
        self.state = tmp_path / "unit.state"
        self.systemctl_log = tmp_path / "systemctl.log"
        self.loaddir = tmp_path / "loaddir"
        self.loaddir.mkdir()
        self.disable_faildir = tmp_path / "disable-faildir"
        self.disable_faildir.mkdir()
        self.bindir = tmp_path / "stub-bin"
        self.bindir.mkdir()
        systemctl = self.bindir / "systemctl"
        systemctl.write_text(SYSTEMCTL_STUB)
        systemctl.chmod(0o755)

    def env(self, **extra):
        e = dict(os.environ)
        e["PATH"] = str(self.bindir) + os.pathsep + e.get("PATH", "")
        e["TAOS_ROOT"] = str(self.root)
        e["TAOS_TEST_STATE"] = str(self.state)
        e["TAOS_TEST_SYSTEMCTL_LOG"] = str(self.systemctl_log)
        e["TAOS_TEST_LOADDIR"] = str(self.loaddir)
        e["TAOS_TEST_KEEP"] = str(self.disable_faildir)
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

    def calls(self):
        if not self.systemctl_log.exists():
            return []
        return self.systemctl_log.read_text().splitlines()

    def enable_disable_calls(self):
        return [c for c in self.calls()
                if c.startswith(("enable ", "disable "))]

    def state_units(self):
        """The units the state file says are enabled right now."""
        if not self.state.exists():
            return set()
        return {line.split()[0] for line in self.state.read_text().splitlines() if line.strip()}


def set_state(rig, *units):
    """Put the stub systemctl into a given enabled state."""
    rig.state.write_text("".join("%s enabled\n" % u for u in units))


@pytest.fixture
def rig(tmp_path):
    return Rig


# 1. on from kiosk: screen on, kiosk off; the log shows enable before disable.
@needs_no_root
def test_on_from_kiosk_enables_screen_then_disables_kiosk(tmp_path):
    r = Rig(tmp_path, screen="kiosk")
    set_state(r, "taos-kiosk.service")
    done = r.run("on")
    assert done.returncode == 0, done.stderr
    assert r.enable_disable_calls() == [
        "enable taos-screen.service", "disable taos-kiosk.service"]
    assert r.state_units() == {"taos-screen.service"}


# 2. off from screen: kiosk on, screen off; same order.
@needs_no_root
def test_off_from_screen_enables_kiosk_then_disables_screen(tmp_path):
    r = Rig(tmp_path, screen="native")
    set_state(r, "taos-screen.service")
    done = r.run("off")
    assert done.returncode == 0, done.stderr
    assert r.enable_disable_calls() == [
        "enable taos-kiosk.service", "disable taos-screen.service"]
    assert r.state_units() == {"taos-kiosk.service"}


# 3. After EVERY single logged call, in both directions, at least one of the
# two is on (replay the log). This is the safety invariant the order exists for.
@needs_no_root
def test_every_step_leaves_at_least_one_unit_on(tmp_path):
    for screen, command, start in (
            ("kiosk", "on", ("taos-kiosk.service",)),
            ("native", "off", ("taos-screen.service",))):
        r = Rig(tmp_path / screen, screen=screen)
        set_state(r, *start)
        done = r.run(command)
        assert done.returncode == 0, done.stderr
        # Replay: walk the log, applying enable/disable to a live state set, and
        # after every call at least one of the two units must be enabled.
        live = set(start)
        two = {"taos-screen.service", "taos-kiosk.service"}
        for call in r.enable_disable_calls():
            verb, unit = call.split()
            if verb == "enable":
                live.add(unit)
            else:
                live.discard(unit)
            assert live & two, (
                "after %r neither unit was enabled: a power cut now would boot "
                "a dark phone" % call)


# 4. enable fails: the other unit is untouched, exit 1. enable exits 0 but
# is-enabled still says disabled: the other unit is untouched, exit 1.
@needs_no_root
def test_enable_fails_leaves_the_other_unit_untouched(tmp_path):
    r = Rig(tmp_path / "a", screen="kiosk")
    set_state(r, "taos-kiosk.service")
    # A stub that refuses the enable of the screen unit.
    (r.bindir / "systemctl").write_text(SYSTEMCTL_STUB.replace(
        '    enable)\n        grep -vx',
        '    enable)\n        [ "$unit" = taos-screen.service ] && exit 1\n'
        '        grep -vx'))
    done = r.run("on")
    assert done.returncode == 1
    assert "disable" not in " ".join(r.enable_disable_calls())
    assert r.state_units() == {"taos-kiosk.service"}


@needs_no_root
def test_enable_says_ok_but_not_enabled_leaves_the_other_untouched(tmp_path):
    r = Rig(tmp_path / "b", screen="kiosk")
    set_state(r, "taos-kiosk.service")
    # enable exits 0 but the state file is NOT written, so is-enabled says disabled.
    (r.bindir / "systemctl").write_text(SYSTEMCTL_STUB.replace(
        '    enable)\n        grep -vx "$unit enabled" "$state_file" 2>/dev/null > "$state_file.new"\n'
        '        printf "%s enabled\\n" "$unit" >> "$state_file.new"\n'
        '        mv "$state_file.new" "$state_file" ;;',
        '    enable)\n        exit 0 ;;'))
    done = r.run("on")
    assert done.returncode == 1
    assert "disable" not in " ".join(r.enable_disable_calls())
    assert r.state_units() == {"taos-kiosk.service"}


# 5. disable fails: exit 1, both on, and the text says so.
@needs_no_root
def test_disable_fails_leaves_both_on_and_says_so(tmp_path):
    r = Rig(tmp_path, screen="kiosk")
    set_state(r, "taos-kiosk.service")
    (r.bindir / "systemctl").write_text(SYSTEMCTL_STUB.replace(
        '    disable)\n'
        '        if [ -n "$TAOS_TEST_KEEP" ] && [ -f "$TAOS_TEST_KEEP/$unit" ]; then\n'
        '            exit 0\n'
        '        fi\n'
        '        grep -vx "$unit enabled" "$state_file" 2>/dev/null > "$state_file.new"\n'
        '        mv "$state_file.new" "$state_file" ;;',
        '    disable)\n        exit 1 ;;'))
    done = r.run("on")
    assert done.returncode == 1
    # The screen unit was enabled and the kiosk disable failed: both are on.
    assert r.state_units() == {"taos-screen.service", "taos-kiosk.service"}
    assert "both are on" in done.stderr


# 6. on with a missing, empty or unknown setting, with each of the three files
# missing, and with the named unit not loaded: exit 1, no enable/disable logged.
@needs_no_root
@pytest.mark.parametrize("screen", [None, "", "banana"])
def test_on_with_a_bad_setting_changes_nothing(tmp_path, screen):
    r = Rig(tmp_path / str(screen), screen=screen)
    set_state(r, "taos-kiosk.service")
    done = r.run("on")
    assert done.returncode == 1
    assert r.enable_disable_calls() == []


@needs_no_root
@pytest.mark.parametrize("missing", ["service", "start", "set_bin"])
def test_on_with_a_missing_file_changes_nothing(tmp_path, missing):
    kwargs = {"service": True, "start": True, "set_bin": True}
    kwargs[missing] = False
    r = Rig(tmp_path / missing, screen="kiosk", **kwargs)
    set_state(r, "taos-kiosk.service")
    done = r.run("on")
    assert done.returncode == 1
    assert r.enable_disable_calls() == []


@needs_no_root
@pytest.mark.parametrize("setting,unit", [
    ("kiosk", "taos-kiosk.service"), ("native", "taos-mobile.service"),
    ("native-once", "taos-mobile.service"), ("status", "taos-status.service")])
def test_on_with_the_named_unit_not_loaded_changes_nothing(tmp_path, setting, unit):
    r = Rig(tmp_path / setting, screen=setting)
    set_state(r, "taos-kiosk.service")
    (r.loaddir / unit).write_text("not-found\n")
    done = r.run("on")
    assert done.returncode == 1
    assert r.enable_disable_calls() == []


# 7. Twice on and twice off: safe and ends the same.
@needs_no_root
def test_twice_on_ends_the_same(tmp_path):
    r = Rig(tmp_path, screen="kiosk")
    set_state(r, "taos-kiosk.service")
    first = r.run("on")
    assert first.returncode == 0, first.stderr
    after_first = r.state_units()
    second = r.run("on")
    assert second.returncode == 0, second.stderr
    assert r.state_units() == after_first == {"taos-screen.service"}


@needs_no_root
def test_twice_off_ends_the_same(tmp_path):
    r = Rig(tmp_path, screen="native")
    set_state(r, "taos-screen.service")
    first = r.run("off")
    assert first.returncode == 0, first.stderr
    after_first = r.state_units()
    second = r.run("off")
    assert second.returncode == 0, second.stderr
    assert r.state_units() == after_first == {"taos-kiosk.service"}


# 8. No call ever holds --now, start, stop, restart or isolate. Every logged
# call is split into words and compared as whole words: the first word must be
# one of enable, disable, is-enabled, show, and no word anywhere may be a
# forbidden one. The old check looked for " start" with a space in front, but
# a logged call BEGINS with "start", so it could not see that call at all.
@needs_no_root
def test_no_call_uses_now_start_stop_restart_or_isolate(tmp_path):
    allowed = ("enable", "disable", "is-enabled", "show")
    forbidden = ("--now", "start", "stop", "restart", "isolate")
    for command, start in (("on", ("taos-kiosk.service",)),
                           ("off", ("taos-screen.service",))):
        r = Rig(tmp_path / command, screen="kiosk" if command == "on" else "native")
        set_state(r, *start)
        r.run(command)
        for call in r.calls():
            words = call.split()
            assert words and words[0] in allowed, (
                "a systemctl call began with %r, not one of %s: %r"
                % (words[0] if words else "", "/".join(allowed), call))
            for word in words:
                assert word not in forbidden, (
                    "a systemctl call held the word %r: %r" % (word, call))


# 9. status: all four answers.
@needs_no_root
@pytest.mark.parametrize("units,word", [
    (("taos-screen.service",), "on"),
    (("taos-kiosk.service",), "off"),
    (("taos-screen.service", "taos-kiosk.service"), "both"),
    ((), "none"),
])
def test_status_answers(tmp_path, units, word):
    r = Rig(tmp_path / word)
    set_state(r, *units)
    done = r.run("status")
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == word
    # status changes nothing: no enable or disable was asked.
    assert r.enable_disable_calls() == []


# Bad arguments: exit 2.
@needs_no_root
@pytest.mark.parametrize("args", [(), ("on", "off"), ("banana",)])
def test_bad_arguments_exit_2(tmp_path, args):
    r = Rig(tmp_path / "args")
    done = r.run(*args)
    assert done.returncode == 2


# Fix round from the review of d9afc8e.


# Item 1, on: disable exits 0 but leaves the kiosk unit enabled. The program
# must read the word back after the disable and refuse, saying both are on.
@needs_no_root
def test_on_disable_says_ok_but_unit_stays_on_is_refused(tmp_path):
    r = Rig(tmp_path, screen="kiosk")
    set_state(r, "taos-kiosk.service")
    (r.disable_faildir / "taos-kiosk.service").write_text("")
    done = r.run("on")
    assert done.returncode == 1
    assert r.enable_disable_calls() == [
        "enable taos-screen.service", "disable taos-kiosk.service"]
    assert "both are on" in done.stderr


# Item 1, off: same, with the screen unit as the second step.
@needs_no_root
def test_off_disable_says_ok_but_unit_stays_on_is_refused(tmp_path):
    r = Rig(tmp_path, screen="native")
    set_state(r, "taos-screen.service")
    (r.disable_faildir / "taos-screen.service").write_text("")
    done = r.run("off")
    assert done.returncode == 1
    assert r.enable_disable_calls() == [
        "enable taos-kiosk.service", "disable taos-screen.service"]
    assert "both are on" in done.stderr


# Item 3: status when systemctl gives no word for one unit: one line on
# stderr, exit 1, nothing on stdout. The four answers stay as they are.
@needs_no_root
def test_status_with_no_answer_from_systemctl_is_an_error(tmp_path):
    r = Rig(tmp_path)
    set_state(r, "taos-kiosk.service")
    # The kiosk unit is enabled; the screen unit is not in the state file, and
    # the stub is patched to print no word and exit 1 for it: a systemctl that
    # does not answer.
    (r.bindir / "systemctl").write_text(SYSTEMCTL_STUB.replace(
        "        echo disabled; exit 1 ;;",
        "        exit 1 ;;"))
    done = r.run("status")
    assert done.returncode == 1
    assert done.stdout == ""
    assert done.stderr.strip() != ""


# Item 5: a damaged setting file (not valid UTF-8) is refused with the same
# line as an unknown word: exit 1, nothing changed.
@needs_no_root
def test_on_with_a_damaged_setting_file_changes_nothing(tmp_path):
    r = Rig(tmp_path, screen="kiosk")
    set_state(r, "taos-kiosk.service")
    (r.root / "var/lib/taos/screen").write_bytes(b"\xff\xfe\x00\x81")
    done = r.run("on")
    assert done.returncode == 1
    assert "the screen setting is missing, empty or unknown" in done.stderr
    assert r.enable_disable_calls() == []
