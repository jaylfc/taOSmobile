"""tsk-vgq6vr: taos-screen-start, the boot step that reads /var/lib/taos/screen and starts one screen."""
from __future__ import annotations

import configparser
import os
import stat
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parents[0] / "bin" / "taos-screen-start"
UNIT = HERE.parents[0] / "systemd" / "taos-screen.service"

# TAOS_SCREEN_FILE counts only when the program does not run as root, so the
# tests that run the script as a subprocess skip when pytest itself runs as
# root (the product rule). CI runs the suite as a normal user (ubuntu-latest,
# no container), so they run there.
needs_no_root = pytest.mark.skipif(
    os.geteuid() == 0, reason="TAOS_SCREEN_FILE counts only when not root")

# The stub systemctl logs every call as one line, exactly as it was asked:
# "is-enabled taos-kiosk.service" or "--no-block start taos-kiosk.service".
# The tests read the log back.
SYSTEMCTL_STUB = """#!/bin/sh
printf "%s\\n" "$*" >> "$TAOS_TEST_SYSTEMCTL_LOG"
case "$*" in
    *is-enabled*)
        word=${TAOS_TEST_KIOSK_STATE-disabled}
        [ -n "$word" ] && echo "$word"
        case "$word" in enabled|enabled-runtime|alias|static|indirect) exit 0 ;; esac
        exit 1 ;;
    *start*)
        case "$*" in *"${TAOS_TEST_START_FAIL_UNIT:-.service}") ;; *) exit 0 ;; esac
        if [ -n "$TAOS_TEST_START_FAIL" ]; then exit "$TAOS_TEST_START_FAIL"; fi
        exit 0 ;;
esac
exit 0
"""

# The stub taos-screen-set logs its arguments and, when TAOS_TEST_SET_WRITES is
# set, writes that word to the screen file (as the real one would). It never
# writes anything else: the step must not write the file itself.
SCREEN_SET_STUB = """#!/bin/sh
printf "%s\\n" "$*" >> "$TAOS_TEST_SCREEN_SET_LOG"
# Also in the systemctl log, so that one file shows the order of set and start.
printf "set %s\\n" "$*" >> "$TAOS_TEST_SYSTEMCTL_LOG"
if [ -n "$TAOS_TEST_SET_WRITES" ]; then
    printf "%s\\n" "$TAOS_TEST_SET_WRITES" > "$TAOS_SCREEN_FILE"
fi
exit ${TAOS_TEST_SET_EXIT:-0}
"""


# The stub taos-native-apply (card tsk-gzy3xj) logs that it ran and ends 0. The
# boot step runs it at the start; a neutral answer keeps the screen tests about
# the screen. Tests that want a different answer replace the stub. It also logs
# "apply" into the systemctl log, so a test can prove apply ran BEFORE the start.
APPLY_STUB = """#!/bin/sh
printf "%s\\n" "ran" >> "$TAOS_TEST_APPLY_LOG"
printf "%s\\n" "apply" >> "$TAOS_TEST_SYSTEMCTL_LOG"
exit ${TAOS_TEST_APPLY_EXIT:-0}
"""


class Rig:
    """A screen file under tmp_path, stub systemctl and stub taos-screen-set on PATH."""

    def __init__(self, tmp_path, screen=None):
        self.dir = tmp_path
        self.screen = tmp_path / "screen"
        if screen is not None:
            self.screen.write_text(screen)
        self.systemctl_log = tmp_path / "systemctl.log"
        self.set_log = tmp_path / "screen-set.log"
        self.bindir = tmp_path / "stub-bin"
        self.bindir.mkdir()
        systemctl = self.bindir / "systemctl"
        systemctl.write_text(SYSTEMCTL_STUB)
        systemctl.chmod(0o755)
        logger = self.bindir / "logger"
        logger.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$TAOS_TEST_LOGGER_LOG"\n')
        logger.chmod(0o755)
        self.logger_log = tmp_path / "logger.log"
        screen_set = self.bindir / "taos-screen-set"
        screen_set.write_text(SCREEN_SET_STUB)
        screen_set.chmod(0o755)
        # A neutral taos-native-apply stand-in (card tsk-gzy3xj): the boot step
        # runs it at the start. It logs that it ran and ends 0, so a screen
        # still starts and the test controls the order. Tests that want a
        # different answer replace this stub.
        apply = self.bindir / "taos-native-apply"
        apply.write_text(APPLY_STUB)
        apply.chmod(0o755)
        self.apply_log = tmp_path / "apply.log"

    def env(self, **extra):
        e = dict(os.environ)
        e["PATH"] = str(self.bindir) + os.pathsep + e.get("PATH", "")
        e["TAOS_SCREEN_FILE"] = str(self.screen)
        e["TAOS_TEST_SYSTEMCTL_LOG"] = str(self.systemctl_log)
        e["TAOS_TEST_LOGGER_LOG"] = str(self.logger_log)
        e["TAOS_TEST_SCREEN_SET_LOG"] = str(self.set_log)
        e["TAOS_TEST_APPLY_LOG"] = str(self.apply_log)
        # The boot step reads /var/lib/taos-native-session (trial, installed.id,
        # txn/undo) from TAOS_ROOT when it does not run as root (product rule).
        # Point it at the tmp dir so a wiring test can place those files; for the
        # plain screen tests the folder is absent, so nothing changes for them.
        e["TAOS_ROOT"] = str(self.dir)
        for key, val in extra.items():
            if val is None:
                e.pop(key, None)
            else:
                e[key] = str(val)
        return e

    def run(self, **extra):
        return subprocess.run(
            [str(SCRIPT)], env=self.env(**extra),
            capture_output=True, text=True, timeout=60)

    def systemctl_calls(self):
        if not self.systemctl_log.exists():
            return []
        return self.systemctl_log.read_text().splitlines()

    def set_calls(self):
        if not self.set_log.exists():
            return []
        return self.set_log.read_text().splitlines()

    def logged(self):
        return self.logger_log.read_text() if self.logger_log.exists() else ""

    def starts(self):
        return [c for c in self.systemctl_calls() if " start " in c]


@pytest.fixture
def rig(tmp_path):
    def make(screen=None, **extra):
        return Rig(tmp_path, screen=screen)
    return make


@needs_no_root
class TestValues:
    """Every value starts exactly one unit, with --no-block."""

    def test_kiosk(self, tmp_path):
        r = Rig(tmp_path, screen="kiosk\n")
        done = r.run()
        assert done.returncode == 0
        assert r.starts() == ["--no-block start taos-kiosk.service"]
        assert r.set_calls() == []

    def test_native(self, tmp_path):
        r = Rig(tmp_path, screen="native\n")
        done = r.run()
        assert done.returncode == 0
        assert r.starts() == ["--no-block start taos-mobile.service"]

    def test_status(self, tmp_path):
        r = Rig(tmp_path, screen="status\n")
        done = r.run()
        assert done.returncode == 0
        assert r.starts() == ["--no-block start taos-status.service"]

    def test_value_without_trailing_newline(self, tmp_path):
        r = Rig(tmp_path, screen="kiosk")
        done = r.run()
        assert done.returncode == 0
        assert r.starts() == ["--no-block start taos-kiosk.service"]

    def test_every_start_has_no_block(self, tmp_path):
        for value in ("kiosk\n", "native\n", "status\n"):
            sub = tmp_path / value.strip()
            sub.mkdir()
            r = Rig(sub, screen=value)
            r.run()
            for call in r.starts():
                assert "--no-block" in call


@needs_no_root
class TestBadValues:
    """Missing, empty, unreadable or unknown: kiosk, and a log line that says which."""

    def test_missing_is_kiosk(self, tmp_path):
        r = Rig(tmp_path)  # no screen file at all
        done = r.run()
        assert done.returncode == 0
        assert r.starts() == ["--no-block start taos-kiosk.service"]

    def test_empty_is_kiosk(self, tmp_path):
        r = Rig(tmp_path, screen="")
        done = r.run()
        assert done.returncode == 0
        assert r.starts() == ["--no-block start taos-kiosk.service"]

    def test_whitespace_only_is_kiosk(self, tmp_path):
        r = Rig(tmp_path, screen="  \n\t\n")
        done = r.run()
        assert done.returncode == 0
        assert r.starts() == ["--no-block start taos-kiosk.service"]

    def test_unknown_is_kiosk(self, tmp_path):
        r = Rig(tmp_path, screen="banana\n")
        done = r.run()
        assert done.returncode == 0
        assert r.starts() == ["--no-block start taos-kiosk.service"]

    def test_uppercase_is_unknown_is_kiosk(self, tmp_path):
        r = Rig(tmp_path, screen="KIOSK\n")
        done = r.run()
        assert done.returncode == 0
        assert r.starts() == ["--no-block start taos-kiosk.service"]

    @pytest.mark.parametrize("screen,says", [
        (None, "is missing"), ("", "is empty"), ("banana\n", "holds unknown 'banana'")])
    def test_the_log_says_which_it_was(self, tmp_path, screen, says):
        r = Rig(tmp_path, screen=screen)
        r.run()
        assert r.logged().startswith("-t taos-screen ")
        assert says in r.logged()

    @pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 0000 file anyway")
    def test_unreadable_is_kiosk(self, tmp_path):
        r = Rig(tmp_path, screen="native\n")
        r.screen.chmod(0)
        done = r.run()
        assert done.returncode == 0
        assert r.starts() == ["--no-block start taos-kiosk.service"]
        assert "could not be read" in r.logged()
        r.screen.chmod(stat.S_IRUSR | stat.S_IWUSR)


@needs_no_root
class TestNativeOnce:
    """native-once: set kiosk FIRST, read the file back, then start one unit."""

    def test_set_then_start_mobile(self, tmp_path):
        r = Rig(tmp_path, screen="native-once\n")
        done = r.run(TAOS_TEST_SET_WRITES="kiosk")
        assert done.returncode == 0
        # The order in the log: set kiosk, then the start of the mobile unit.
        assert r.set_calls() == ["kiosk"]
        assert r.starts() == ["--no-block start taos-mobile.service"]
        assert r.systemctl_calls()[-2:] == [
            "set kiosk", "--no-block start taos-mobile.service"]

    def test_mobile_cannot_be_started_is_kiosk(self, tmp_path):
        r = Rig(tmp_path, screen="native-once\n")
        done = r.run(TAOS_TEST_SET_WRITES="kiosk", TAOS_TEST_START_FAIL=5,
                     TAOS_TEST_START_FAIL_UNIT="taos-mobile.service")
        assert done.returncode == 1
        assert r.starts() == ["--no-block start taos-mobile.service",
                              "--no-block start taos-kiosk.service"]

    def test_set_fails_starts_kiosk(self, tmp_path):
        r = Rig(tmp_path, screen="native-once\n")
        done = r.run(TAOS_TEST_SET_WRITES="kiosk", TAOS_TEST_SET_EXIT=1)
        assert done.returncode == 0
        assert r.set_calls() == ["kiosk"]
        assert r.starts() == ["--no-block start taos-kiosk.service"]

    def test_set_says_ok_but_file_still_native_once(self, tmp_path):
        # The stub does not write the file: the readback must catch it.
        r = Rig(tmp_path, screen="native-once\n")
        done = r.run()  # TAOS_TEST_SET_WRITES unset: the file stays native-once
        assert done.returncode == 0
        assert r.set_calls() == ["kiosk"]
        assert r.starts() == ["--no-block start taos-kiosk.service"]

    def test_set_writes_something_else(self, tmp_path):
        r = Rig(tmp_path, screen="native-once\n")
        done = r.run(TAOS_TEST_SET_WRITES="status")
        assert done.returncode == 0
        assert r.starts() == ["--no-block start taos-kiosk.service"]

    def test_step_never_writes_the_file_itself(self, tmp_path):
        # With the stub set not writing, the file must still say native-once:
        # the step only ever asks taos-screen-set to write.
        r = Rig(tmp_path, screen="native-once\n")
        r.run(TAOS_TEST_SET_EXIT=1)
        assert r.screen.read_text() == "native-once\n"


@needs_no_root
class TestKioskEnabled:
    """taos-kiosk.service enabled as well: refuse, start nothing, exit 1."""

    def test_enabled_refuses(self, tmp_path):
        r = Rig(tmp_path, screen="native\n")
        done = r.run(TAOS_TEST_KIOSK_STATE="enabled")
        assert done.returncode == 1
        assert r.starts() == []
        assert r.set_calls() == []

    def test_enabled_refuses_for_native_once(self, tmp_path):
        r = Rig(tmp_path, screen="native-once\n")
        done = r.run(TAOS_TEST_KIOSK_STATE="enabled")
        assert done.returncode == 1
        assert r.starts() == []

    @pytest.mark.parametrize("state", ["enabled-runtime", "alias"])
    def test_other_words_for_enabled_refuse(self, tmp_path, state):
        r = Rig(tmp_path, screen="native\n")
        done = r.run(TAOS_TEST_KIOSK_STATE=state)
        assert done.returncode == 1
        assert r.starts() == []

    @pytest.mark.parametrize("state", ["disabled", "static", "indirect", "masked", "not-found"])
    def test_not_enabled_proceeds(self, tmp_path, state):
        # "static" and "indirect" exit 0 as well, but nothing starts the unit then.
        r = Rig(tmp_path, screen="native\n")
        done = r.run(TAOS_TEST_KIOSK_STATE=state)
        assert done.returncode == 0
        assert r.starts() == ["--no-block start taos-mobile.service"]

    @pytest.mark.parametrize("screen", ["native\n", "native-once\n", "status\n", "kiosk\n"])
    def test_no_answer_starts_only_the_kiosk(self, tmp_path, screen):
        # Nobody knows whether graphical.target starts the kiosk too. The kiosk is
        # the one unit that can be asked for twice and is still one screen.
        r = Rig(tmp_path, screen=screen)
        done = r.run(TAOS_TEST_KIOSK_STATE="")
        assert done.returncode == 1
        assert r.starts() == ["--no-block start taos-kiosk.service"]
        assert r.set_calls() == []


@needs_no_root
class TestSystemctlFailure:
    """A start that fails is a fault (exit 1). For native and status the way back
    is the fallback, not the kiosk: the setting says native is the phone's normal
    screen, so the fallback decides (tsk-7hzida). For native-once and kiosk the
    kiosk still comes back."""

    @pytest.mark.parametrize("value,unit", [
        ("native", "taos-mobile.service"), ("status", "taos-status.service")])
    def test_unit_missing_asks_the_fallback(self, tmp_path, value, unit):
        # systemctl exits 5 for a unit that is not installed. The fallback is
        # asked instead of the kiosk, and never the kiosk.
        r = Rig(tmp_path, screen=value + "\n")
        done = r.run(TAOS_TEST_START_FAIL=5, TAOS_TEST_START_FAIL_UNIT=unit)
        assert done.returncode == 1
        assert r.starts() == ["--no-block start " + unit,
                              "--no-block start taos-screen-fallback.service"]
        assert not [c for c in r.starts() if "taos-kiosk.service" in c]

    def test_kiosk_fails_is_asked_once(self, tmp_path):
        r = Rig(tmp_path, screen="kiosk\n")
        done = r.run(TAOS_TEST_START_FAIL=1)
        assert done.returncode == 1
        assert r.starts() == ["--no-block start taos-kiosk.service"]


class TestUnitFile:
    """The unit file holds what the card says: oneshot, wanted by graphical.target."""

    def test_unit_file(self):
        unit = configparser.ConfigParser(strict=False, interpolation=None)
        unit.optionxform = str
        unit.read_string(UNIT.read_text())
        assert unit["Unit"]["Description"]
        assert unit["Service"]["Type"] == "oneshot"
        assert unit["Service"]["ExecStart"] == "/usr/local/bin/taos-screen-start"
        # Outside [Install] systemd ignores the line and the unit cannot be enabled.
        assert unit["Install"]["WantedBy"] == "graphical.target"
        assert "WantedBy" not in unit["Unit"]
        # Stays active, so a later start of graphical.target does not run it again
        # and put the kiosk over a native-once session.
        assert unit["Service"]["RemainAfterExit"] == "yes"
        # No Restart: a boot step that fails must not loop.
        assert "Restart" not in unit["Service"]


class TestNoRealSystemctl:
    """The tests never call the real systemctl: the stub is first on PATH."""

    def test_stub_is_first(self, tmp_path):
        r = Rig(tmp_path, screen="kiosk\n")
        env = r.env()
        assert env["PATH"].split(os.pathsep)[0] == str(r.bindir)


@needs_no_root
class TestNativeApplyWiring:
    """tsk-gzy3xj: the install that was put aside runs at the start, before a
    screen starts, and only when the kiosk is NOT enabled. Missing, hanging or
    crashing apply logs one line and a screen still starts. After apply a
    txn/undo means native must never start. Before the native start a `new`
    trial with the ID in installed.id becomes `tried`."""

    STATE = "var/lib/taos-native-session"

    def state_dir(self, r):
        d = r.dir / self.STATE
        d.mkdir(parents=True, exist_ok=True)
        return d

    def apply_ran(self, r):
        return r.apply_log.exists() and "ran" in r.apply_log.read_text()

    def test_apply_runs_before_the_screen_start_exactly_once(self, tmp_path):
        r = Rig(tmp_path, screen="native\n")
        done = r.run()
        assert done.returncode == 0
        assert self.apply_ran(r), "apply ran at the start"
        assert r.starts() == ["--no-block start taos-mobile.service"], "one screen start"
        calls = r.systemctl_calls()
        assert calls.index("apply") < next(i for i, c in enumerate(calls)
                                           if "--no-block start" in c), \
            "apply ran before the start, never after"

    def test_kiosk_enabled_means_apply_is_not_run(self, tmp_path):
        # The card: apply runs ONLY when the answer to the kiosk question is no.
        r = Rig(tmp_path, screen="native\n")
        done = r.run(TAOS_TEST_KIOSK_STATE="enabled")
        assert done.returncode == 1
        assert not self.apply_ran(r), "kiosk enabled: apply is not run"
        assert r.starts() == []

    def test_missing_apply_logs_one_line_and_a_screen_starts(self, tmp_path):
        r = Rig(tmp_path, screen="native\n")
        # the Rig puts a neutral apply stub on PATH; remove it so apply is missing
        (tmp_path / "stub-bin" / "taos-native-apply").unlink()
        done = r.run()
        assert done.returncode == 0
        assert "is not installed" in r.logged()
        assert r.starts() == ["--no-block start taos-mobile.service"], "a screen still starts"

    def test_a_crashing_apply_logs_one_line_and_a_screen_starts(self, tmp_path):
        r = Rig(tmp_path, screen="native\n")
        done = r.run(TAOS_TEST_APPLY_EXIT=1)
        assert done.returncode == 0
        assert "ended with 1" in r.logged()
        assert r.starts() == ["--no-block start taos-mobile.service"], "a screen still starts"

    def test_a_journal_after_apply_means_native_never_starts(self, tmp_path):
        # txn/undo there: the files are half old, half new. Setting native goes
        # to the fallback, not to the session.
        r = Rig(tmp_path, screen="native\n")
        (self.state_dir(r) / "txn").mkdir(parents=True)
        (self.state_dir(r) / "txn" / "undo").write_text("x\n")
        done = r.run()
        assert done.returncode == 1
        assert r.starts() == ["--no-block start taos-screen-fallback.service"]
        assert "half old, half new" in r.logged()

    def test_a_journal_after_apply_with_native_once_starts_the_kiosk(self, tmp_path):
        r = Rig(tmp_path, screen="native-once\n")
        (self.state_dir(r) / "txn").mkdir(parents=True)
        (self.state_dir(r) / "txn" / "undo").write_text("x\n")
        done = r.run(TAOS_TEST_SET_WRITES="kiosk")
        assert done.returncode == 0
        assert r.starts() == ["--no-block start taos-kiosk.service"]
        assert "starting the kiosk" in r.logged()

    def test_a_new_trial_becomes_tried_before_the_start(self, tmp_path):
        r = Rig(tmp_path, screen="native\n")
        d = self.state_dir(r)
        ident = "a" * 64
        (d / "trial").write_text("new %s\n" % ident)
        (d / "installed.id").write_text(ident + "\n")
        done = r.run()
        assert done.returncode == 0
        assert (d / "trial").read_text() == "tried %s\n" % ident, \
            "the trial was written first, then the start"
        assert r.starts() == ["--no-block start taos-mobile.service"]

    def test_a_trial_that_cannot_be_written_is_logged_and_the_start_goes(self, tmp_path):
        r = Rig(tmp_path, screen="native\n")
        d = self.state_dir(r)
        ident = "b" * 64
        (d / "trial").write_text("new %s\n" % ident)
        (d / "installed.id").write_text(ident + "\n")
        d.chmod(0o555)  # readable, not writable: the trial.tmp write fails
        try:
            done = r.run()
            assert done.returncode == 0
            assert "could not be written" in r.logged()
            assert r.starts() == ["--no-block start taos-mobile.service"], \
                "the start goes out anyway"
        finally:
            d.chmod(0o755)

    def test_a_trial_about_another_version_is_left_alone(self, tmp_path):
        r = Rig(tmp_path, screen="native\n")
        d = self.state_dir(r)
        (d / "trial").write_text("new %s\n" % ("c" * 64))
        (d / "installed.id").write_text("d" * 64 + "\n")
        done = r.run()
        assert done.returncode == 0
        assert (d / "trial").read_text() == "new %s\n" % ("c" * 64), "not this version"
        assert r.starts() == ["--no-block start taos-mobile.service"]
