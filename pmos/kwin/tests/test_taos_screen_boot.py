"""tsk-qdfpc4: taos-screen-boot moves the boot choice between the two screen units.

The order is the point: at every moment at least one of taos-screen.service and
taos-kiosk.service stays enabled. A stub systemctl keeps the enabled state in a
file (enable and disable change it, is-enabled reads it) and logs every call, so
the tests can replay the log and check that no step ever left both units off.
"""
from __future__ import annotations

import fcntl
import os
import stat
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
# A word override file TAOS_TEST_WORDS/<verb>-<unit> makes this verb answer
# that word for that unit instead of the state file. It is used by the lock
# round tests (the enable word, the re-read after the sync).
word=""
code=0
have=0
if [ -n "$TAOS_TEST_WORDS" ] && [ -f "$TAOS_TEST_WORDS/$1-$unit" ]; then
    have=1
    word=$(cat "$TAOS_TEST_WORDS/$1-$unit")
    # An optional second line gives the exit code that does not match the word
    # (a `static` unit prints `static` and exits 0; a test can also pair a word
    # with a non-matching code). An empty word file means systemctl gives no
    # answer at all for this verb and unit.
    code=0
    if [ -s "$TAOS_TEST_WORDS/$1-$unit.code" ]; then
        code=$(cat "$TAOS_TEST_WORDS/$1-$unit.code")
    fi
fi
# A refuse file TAOS_TEST_REFUSE/<verb>-<unit> makes this verb exit 1 for this
# unit, after the call is logged.
if [ -n "$TAOS_TEST_REFUSE" ] && [ -f "$TAOS_TEST_REFUSE/$1-$unit" ]; then
    exit 1
fi
# An answer file TAOS_TEST_ANSWERS/<verb>-<n>-<unit> answers the n-th call of
# this verb for this unit; the counter file beside it counts the calls. Used
# for the f test (first enabled, second disabled).
n_file="$TAOS_TEST_ANSWERS/$1-$unit-n"
if [ -z "$word" ] && [ -n "$TAOS_TEST_ANSWERS" ]; then
    n=0
    [ -f "$n_file" ] && n=$(cat "$n_file")
    n=$((n + 1))
    printf "%s" "$n" > "$n_file"
    ans_file="$TAOS_TEST_ANSWERS/$1-$n-$unit"
    if [ -f "$ans_file" ]; then
        word=$(cat "$ans_file")
        have=1
    fi
fi
case "$1" in
    enable)
        if [ -n "$word" ]; then
            : # the override word stands in for the enable result
        else
            grep -vx "$unit enabled" "$state_file" 2>/dev/null > "$state_file.new"
            printf "%s enabled\\n" "$unit" >> "$state_file.new"
            mv "$state_file.new" "$state_file"
        fi ;;
    disable)
        if [ -n "$word" ]; then
            : # the override word stands in for the disable result
        elif [ -n "$TAOS_TEST_KEEP" ] && [ -f "$TAOS_TEST_KEEP/$unit" ]; then
            exit 0
        else
            grep -vx "$unit enabled" "$state_file" 2>/dev/null > "$state_file.new"
            mv "$state_file.new" "$state_file"
        fi ;;
    is-enabled)
        if [ "$have" = 1 ]; then
            printf '%s\n' "$word"; exit "$code"
        fi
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
        # `on` refuses unless the install finished: installed.list is a file and
        # txn/undo does not exist. The Rig is a finished install by default.
        (self.root / "var/lib/taos-native-session").mkdir(parents=True)
        (self.root / "var/lib/taos-native-session/installed.list").write_text("")
        self.state = tmp_path / "unit.state"
        self.systemctl_log = tmp_path / "systemctl.log"
        self.loaddir = tmp_path / "loaddir"
        self.loaddir.mkdir()
        self.disable_faildir = tmp_path / "disable-faildir"
        self.disable_faildir.mkdir()
        # The lock the program takes lives under /run through under(), so the
        # fake root needs a run folder (the real /run is not writable by the
        # test user). words/ and answers/ drive the stub's per-unit answers.
        (self.root / "run").mkdir()
        self.words = tmp_path / "words"
        self.words.mkdir()
        self.answers = tmp_path / "answers"
        self.answers.mkdir()
        self.refuse = tmp_path / "refuse"
        self.refuse.mkdir()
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
        e["TAOS_TEST_WORDS"] = str(self.words)
        e["TAOS_TEST_ANSWERS"] = str(self.answers)
        e["TAOS_TEST_REFUSE"] = str(self.refuse)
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

    def lock_path(self):
        """The lock file the program takes, under the fake root's run folder."""
        return self.root / "run" / "taos-screen-boot.lock"


def set_state(rig, *units):
    """Put the stub systemctl into a given enabled state."""
    rig.state.write_text("".join("%s enabled\n" % u for u in units))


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
    # The stub refuses the enable of the screen unit (exit 1, logged).
    (r.refuse / "enable-taos-screen.service").write_text("")
    done = r.run("on")
    assert done.returncode == 1
    assert "disable" not in " ".join(r.enable_disable_calls())
    assert r.state_units() == {"taos-kiosk.service"}


@needs_no_root
def test_enable_says_ok_but_not_enabled_leaves_the_other_untouched(tmp_path):
    r = Rig(tmp_path / "b", screen="kiosk")
    set_state(r, "taos-kiosk.service")
    # enable exits 0 but the state file is NOT written, so is-enabled says
    # disabled: the override word makes the stub's enable branch a no-op.
    (r.words / "enable-taos-screen.service").write_text("noop\n")
    done = r.run("on")
    assert done.returncode == 1
    assert "disable" not in " ".join(r.enable_disable_calls())
    assert r.state_units() == {"taos-kiosk.service"}


# 5. disable fails: exit 1, both on, and the text says so.
@needs_no_root
def test_disable_fails_leaves_both_on_and_says_so(tmp_path):
    r = Rig(tmp_path, screen="kiosk")
    set_state(r, "taos-kiosk.service")
    # The stub refuses the disable of the kiosk unit (exit 1, logged).
    (r.refuse / "disable-taos-kiosk.service").write_text("")
    done = r.run("on")
    assert done.returncode == 1
    # The screen unit was enabled and the kiosk disable failed: both are on.
    assert r.state_units() == {"taos-screen.service", "taos-kiosk.service"}
    assert "on now: both" in done.stderr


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
        done = r.run(command)
        # A run that refuses early would leave an empty log and pass this test
        # with nothing to check, so the run itself must succeed.
        assert done.returncode == 0, (command, done.stderr)
        assert r.calls(), (command, "no systemctl call was logged at all")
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
    # The error text says systemctl gave no answer; it must never claim none.
    assert "systemctl gave no answer" in done.stderr
    assert "none" not in done.stderr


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


# Lock round from the root read of 0a5e881 (taOS-dev 16924, taosmobile-dev
# 16925). Each of these is red against 0a5e881, except b and g, which cannot
# be red there because that version takes no lock at all (said in the PR text).


def hold_lock(rig):
    """Take the program's lock file from the test side and return the fd."""
    rig.lock_path().parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(rig.lock_path()),
                 os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


# a. The test holds the lock: on and off each exit 1, the systemctl log is
# empty, stderr is not empty. Release it: on works.
@needs_no_root
def test_on_and_off_refuse_while_the_lock_is_held(tmp_path):
    r = Rig(tmp_path, screen="kiosk")
    set_state(r, "taos-kiosk.service")
    fd = hold_lock(r)
    try:
        for command in ("on", "off"):
            done = r.run(command)
            assert done.returncode == 1, (command, done.stdout, done.stderr)
            assert r.calls() == [], (command, r.calls())
            assert done.stderr.strip() != "", command
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    done = r.run("on")
    assert done.returncode == 0, done.stderr
    assert r.enable_disable_calls() == [
        "enable taos-screen.service", "disable taos-kiosk.service"]


# b. The lock of taos-screen-set (var/lib/taos/screen.lock) is held: on still
# works. This one cannot be red on 0a5e881, which takes no lock at all.
@needs_no_root
def test_on_works_while_the_screen_set_lock_is_held(tmp_path):
    r = Rig(tmp_path, screen="kiosk")
    set_state(r, "taos-kiosk.service")
    set_lock = r.root / "var/lib/taos/screen.lock"
    fd = os.open(str(set_lock),
                 os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        done = r.run("on")
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert done.returncode == 0, done.stderr
    assert r.enable_disable_calls() == [
        "enable taos-screen.service", "disable taos-kiosk.service"]


# c. The lock path is a symlink: exit 1, no systemctl call, the link target is
# untouched.
@needs_no_root
def test_a_symlinked_lock_path_is_refused(tmp_path):
    r = Rig(tmp_path, screen="kiosk")
    set_state(r, "taos-kiosk.service")
    target = tmp_path / "lock-target"
    target.write_text("keep me\n")
    r.lock_path().parent.mkdir(parents=True, exist_ok=True)
    os.symlink(str(target), str(r.lock_path()))
    done = r.run("on")
    assert done.returncode == 1
    assert r.calls() == []
    assert done.stderr.strip() != ""
    assert target.read_text() == "keep me\n"


# d. The lock file existed with 0644: afterwards 0600.
@needs_no_root
def test_the_lock_file_is_chmod_0600(tmp_path):
    r = Rig(tmp_path, screen="kiosk")
    set_state(r, "taos-kiosk.service")
    r.lock_path().parent.mkdir(parents=True, exist_ok=True)
    r.lock_path().write_text("")
    os.chmod(r.lock_path(), 0o644)
    done = r.run("on")
    assert done.returncode == 0, done.stderr
    assert stat.S_IMODE(r.lock_path().stat().st_mode) == 0o600
    # Never deleted: the file is still there after the run.
    assert r.lock_path().exists()


# e. enable exits 0 but the word is enabled-runtime (or alias): exit 1, no
# disable call. For on and for off. The three ON_WORDS stay for the question
# after the disable and for status.
@needs_no_root
@pytest.mark.parametrize("word", ["enabled-runtime", "alias"])
def test_a_first_unit_that_is_not_exactly_enabled_is_refused(tmp_path, word):
    for command, screen, start, first, second in (
            ("on", "kiosk", ("taos-kiosk.service",),
             "taos-screen.service", "taos-kiosk.service"),
            ("off", "native", ("taos-screen.service",),
             "taos-kiosk.service", "taos-screen.service")):
        r = Rig(tmp_path / (command + word), screen=screen)
        set_state(r, *start)
        # enable exits 0 (the stub always does), but the word that comes back
        # for the unit is enabled-runtime or alias, never the exact enabled.
        (r.words / ("is-enabled-" + first)).write_text(word + "\n")
        done = r.run(command)
        assert done.returncode == 1, (command, word, done.stderr)
        assert r.enable_disable_calls() == ["enable " + first], (
            command, word, r.enable_disable_calls())
        assert done.stderr.strip() != ""


# f. The first is-enabled of the first unit says enabled, the second (the re-read
# after the sync) says disabled: exit 1, no disable call.
@needs_no_root
def test_a_first_unit_that_changes_before_the_disable_is_refused(tmp_path):
    r = Rig(tmp_path, screen="kiosk")
    set_state(r, "taos-kiosk.service")
    # First is-enabled of the screen unit: enabled. Second: disabled.
    (r.answers / "is-enabled-1-taos-screen.service").write_text("enabled\n")
    (r.answers / "is-enabled-2-taos-screen.service").write_text("disabled\n")
    done = r.run("on")
    assert done.returncode == 1, done.stderr
    assert r.enable_disable_calls() == ["enable taos-screen.service"], (
        r.enable_disable_calls())
    assert done.stderr.strip() != ""


# g. status while the lock is held answers as usual. This one cannot be red on
# 0a5e881 either: status takes no lock there, and none here.
@needs_no_root
def test_status_answers_while_the_lock_is_held(tmp_path):
    r = Rig(tmp_path)
    set_state(r, "taos-kiosk.service")
    fd = hold_lock(r)
    try:
        done = r.run("status")
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "off"


# Additions from 16928 (h-k) and 16929 (l-n), one more commit on top of 556f96b.


# h. The error texts inside enable_then_disable: when systemctl gives no word
# for a unit, the text says "systemctl gave no answer" and never claims none.
# Enable fails and is-enabled gives no word for either unit (so status() is
# None and on_now_text() falls back): exit 1, that text, no "none".
@needs_no_root
def test_a_failing_enable_with_no_answer_says_no_answer_not_none(tmp_path):
    r = Rig(tmp_path / "enable", screen="kiosk")
    set_state(r, "taos-kiosk.service")
    # The enable of the screen unit fails, and is-enabled gives no word at all
    # for either unit: the stub prints nothing and exits 1 for both.
    (r.refuse / "enable-taos-screen.service").write_text("")
    for unit in ("taos-screen.service", "taos-kiosk.service"):
        (r.words / ("is-enabled-" + unit)).write_text("")
        (r.words / ("is-enabled-" + unit + ".code")).write_text("1\n")
    done = r.run("on")
    assert done.returncode == 1, done.stderr
    assert "systemctl gave no answer" in done.stderr, done.stderr
    assert "none" not in done.stderr, done.stderr
    assert "disable" not in " ".join(r.enable_disable_calls())


# h, second half: a failing disable whose read-back gives no word says the same.
@needs_no_root
def test_a_failing_disable_with_no_answer_says_no_answer_not_none(tmp_path):
    r = Rig(tmp_path / "disable", screen="kiosk")
    set_state(r, "taos-kiosk.service")
    # The two reads of the screen unit before the disable say enabled. The
    # disable of the kiosk unit fails, and the third read, the one for the
    # error text, gives no word: the fallback of on_now_text() must answer.
    (r.refuse / "disable-taos-kiosk.service").write_text("")
    (r.answers / "is-enabled-3-taos-screen.service").write_text("")
    done = r.run("on")
    assert done.returncode == 1, done.stderr
    assert r.enable_disable_calls() == [
        "enable taos-screen.service", "disable taos-kiosk.service"]
    assert "could not disable taos-kiosk.service" in done.stderr, done.stderr
    assert "systemctl gave no answer" in done.stderr, done.stderr
    assert "none" not in done.stderr, done.stderr


# k. Arguments are checked before the root check: a wrong call gives exit 2
# also when not root. One test, no TAOS_ROOT at all: no argument is 2, `on` is
# 1 (the root check decides a valid call).
@needs_no_root
def test_arguments_are_checked_before_the_root_check(tmp_path):
    r = Rig(tmp_path / "args")
    e = r.env(TAOS_ROOT=None)

    def run_no_root(*args):
        return subprocess.run([str(SCRIPT), *args], env=e, capture_output=True,
                              text=True, timeout=60)

    no_arg = run_no_root()
    assert no_arg.returncode == 2, (no_arg.returncode, no_arg.stderr)
    bad_word = run_no_root("banana")
    assert bad_word.returncode == 2, (bad_word.returncode, bad_word.stderr)
    two_args = run_no_root("on", "off")
    assert two_args.returncode == 2, (two_args.returncode, two_args.stderr)
    # A valid argument gets past the argument check to the root check: 1.
    done = run_no_root("on")
    assert done.returncode == 1, (done.returncode, done.stderr)


# m. `on` refuses an install that did not finish: installed.list missing, or
# txn/undo present. `off` works in all three (it is the way back).
@needs_no_root
def test_on_refuses_an_unfinished_install(tmp_path):
    # No installed.list: `on` refuses, the systemctl log stays empty.
    r = Rig(tmp_path / "nolist", screen="kiosk")
    set_state(r, "taos-kiosk.service")
    (r.root / "var/lib/taos-native-session/installed.list").unlink()
    done = r.run("on")
    assert done.returncode == 1, done.stderr
    assert "the install of the screen step is not finished" in done.stderr
    assert r.calls() == [], r.calls()
    # A folder of that name is not the list either.
    (r.root / "var/lib/taos-native-session/installed.list").mkdir()
    done = r.run("on")
    assert done.returncode == 1, done.stderr
    assert r.calls() == [], r.calls()
    # An open journal (txn/undo): the same refusal.
    r = Rig(tmp_path / "undo", screen="kiosk")
    set_state(r, "taos-kiosk.service")
    (r.root / "var/lib/taos-native-session/txn").mkdir()
    (r.root / "var/lib/taos-native-session/txn/undo").write_text("gone\t/etc/x\t.\n")
    done = r.run("on")
    assert done.returncode == 1, done.stderr
    assert "the install of the screen step is not finished" in done.stderr
    assert r.calls() == [], r.calls()
    # txn/done only: that run is committed, `on` works.
    r = Rig(tmp_path / "done", screen="kiosk")
    set_state(r, "taos-kiosk.service")
    (r.root / "var/lib/taos-native-session/txn").mkdir()
    (r.root / "var/lib/taos-native-session/txn/done").write_text("")
    done = r.run("on")
    assert done.returncode == 0, done.stderr
    assert r.enable_disable_calls() == [
        "enable taos-screen.service", "disable taos-kiosk.service"]


# m, the way back: `off` works in all three states of the install.
@needs_no_root
def test_off_works_with_any_install_state(tmp_path):
    ns_dir = "var/lib/taos-native-session"

    def drop_list(r):
        (r.root / ns_dir / "installed.list").unlink()

    def open_journal(r, name):
        (r.root / ns_dir / "txn").mkdir()
        (r.root / ns_dir / "txn" / name).write_text("gone\t/etc/x\t.\n")

    for name, prepare in (
            ("nolist", drop_list),
            ("undo", lambda r: open_journal(r, "undo")),
            ("done", lambda r: open_journal(r, "done"))):
        r = Rig(tmp_path / name, screen="native")
        set_state(r, "taos-screen.service")
        prepare(r)
        done = r.run("off")
        assert done.returncode == 0, (name, done.stderr)
        assert r.enable_disable_calls() == [
            "enable taos-kiosk.service", "disable taos-screen.service"]


# n. The stub prints a word of the test's choice with a non-matching exit code.
# `static` (exit 0) for the first unit after the enable: not exactly enabled,
# exit 1, no disable call.
@needs_no_root
def test_a_static_first_unit_after_enable_is_refused(tmp_path):
    r = Rig(tmp_path, screen="kiosk")
    set_state(r, "taos-kiosk.service")
    (r.words / "is-enabled-taos-screen.service").write_text("static\n")
    (r.words / "is-enabled-taos-screen.service.code").write_text("0\n")
    done = r.run("on")
    assert done.returncode == 1, done.stderr
    assert r.enable_disable_calls() == ["enable taos-screen.service"], (
        r.enable_disable_calls())
    assert done.stderr.strip() != ""


# n. status reads the word, not the exit code: `static` for both is none, and
# `alias` for the screen unit with `disabled` for the kiosk is on.
@needs_no_root
def test_status_reads_the_word_not_the_exit_code(tmp_path):
    r = Rig(tmp_path / "static", screen="kiosk")
    set_state(r)
    (r.words / "is-enabled-taos-screen.service").write_text("static\n")
    (r.words / "is-enabled-taos-screen.service.code").write_text("0\n")
    (r.words / "is-enabled-taos-kiosk.service").write_text("static\n")
    (r.words / "is-enabled-taos-kiosk.service.code").write_text("0\n")
    done = r.run("status")
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "none"

    r = Rig(tmp_path / "alias", screen="kiosk")
    set_state(r)
    (r.words / "is-enabled-taos-screen.service").write_text("alias\n")
    (r.words / "is-enabled-taos-screen.service.code").write_text("0\n")
    (r.words / "is-enabled-taos-kiosk.service").write_text("disabled\n")
    (r.words / "is-enabled-taos-kiosk.service.code").write_text("1\n")
    done = r.run("status")
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "on"


# ---- tsk-p4xyqp: five small remarks from the PR #110 review ------------------------------------
# Point 2: status() re-reads both units before it answers none. A switch that
# runs between the two reads must not look like a phone without a screen.
@needs_no_root
def test_status_re_reads_before_answering_none(tmp_path):
    """The stub answers off, off (the first read of both units), then on for the
    screen unit (the re-read): a switch landed between the two reads, so the
    answer is `on`, not `none`."""
    r = Rig(tmp_path / "switch", screen="kiosk")
    set_state(r)  # both units off to start
    # First read: both off. Re-read: screen on, kiosk off -> `on`.
    answers = r.answers
    # is-enabled taos-screen.service: call 1 = disabled, call 2 = enabled
    (answers / "is-enabled-1-taos-screen.service").write_text("disabled\n")
    (answers / "is-enabled-2-taos-screen.service").write_text("enabled\n")
    # is-enabled taos-kiosk.service: call 1 = disabled, call 2 = disabled
    (answers / "is-enabled-1-taos-kiosk.service").write_text("disabled\n")
    (answers / "is-enabled-2-taos-kiosk.service").write_text("disabled\n")
    done = r.run("status")
    assert done.returncode == 0, done.stderr
    # The re-read caught the switch: `on`, not `none`.
    assert done.stdout.strip() == "on", done.stdout
    # status still takes no lock: no enable or disable was asked.
    assert r.enable_disable_calls() == []


# Point 5: the two syncs are testable. The Rig runs the script as a subprocess,
# so os.sync is observed with a sitecustomize that counts the calls. A test that
# goes red when either os.sync() is removed: `on` from kiosk syncs twice (once
# before the disable re-read, once after the disable read-back), `status` never.
@needs_no_root
def test_the_two_syncs_in_a_switch(tmp_path):
    r = Rig(tmp_path / "syncs", screen="kiosk")
    set_state(r, "taos-kiosk.service")
    sync_log = tmp_path / "sync.log"
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(
        "import os\n"
        "_real = os.sync\n"
        "def _counting_sync():\n"
        "    with open(%r, 'a') as fh:\n"
        "        fh.write('sync\\n')\n"
        "    return _real()\n"
        "os.sync = _counting_sync\n" % str(sync_log))
    env = r.env(PYTHONPATH=str(site))
    done = subprocess.run([str(SCRIPT), "on"], env=env,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    syncs = sync_log.read_text().count("sync") if sync_log.exists() else 0
    # Two syncs: before the disable re-read and after the disable read-back.
    assert syncs == 2, "expected two os.sync() calls in a switch, got %d" % syncs


@needs_no_root
def test_status_never_syncs(tmp_path):
    r = Rig(tmp_path / "nosync", screen="kiosk")
    set_state(r, "taos-kiosk.service")
    sync_log = tmp_path / "sync.log"
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(
        "import os\n"
        "_real = os.sync\n"
        "def _counting_sync():\n"
        "    with open(%r, 'a') as fh:\n"
        "        fh.write('sync\\n')\n"
        "    return _real()\n"
        "os.sync = _counting_sync\n" % str(sync_log))
    env = r.env(PYTHONPATH=str(site))
    done = subprocess.run([str(SCRIPT), "status"], env=env,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    # status changes nothing and never syncs.
    assert not sync_log.exists() or sync_log.read_text().count("sync") == 0
