"""tsk-7hzida: taos-screen-fallback, the way back that is not always the kiosk.

"Native only, no kiosk fallback on phone" (Jay 12-27). Today every failure of the
native session starts the kiosk. Trials must still go back to the kiosk. The
screen setting already tells the two apart: during a start by hand and during
`native-once` it says `kiosk` (taos-screen-start writes `kiosk` BEFORE it starts
native). It says `native` only when native is the phone's normal screen.

taos-screen-fallback reads the setting and starts at most one unit:
  kiosk / native-once / missing / empty / unreadable / unknown  -> taos-kiosk.service
  native or status, and taos-status.service installed            -> taos-status.service
  native or status, and not installed                            -> nothing started, the
    panel is switched dark (OLED), one log line, exit 0.
Both rows without the kiosk first stop taos-mobile.service and the screen guard, so
a session that hangs is stopped instead of running on with a lit panel.

No root is needed: the program listens to the TAOS_SCREEN_FILE and TAOS_SCREEN_FALLBACK_*
overrides only when it does not run as root (the product rule), and the tests run it
as a subprocess with stubs on PATH.
"""
from __future__ import annotations

import os
import re
import stat
import subprocess
import threading
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parents[0] / "bin" / "taos-screen-fallback"
UNIT = HERE.parents[0] / "systemd" / "taos-screen-fallback.service"

# The program counts its overrides only when it does not run as root, so the
# tests skip when pytest itself runs as root (the product rule). CI runs the
# suite as a normal user, so they run there.
needs_no_root = pytest.mark.skipif(
    os.geteuid() == 0, reason="the overrides count only when not root")

# A stateful systemctl stand-in. It logs every call as one line, exactly as it
# was asked. `is-active <unit>` answers from a per-unit counter: the first
# TAOS_TEST_ACTIVE_CALLS(<unit>) calls say "active", later ones say
# TAOS_TEST_AFTER_ACTIVE(<unit>) (default "inactive"), so a test can make the
# session settle after a few polls. `show -p LoadState --value taos-status.service`
# answers TAOS_TEST_STATUS_LOADSTATE (default "loaded"); empty counts as no
# answer, which is "not installed". A start whose unit is TAOS_TEST_START_FAIL_UNIT
# exits TAOS_TEST_START_FAIL. A call matching TAOS_TEST_HANG hangs.
SYSTEMCTL_STUB = r"""#!/bin/sh
printf "%s\n" "$*" >>"$TAOS_TEST_SYSTEMCTL_LOG"
case "$*" in
    *"$TAOS_TEST_HANG"*) [ -n "$TAOS_TEST_HANG" ] && sleep 30 ;;
esac
case "$*" in
    is-active\ user@*service)
        # tsk-lnhst2 item 3: the program asks whether the person's user manager
        # is up before it stops the guard. The answer comes from
        # TAOS_TEST_USER_MANAGER_STATE (default "active"); empty = no answer.
        # This case is BEFORE the generic is-active below, so it is reached.
        ans=${TAOS_TEST_USER_MANAGER_STATE-active}
        [ -n "$ans" ] || exit 0
        echo "$ans"
        exit 0 ;;
    is-active\ *)
        unit=${*##* }
        key=$(printf '%s' "$unit" | tr '.' '-')
        cnt_file="$TAOS_TEST_STATE/active-$key"
        n=$(cat "$cnt_file" 2>/dev/null || echo 0)
        n=$((n + 1))
        echo "$n" >"$cnt_file"
        # A unit that must give no answer: the program has to treat no answer as
        # not settled (and, in up_unit(), as not known).
        if [ -n "$TAOS_TEST_NO_ANSWER_UNIT" ] && [ "$unit" = "$TAOS_TEST_NO_ANSWER_UNIT" ]; then
            exit 0
        fi
        # Env names cannot hold hyphens, so the lookup mangles . and - to _.
        envkey=$(printf '%s' "$unit" | tr '.-' '__')
        limit=$(printenv "TAOS_TEST_ACTIVE_CALLS_$envkey")
        if [ -n "$limit" ] && [ "$n" -le "$limit" ]; then
            answer=active
        else
            answer=$(printenv "TAOS_TEST_AFTER_ACTIVE_$envkey")
            answer=${answer:-inactive}
        fi
        echo "$answer"
        # Record the order: an "active" answer is a marker the order test (item
        # 14) compares against the first panel write in the same log.
        if [ "$answer" = active ] && [ -n "$TAOS_TEST_ORDER_LOG" ]; then
            echo "ACTIVE $unit" >>"$TAOS_TEST_ORDER_LOG"
        fi
        exit 0 ;;
    show\ -p\ LoadState\ --value\ taos-status.service)
        echo "${TAOS_TEST_STATUS_LOADSTATE-loaded}"
        exit 0 ;;
    --user\ --machine=*stop\ taos-screen-guard.service)
        [ -n "$TAOS_TEST_GUARD_FAIL" ] && exit "$TAOS_TEST_GUARD_FAIL"
        exit 0 ;;
    --no-block\ stop\ *)
        # tsk-lnhst2 item 2: a session stop that fails names its exit code in
        # the log. The stub fails it via TAOS_TEST_STOP_FAIL.
        [ -n "$TAOS_TEST_STOP_FAIL" ] && exit "$TAOS_TEST_STOP_FAIL"
        exit 0 ;;
    --no-block\ start\ *)
        unit=${*##* }
        if [ -n "$TAOS_TEST_START_FAIL" ] && [ "$unit" = "$TAOS_TEST_START_FAIL_UNIT" ]; then
            exit "$TAOS_TEST_START_FAIL"
        fi
        exit 0 ;;
    start\ *)
        # The native block of tsk-gzy3xj starts the old version WITHOUT
        # --no-block and stays until the ready check answers. TAOS_TEST_BLOCK_START_FAIL
        # makes that stay-once start fail, so the block falls through to the rows.
        [ -n "$TAOS_TEST_BLOCK_START_FAIL" ] && exit "$TAOS_TEST_BLOCK_START_FAIL"
        exit 0 ;;
esac
exit 0
"""

# The logger stand-in records the lines the program logs, next to the root where
# the snapshot never looks.
LOGGER_STUB = '#!/bin/sh\nprintf "%s\\n" "$*" >>"$TAOS_TEST_LOGGER_LOG"\n'


class Rig:
    """A screen file, a unit file, stub systemctl and stub logger on PATH, and
    stand-in console / fb / dpms / bl_power paths under tmp_path."""

    def __init__(self, tmp_path, screen=None, unit_user="10000",
                 panel_off_on_blank=False, **defaults):
        self.dir = tmp_path
        self.defaults = defaults
        self.panel_off_on_blank = panel_off_on_blank
        tmp_path.mkdir(parents=True, exist_ok=True)
        self.screen = tmp_path / "screen"
        if screen is not None:
            self.screen.write_text(screen)
        self.before_screen = self.screen.read_bytes() if self.screen.exists() else None
        self.systemctl_log = tmp_path / "systemctl.log"
        self.logger_log = tmp_path / "logger.log"
        self.state = tmp_path / "state"
        self.state.mkdir()
        self.bindir = tmp_path / "stub-bin"
        self.bindir.mkdir()
        systemctl = self.bindir / "systemctl"
        systemctl.write_text(SYSTEMCTL_STUB)
        systemctl.chmod(0o755)
        logger = self.bindir / "logger"
        logger.write_text(LOGGER_STUB)
        logger.chmod(0o755)
        # A taos-native-apply stand-in (card tsk-gzy3xj): the native block runs
        # it with --back. Like the real apply it removes the trial first (so the
        # block happens once), logs the call, and ends 0 unless
        # TAOS_TEST_APPLY_EXIT says otherwise. Item 7: a real --back installs the
        # way back and CHANGES installed.id, so the stand-in changes it too (to
        # TAOS_TEST_APPLY_BACK_ID, default A) unless TAOS_TEST_APPLY_BACK_SAME=1
        # says the id did not change. The native block only starts the old version
        # when the id CHANGED, so a stand-in that keeps the id would assert the
        # fault the owner measured (bus 17950 item 7).
        apply = self.bindir / "taos-native-apply"
        apply.write_text('#!/bin/sh\n'
                         'if [ "$1" = "--back" ]; then\n'
                         '  rm -f "${TAOS_ROOT}/var/lib/taos-native-session/trial"\n'
                         '  if [ "${TAOS_TEST_APPLY_BACK_SAME:-0}" != "1" ]; then\n'
                         '    printf "%s\\n" "${TAOS_TEST_APPLY_BACK_ID:-A}" > '
                         '"${TAOS_ROOT}/var/lib/taos-native-session/installed.id"\n'
                         '  fi\n'
                         'fi\n'
                         'printf "%s\\n" "$*" >> "$TAOS_TEST_APPLY_LOG"\n'
                         'exit ${TAOS_TEST_APPLY_EXIT:-0}\n')
        apply.chmod(0o755)
        self.apply_log = tmp_path / "apply.log"
        # The unit file the program reads User= from.
        self.unit_file = tmp_path / "taos-mobile.service"
        self.unit_file.write_text("[Service]\nUser=%s\n" % unit_user)
        # Stand-in console, fb0/blank, dpms and bl_power.
        self.console = tmp_path / "tty1"
        self.console.write_text("")
        self.fb_dir = tmp_path / "sys" / "class" / "graphics" / "fb0"
        self.fb_dir.mkdir(parents=True)
        self.fb_blank = self.fb_dir / "blank"
        self.fb_blank.write_text("")
        self.drm_dir = tmp_path / "sys" / "class" / "drm"
        self.connector = self.drm_dir / "card0-DP-1"
        self.connector.mkdir(parents=True)
        (self.connector / "status").write_text("connected\n")
        self.dpms = self.connector / "dpms"
        self.dpms.write_text("On\n")
        self.backlight = tmp_path / "sys" / "class" / "backlight" / "backlight.1"
        self.backlight.mkdir(parents=True)
        self.bl_power = self.backlight / "bl_power"
        self.bl_power.write_text("0\n")
        # A real brightness stand-in next to bl_power: the program must never
        # write it (item 14). Its bytes must stay the same after a run.
        self.brightness = self.backlight / "brightness"
        self.brightness.write_text("123\n")

    def env(self, **extra):
        e = dict(os.environ)
        e["PATH"] = str(self.bindir) + os.pathsep + e.get("PATH", "")
        e["TAOS_SCREEN_FILE"] = str(self.screen)
        e["TAOS_TEST_SYSTEMCTL_LOG"] = str(self.systemctl_log)
        e["TAOS_TEST_LOGGER_LOG"] = str(self.logger_log)
        e["TAOS_TEST_STATE"] = str(self.state)
        e["TAOS_TEST_APPLY_LOG"] = str(self.apply_log)
        # The fallback reads /var/lib/taos-native-session (trial, installed.id,
        # txn/undo) from TAOS_ROOT when it does not run as root (product rule).
        # Point it at the tmp dir so the native block tests can place those files;
        # for the plain tsk-7hzida tests the folder is absent, so nothing changes.
        e["TAOS_ROOT"] = str(self.dir)
        e["TAOS_SCREEN_FALLBACK_CONSOLE"] = str(self.console)
        e["TAOS_SCREEN_FALLBACK_FB_BLANK"] = str(self.fb_blank)
        e["TAOS_SCREEN_FALLBACK_DPMS_GLOB"] = str(self.drm_dir) + "/*/dpms"
        e["TAOS_SCREEN_FALLBACK_BLPOWER_GLOB"] = str(self.backlight.parent) + "/*/bl_power"
        e["TAOS_SCREEN_FALLBACK_UNIT"] = str(self.unit_file)
        # The order log: the systemctl stub appends an "ACTIVE <unit>" line for
        # every "active" answer, and the run() watcher appends a "WRITE fb0"
        # line when fb0/blank is written. The order test compares them.
        self.order_log = self.dir / "order.log"
        e["TAOS_TEST_ORDER_LOG"] = str(self.order_log)
        # Keep the panel retries quick in tests; the real limits stay the card's.
        # A small positive retry lets the stand-in panel (flipped by the watcher
        # when fb0/blank is written) turn off between reads, deterministically.
        e["TAOS_SCREEN_FALLBACK_PANEL_TRIES"] = "3"
        e["TAOS_SCREEN_FALLBACK_PANEL_RETRY"] = "0.05"
        e["TAOS_SCREEN_FALLBACK_QUERY"] = "2"
        e["TAOS_SCREEN_FALLBACK_SETTLE"] = "3"
        # Constructor defaults first, then the call's own overrides.
        for key, val in self.defaults.items():
            e[key] = str(val)
        for key, val in extra.items():
            if val is None:
                e.pop(key, None)
            else:
                e[key] = str(val)
        return e

    def run(self, timeout=30, **extra):
        # When the panel should turn off once the console is blanked, watch for
        # the fb0/blank write and flip dpms to Off, so the dark row exits 0.
        stop = threading.Event()
        watcher = None
        if self.panel_off_on_blank:
            def watch():
                while not stop.is_set():
                    try:
                        if self.fb_blank.read_text() != "":
                            self.dpms.write_text("Off\n")
                            # Record the write in the order log, so the order
                            # test can compare the last active answer against
                            # the first panel write.
                            try:
                                with open(self.order_log, "a",
                                          encoding="utf-8") as fh:
                                    fh.write("WRITE fb0\n")
                            except OSError:
                                pass
                            return
                    except OSError:
                        pass
                    time.sleep(0.02)
            watcher = threading.Thread(target=watch, daemon=True)
            watcher.start()
        try:
            return subprocess.run(
                [str(SCRIPT)], env=self.env(**extra),
                capture_output=True, text=True, timeout=timeout)
        finally:
            stop.set()
            if watcher:
                watcher.join(timeout=2)

    def systemctl_calls(self):
        if not self.systemctl_log.exists():
            return []
        return self.systemctl_log.read_text().splitlines()

    def starts(self):
        return [c for c in self.systemctl_calls() if "--no-block start" in c]

    def stops(self):
        return [c for c in self.systemctl_calls() if "--no-block stop" in c]

    def guard_stops(self):
        return [c for c in self.systemctl_calls() if "stop taos-screen-guard.service" in c]

    def user_manager_queries(self):
        # tsk-lnhst2 item 3: the is-active user@<uid>.service question the
        # program asks before it stops the guard.
        return [c for c in self.systemctl_calls() if c.startswith("is-active user@")]

    def apply_runs(self):
        """The taos-native-apply calls the native block made, one per line."""
        try:
            return self.apply_log.read_text().splitlines()
        except OSError:
            return []

    def logged(self):
        return self.logger_log.read_text() if self.logger_log.exists() else ""

    def panel_written(self):
        """True when the program wrote to fb0/blank or bl_power."""
        try:
            return self.fb_blank.read_text() != "" or self.bl_power.read_text() != "0\n"
        except OSError:
            return False


def unit(name="taos-screen-fallback"):
    import configparser
    c = configparser.ConfigParser(strict=False, interpolation=None)
    c.optionxform = str
    c.read_string(UNIT.read_text())
    return c


# ---- the table ------------------------------------------------------------------------------
@needs_no_root
class TestTable:
    """Every row of the card's table starts the one unit it names."""

    @pytest.mark.parametrize("value", ["kiosk\n", "native-once\n", "", "banana\n", "  \n"])
    def test_kiosk_rows_start_the_kiosk(self, tmp_path, value):
        r = Rig(tmp_path, screen=value)
        done = r.run()
        assert done.returncode == 0, done.stderr
        assert r.starts() == ["--no-block start taos-kiosk.service"]
        # A kiosk row never stops the session or the guard, and never writes the panel.
        assert r.stops() == []
        assert r.guard_stops() == []
        assert not r.panel_written()

    def test_missing_setting_starts_the_kiosk(self, tmp_path):
        r = Rig(tmp_path)  # no screen file at all
        done = r.run()
        assert done.returncode == 0, done.stderr
        assert r.starts() == ["--no-block start taos-kiosk.service"]

    @pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 0000 file anyway")
    def test_unreadable_setting_starts_the_kiosk(self, tmp_path):
        r = Rig(tmp_path, screen="native\n")
        r.screen.chmod(0)
        done = r.run()
        assert done.returncode == 0, done.stderr
        assert r.starts() == ["--no-block start taos-kiosk.service"]
        r.screen.chmod(stat.S_IRUSR | stat.S_IWUSR)

    def test_native_with_status_installed_starts_status(self, tmp_path):
        r = Rig(tmp_path, screen="native\n")
        done = r.run()  # LoadState defaults to "loaded"
        assert done.returncode == 0, done.stderr
        assert r.starts() == ["--no-block start taos-status.service"]
        # The row without the kiosk stops the hung session first (card point 1).
        assert r.stops() == ["--no-block stop taos-mobile.service"]

    def test_status_with_status_installed_starts_status(self, tmp_path):
        r = Rig(tmp_path, screen="status\n")
        done = r.run()
        assert done.returncode == 0, done.stderr
        assert r.starts() == ["--no-block start taos-status.service"]
        assert r.stops() == ["--no-block stop taos-mobile.service"]

    @pytest.mark.parametrize("value", ["native\n", "status\n"])
    def test_native_or_status_without_status_page_is_dark(self, tmp_path, value):
        r = Rig(tmp_path, screen=value, TAOS_TEST_STATUS_LOADSTATE="not-found",
                panel_off_on_blank=True)
        done = r.run()
        assert done.returncode == 0, done.stderr
        # Nothing is started at all in the dark row.
        assert r.starts() == []
        # The log line is there.
        assert "no status page is installed" in r.logged()

    def test_installed_needs_the_word_loaded(self, tmp_path):
        # An empty answer from systemctl is "no answer", which is not installed.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="",
                panel_off_on_blank=True)
        done = r.run()
        assert done.returncode == 0, done.stderr
        assert r.starts() == []
        assert "no status page is installed" in r.logged()


# ---- the two rows without the kiosk stop the session and the guard --------------------------
@needs_no_root
class TestStopBeforeDark:
    """Both rows without the kiosk first stop the session and the guard."""

    @pytest.mark.parametrize("value", ["native\n", "status\n"])
    def test_stops_the_session_once(self, tmp_path, value):
        r = Rig(tmp_path, screen=value, TAOS_TEST_STATUS_LOADSTATE="not-found")
        r.run()
        assert r.stops() == ["--no-block stop taos-mobile.service"]

    @pytest.mark.parametrize("value", ["native\n", "status\n"])
    def test_stops_the_guard_once_with_the_unit_uid(self, tmp_path, value):
        r = Rig(tmp_path, screen=value, TAOS_TEST_STATUS_LOADSTATE="not-found")
        r.run()
        assert r.guard_stops() == [
            "--user --machine=10000@.host stop taos-screen-guard.service"]

    def test_the_uid_is_read_from_the_unit_file_not_written_twice(self, tmp_path):
        r = Rig(tmp_path, screen="native\n", unit_user="12345",
                TAOS_TEST_STATUS_LOADSTATE="not-found")
        r.run()
        assert r.guard_stops() == [
            "--user --machine=12345@.host stop taos-screen-guard.service"]

    def test_a_guard_stop_that_fails_is_only_logged(self, tmp_path):
        # The guard stop failing must not change the outcome: still exit 0, still
        # dark. The stop is asked, it fails, and its failure goes to the log as
        # one line (the stub makes the guard stop fail via TAOS_TEST_GUARD_FAIL).
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                panel_off_on_blank=True, TAOS_TEST_GUARD_FAIL=5)
        done = r.run()
        assert done.returncode == 0, done.stderr
        # The guard was asked to stop (and failed), the session was stopped.
        assert r.guard_stops() != []
        assert r.stops() == ["--no-block stop taos-mobile.service"]
        # The failure is logged as one line.
        assert "could not stop the screen guard" in r.logged()

    def test_never_starts_the_session(self, tmp_path):
        # No loop: taos-mobile.service is never started, only stopped.
        for value in ("native\n", "status\n", "kiosk\n"):
            r = Rig(tmp_path / value.strip(), screen=value)
            r.run()
            assert not [c for c in r.systemctl_calls() if "start taos-mobile.service" in c]

    @pytest.mark.parametrize("value", ["native\n", "status\n"])
    def test_never_writes_the_setting(self, tmp_path, value):
        r = Rig(tmp_path, screen=value, TAOS_TEST_STATUS_LOADSTATE="not-found")
        r.run()
        after = r.screen.read_bytes() if r.screen.exists() else None
        assert after == r.before_screen


# ---- systemctl hanging or giving no answer --------------------------------------------------
@needs_no_root
class TestNoAnswer:
    """No answer from systemctl counts as not installed; a hang is no answer."""

    def test_status_loadstate_hang_is_not_installed(self, tmp_path):
        r = Rig(tmp_path, screen="native\n", panel_off_on_blank=True)
        # Hang the show call; the program's query timeout reads it as no answer,
        # which is not installed. The stub's hang (30 s) outlasts the query
        # limit, so the query times out and is read as no answer; the run limit
        # is longer than the hang so the program finishes on its own.
        done = r.run(timeout=60, TAOS_TEST_HANG="show -p LoadState")
        assert done.returncode == 0, done.stderr
        assert r.starts() == []
        assert "no status page is installed" in r.logged()

    def test_status_loadstate_no_answer_is_not_installed(self, tmp_path):
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="",
                panel_off_on_blank=True)
        done = r.run()
        assert done.returncode == 0, done.stderr
        assert r.starts() == []


# ---- the chosen start failing ---------------------------------------------------------------
@needs_no_root
class TestStartFails:
    """When the chosen start fails: log it, exit 1, start nothing else."""

    def test_status_start_fails_exits_1_starts_nothing_else(self, tmp_path):
        r = Rig(tmp_path, screen="native\n")
        done = r.run(TAOS_TEST_START_FAIL=5, TAOS_TEST_START_FAIL_UNIT="taos-status.service")
        assert done.returncode == 1
        assert r.starts() == ["--no-block start taos-status.service"]
        assert r.logged() != ""

    def test_kiosk_start_fails_exits_1(self, tmp_path):
        r = Rig(tmp_path, screen="kiosk\n")
        done = r.run(TAOS_TEST_START_FAIL=1, TAOS_TEST_START_FAIL_UNIT="taos-kiosk.service")
        assert done.returncode == 1
        assert r.starts() == ["--no-block start taos-kiosk.service"]


# ---- the setting file is byte for byte the same after each run ------------------------------
@needs_no_root
class TestSettingUntouched:
    def test_setting_unchanged_for_every_row(self, tmp_path):
        for value in ("kiosk\n", "native\n", "status\n", "native-once\n", "", "banana\n"):
            sub = tmp_path / (value.strip() or "empty")
            sub.mkdir()
            r = Rig(sub, screen=value, TAOS_TEST_STATUS_LOADSTATE="not-found")
            r.run()
            after = r.screen.read_bytes() if r.screen.exists() else None
            assert after == r.before_screen, value


# ---- the unit file ---------------------------------------------------------------------------
class TestUnitFile:
    def test_unit_file(self):
        u = unit()
        assert u["Unit"]["Description"]
        assert u["Service"]["Type"] == "oneshot"
        assert u["Service"]["ExecStart"] == "/usr/local/bin/taos-screen-fallback"
        # Never refused for being started often: the fallback may run twice.
        assert u["Unit"]["StartLimitIntervalSec"] == "0"
        # It must run again at the next failure, so no RemainAfterExit.
        assert "RemainAfterExit" not in u["Service"]
        # No [Install]: it is only started by OnFailure.
        assert not u.has_section("Install")
        # The dark row can wait for the session and retry the panel; every
        # systemctl question is limited to 5 s, so the unit is killed at 120 s
        # (item 6, replaces the 60 of the card).
        assert int(u["Service"]["TimeoutStartSec"]) >= 120


# ---- the dark row: OLED, dark must be dark --------------------------------------------------
@needs_no_root
class TestDark:
    """Only in the row without a status page: the panel is switched dark."""

    def test_console_gets_the_dark_sequence(self, tmp_path):
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                panel_off_on_blank=True)
        r.run()
        assert "\x1b[9;1]" in r.console.read_text()

    def test_fb_blank_gets_four(self, tmp_path):
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                panel_off_on_blank=True)
        r.run()
        assert r.fb_blank.read_text() == "4"

    def test_panel_off_exits_zero_bl_power_untouched(self, tmp_path):
        # A stand-in panel that turns Off once fb0/blank is written: the program
        # must exit 0 and leave bl_power alone.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                panel_off_on_blank=True)
        done = r.run()
        assert done.returncode == 0, done.stderr
        assert r.bl_power.read_text() == "0\n"

    def test_panel_stays_on_writes_bl_power_logs_and_exits_one(self, tmp_path):
        # dpms stays On: after the tries the program writes bl_power, logs, exit 1.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found")
        r.dpms.write_text("On\n")
        done = r.run()
        assert done.returncode == 1
        assert r.bl_power.read_text() == "4"
        assert "the panel could not be switched off" in r.logged()

    def test_never_writes_brightness(self, tmp_path):
        # The card forbids writing brightness (it would stay for the next
        # session). A real brightness stand-in sits next to bl_power; its bytes
        # must stay the same after a run, and the only sys files written are
        # blank and bl_power.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                panel_off_on_blank=True)
        bright_before = r.brightness.read_bytes()
        r.run()
        assert r.brightness.read_bytes() == bright_before
        written = []
        sys_root = r.dir / "sys"
        for p in r.dir.rglob("*"):
            # Only files under the sys stand-in dir (a real path containment, so
            # systemctl.log, which also starts with "sys", is not caught).
            if p.is_file() and sys_root in p.parents:
                try:
                    if p.read_text() not in ("", "0\n", "On\n", "Off\n",
                                             "connected\n", "123\n"):
                        written.append(p.name)
                except OSError:
                    pass
        assert set(written) <= {"blank", "bl_power"}

    def test_nothing_written_while_the_session_is_still_active(self, tmp_path):
        # is-active taos-mobile.service always says active: the program waits the
        # whole settle window and never writes the panel. The run ends on the
        # settle limit, not on a timeout that would hide a write.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                TAOS_TEST_ACTIVE_CALLS_taos_mobile_service="100000")
        r.run(TAOS_SCREEN_FALLBACK_SETTLE="1")
        # The settle window passed and the panel was never written.
        assert not r.panel_written()

    def test_writes_only_after_the_session_settles(self, tmp_path):
        # The session is active for two polls, then settles. The program waits,
        # then writes the panel. The card asks for the ORDER: the last `active`
        # answer must come before the first panel write. The order log records
        # an ACTIVE line per active answer and a WRITE line per fb0/blank write,
        # in the order they happened.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                panel_off_on_blank=True)
        done = r.run(TAOS_TEST_ACTIVE_CALLS_taos_mobile_service="2")
        assert done.returncode == 0, done.stderr
        assert r.fb_blank.read_text() == "4"
        lines = r.order_log.read_text().splitlines()
        first_write = next(i for i, ln in enumerate(lines) if ln.startswith("WRITE"))
        last_active = max(i for i, ln in enumerate(lines) if ln.startswith("ACTIVE"))
        # The last active answer is before the first write: the write did not
        # come first (the old check passed when it did).
        assert last_active < first_write, lines

    def test_kiosk_starting_writes_nothing(self, tmp_path):
        # The session settled, but taos-kiosk is starting: nothing is written.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found")
        r.run(TAOS_TEST_AFTER_ACTIVE_taos_kiosk_service="activating")
        assert not r.panel_written()

    @pytest.mark.parametrize("value", ["kiosk\n", "native\n"])
    def test_rows_with_kiosk_or_status_page_write_nothing(self, tmp_path, value):
        # kiosk row, and native with a status page installed: no panel writes.
        r = Rig(tmp_path, screen=value)
        r.run()
        assert not r.panel_written()

    def test_a_second_run_changes_nothing(self, tmp_path):
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                panel_off_on_blank=True)
        r.run()
        fb = r.fb_blank.read_text()
        bl = r.bl_power.read_text()
        # A second run writes the panel files again with the same bytes and never
        # starts the session.
        r.run()
        assert r.fb_blank.read_text() == fb
        assert r.bl_power.read_text() == bl
        assert not [c for c in r.systemctl_calls() if "start taos-mobile.service" in c]

    def test_the_dark_row_logs_the_repair_line(self, tmp_path):
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found")
        r.run()
        assert "repair over ssh or USB" in r.logged()


# ---- the session never settles (item 1) ------------------------------------------------------
@needs_no_root
class TestNeverSettles:
    """A session that never settles: the program writes nothing, logs that it did
    not stop and the screen may still be lit, repair over ssh or USB, exit 1."""

    def test_session_never_settles_writes_nothing_logs_and_exits_one(self, tmp_path):
        # is-active taos-mobile.service always says active: the settle window
        # runs out and the program must not write the panel.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                TAOS_TEST_ACTIVE_CALLS_taos_mobile_service="100000")
        done = r.run(TAOS_SCREEN_FALLBACK_SETTLE="1")
        assert done.returncode == 1, done.stderr
        assert not r.panel_written()
        assert "the session did not stop" in r.logged()
        assert "the screen may still be lit" in r.logged()
        assert "repair over ssh or USB" in r.logged()

    def test_a_deactivating_session_never_settles(self, tmp_path):
        # is-active says deactivating for ever: also not settled.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                TAOS_TEST_AFTER_ACTIVE_taos_mobile_service="deactivating",
                TAOS_TEST_ACTIVE_CALLS_taos_mobile_service="100000")
        done = r.run(TAOS_SCREEN_FALLBACK_SETTLE="1")
        assert done.returncode == 1, done.stderr
        assert not r.panel_written()
        assert "the session did not stop" in r.logged()


# ---- settled means exactly inactive or failed; no answer is not settled (item 2) --------------
@needs_no_root
class TestSettledWords:
    """wait_for_session_settled() takes every word except active/deactivating as
    settled, so NO ANSWER counts as stopped (and it then writes blank and
    bl_power), and `activating` too. Settled = only `inactive` or `failed`."""

    def test_no_answer_is_not_settled(self, tmp_path):
        # systemctl gives no answer for taos-mobile.service: not settled, so the
        # program writes nothing, logs, exit 1.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                TAOS_TEST_NO_ANSWER_UNIT="taos-mobile.service")
        done = r.run(TAOS_SCREEN_FALLBACK_SETTLE="1")
        assert done.returncode == 1, done.stderr
        assert not r.panel_written()
        assert "the session did not stop" in r.logged()

    def test_activating_is_not_settled(self, tmp_path):
        # is-active says activating for ever: not settled.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                TAOS_TEST_AFTER_ACTIVE_taos_mobile_service="activating",
                TAOS_TEST_ACTIVE_CALLS_taos_mobile_service="100000")
        done = r.run(TAOS_SCREEN_FALLBACK_SETTLE="1")
        assert done.returncode == 1, done.stderr
        assert not r.panel_written()
        assert "the session did not stop" in r.logged()

    def test_failed_counts_as_settled(self, tmp_path):
        # is-active says failed: settled, the dark row runs.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                TAOS_TEST_AFTER_ACTIVE_taos_mobile_service="failed",
                panel_off_on_blank=True)
        done = r.run()
        assert done.returncode == 0, done.stderr
        assert r.fb_blank.read_text() == "4"

    def test_up_unit_no_answer_writes_nothing_logs_and_exits_one(self, tmp_path):
        # In any_up() no answer = not known = write nothing, log it, exit 1. The
        # session settles (inactive), but one of the other three units gives no
        # answer: the program must not write the panel.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                TAOS_TEST_NO_ANSWER_UNIT="taos-kiosk.service")
        done = r.run()
        assert done.returncode == 1, done.stderr
        assert not r.panel_written()
        assert "systemctl gave no answer" in r.logged()

    def test_another_screen_unit_up_logs_it_and_exits_zero(self, tmp_path):
        # When another screen unit really is up: exit 0 as now, plus one log line
        # that names it.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                TAOS_TEST_AFTER_ACTIVE_taos_kiosk_service="active")
        done = r.run()
        assert done.returncode == 0, done.stderr
        assert not r.panel_written()
        assert "taos-kiosk.service is up" in r.logged()
        assert "the panel is left alone" in r.logged()


# ---- no panel whose dpms can be read (item 3) --------------------------------------------------
@needs_no_root
class TestNoPanel:
    """panel_state() has three answers (on / off / None). The old code read no
    panel as dark (exit 0); now None after the tries writes bl_power too, logs
    that the panel state could not be read, and exits 1. Still On and bl_power
    missing or refused: exit 1 but the log line still goes out (the log must
    never hang on a write)."""

    def test_dpms_unreadable_writes_bl_power_logs_and_exits_one(self, tmp_path):
        # The dpms file is removed before the run: panel_state() reads None for
        # every try (no panel whose dpms can be read). The program writes bl_power
        # too, logs that the panel state could not be read, exit 1. (The old code
        # exited 0 here, as if dark.)
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found")
        r.dpms.unlink()
        done = r.run()
        assert done.returncode == 1, done.stderr
        assert r.bl_power.read_text() == "4"
        assert "the panel state could not be read" in r.logged()

    def test_still_on_and_bl_power_refused_still_logs(self, tmp_path):
        # dpms stays On and bl_power is read-only: the write is refused, but the
        # log line still goes out (the log must never hang on a write), exit 1.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found")
        r.dpms.write_text("On\n")
        r.bl_power.chmod(0o444)
        try:
            done = r.run()
            assert done.returncode == 1, done.stderr
            assert "the panel could not be switched off" in r.logged()
        finally:
            r.bl_power.chmod(0o644)


# ---- the numeric overrides count only when not root (item 5) -----------------------------------
class TestOverrideRule:
    """The docstring says all TAOS_SCREEN_FALLBACK_* count only when not root.
    The number ones (tries, retry, query, settle) once counted as root too. Same rule
    for all now. The tests run as a normal user, so this checks the code reads the
    same way for paths and numbers: the numeric getters gate on euid."""

    def test_numeric_getters_gate_on_euid(self):
        # Read the program source and check the numeric override helpers gate on
        # geteuid() == 0, the same as the path overrides.
        src = SCRIPT.read_text()
        for fn in ("_env_int", "_env_float"):
            start = src.index("def %s(" % fn)
            body = src[start:src.index("\n\n\n", start)]
            assert "os.geteuid() == 0" in body, fn

    def test_query_limit_is_five_seconds(self):
        # Item 6: every systemctl question is limited to 5 s.
        src = SCRIPT.read_text()
        assert "QUERY_TIMEOUT = 5" in src


# ---- tsk-lnhst2: the five small points from the PR #111 root review ----------------------------
@needs_no_root
class TestLnHst2:
    """One test for each of card points 1 to 5: the log line, the systemctl calls
    and the exit code."""

    # Point 1: the queued jobs (--no-block stop / start) are limited to 10 s, and
    # the worst case together with the other limits stays under 100 s.
    def test_stop_timeout_is_ten_seconds(self):
        src = SCRIPT.read_text()
        assert "STOP_TIMEOUT = 10" in src
        # Card tsk-gzy3xj: the native block adds 30 (settle) + 660 (--back) + 70
        # (the one start) to the 120 the dark row needs, and --back gets 30 s more after
        # its SIGTERM: 120 + 30 + 660 + 30 + 70 = 910, set 930.
        assert int(unit()["Service"]["TimeoutStartSec"]) == 930
        # The unit can run an install: switched off in it, the installer needs the
        # time for its undo, as in taos-screen.service, not systemd's default.
        assert int(unit()["Service"]["TimeoutStopSec"]) == 300
        assert int(unit("taos-screen")["Service"]["TimeoutStopSec"]) == 300

    def test_worst_case_stays_under_the_unit_limit(self):
        # The dark row, the longest way, with every command hanging up to its limit.
        # The limits are read from the source, so a change is caught.
        src = SCRIPT.read_text()

        def num(name):
            return int(re.search(r"^%s = (\d+)$" % name, src, re.M).group(1))
        log = num("LOG_TIMEOUT")
        worst = (num("STOP_TIMEOUT") + log              # the session stop fails
                 + log                                  # no usable User=
                 + num("GUARD_TIMEOUT")                 # is the user manager up
                 + num("GUARD_TIMEOUT") + log           # the guard stop fails
                 + num("QUERY_TIMEOUT")                 # is a status page installed
                 + num("SETTLE_TIMEOUT")                # the session settles ...
                 + num("QUERY_TIMEOUT") + 1             # ... in the last round
                 + 4 * num("QUERY_TIMEOUT")             # up_unit: four units
                 + log                                  # before the panel
                 + num("PANEL_TRIES") * num("PANEL_RETRY")
                 + log)                                 # after the panel
        assert worst == 111
        assert worst < int(unit()["Service"]["TimeoutStartSec"])

    # Point 2: a session stop that fails is logged with its exit code, in both
    # rows without the kiosk; the run goes on as now.
    @pytest.mark.parametrize("value", ["native\n", "status\n"])
    def test_a_failed_session_stop_is_logged_with_its_code(self, tmp_path, value):
        r = Rig(tmp_path, screen=value, TAOS_TEST_STATUS_LOADSTATE="not-found",
                panel_off_on_blank=True, TAOS_TEST_STOP_FAIL=7)
        done = r.run()
        # The run goes on: still exit 0, still dark.
        assert done.returncode == 0, done.stderr
        assert r.fb_blank.read_text() == "4"
        # One line names the exit code.
        assert "could not stop taos-mobile.service (7)" in r.logged()

    # Point 3: the guard stop is asked only when the person's user manager is up.
    # inactive or failed: skip the guard stop, no log line about a failure.
    @pytest.mark.parametrize("state", ["inactive", "failed"])
    def test_guard_stop_skipped_when_the_user_manager_is_not_up(self, tmp_path, state):
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                panel_off_on_blank=True, TAOS_TEST_USER_MANAGER_STATE=state)
        done = r.run()
        assert done.returncode == 0, done.stderr
        # The manager was asked (one query)...
        assert len(r.user_manager_queries()) == 1
        # ...and the guard was NOT stopped, and nothing about a guard failure.
        assert r.guard_stops() == []
        assert "guard" not in r.logged()
        # The run still went dark.
        assert r.fb_blank.read_text() == "4"

    @pytest.mark.parametrize("state", ["active", "activating", "deactivating"])
    def test_guard_stop_happens_when_the_user_manager_is_up(self, tmp_path, state):
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                panel_off_on_blank=True, TAOS_TEST_USER_MANAGER_STATE=state)
        done = r.run()
        assert done.returncode == 0, done.stderr
        assert len(r.user_manager_queries()) == 1
        # Exactly one guard stop.
        assert len(r.guard_stops()) == 1

    def test_guard_stop_happens_when_the_manager_gives_no_answer(self, tmp_path):
        # No answer = stop the guard as now (one stop).
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                panel_off_on_blank=True, TAOS_TEST_USER_MANAGER_STATE="")
        done = r.run()
        assert done.returncode == 0, done.stderr
        assert len(r.user_manager_queries()) == 1
        assert len(r.guard_stops()) == 1

    # Point 4: User= missing, unreadable or not a number: still use 10000, but
    # log one line that says so.
    def test_a_bad_user_line_falls_back_to_10000_and_logs(self, tmp_path):
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                panel_off_on_blank=True, unit_user="banana")
        done = r.run()
        assert done.returncode == 0, done.stderr
        # The guard stop used 10000...
        assert r.guard_stops() == [
            "--user --machine=10000@.host stop taos-screen-guard.service"]
        # ...and one line says the User= could not be read.
        assert "could not read User=" in r.logged()

    def test_a_missing_user_line_falls_back_to_10000_and_logs(self, tmp_path):
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                panel_off_on_blank=True)
        # A unit file with no User= line at all.
        r.unit_file.write_text("[Service]\nExecStart=/bin/true\n")
        done = r.run()
        assert done.returncode == 0, done.stderr
        assert r.guard_stops() == [
            "--user --machine=10000@.host stop taos-screen-guard.service"]
        assert "could not read User=" in r.logged()

    # Point 5: the dark-row log is split around go_dark(). Before the panel is
    # switched off: "the native session failed, no status page is installed,
    # repair over ssh or USB" (no "the screen stays dark"). After go_dark()
    # returned 0: "the screen is dark". After 1: its own line says why.
    def test_dark_row_logs_before_and_after(self, tmp_path):
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found",
                panel_off_on_blank=True)
        done = r.run()
        assert done.returncode == 0, done.stderr
        log = r.logged()
        # Before the panel: the failure, no status page, repair line.
        assert "the native session failed" in log
        assert "no status page is installed" in log
        assert "repair over ssh or USB" in log
        # After go_dark() returned 0: the screen is dark.
        assert log.index("the native session failed") < log.index("the screen is dark")
        # The old combined line is gone.
        assert "the screen stays dark" not in log

    def test_panel_stays_on_has_no_is_dark_line(self, tmp_path):
        # With a panel that stays On the words "is dark" are not in the log.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_STATUS_LOADSTATE="not-found")
        r.dpms.write_text("On\n")
        done = r.run()
        assert done.returncode == 1, done.stderr
        log = r.logged()
        assert "is dark" not in log
        # Its own line says why.
        assert "the panel could not be switched off" in log


# ---- the tests never call the real systemctl ------------------------------------------------
class TestNoRealSystemctl:
    def test_stub_is_first(self, tmp_path):
        r = Rig(tmp_path, screen="kiosk\n")
        env = r.env()
        assert env["PATH"].split(os.pathsep)[0] == str(r.bindir)


# ---- the native block (card tsk-gzy3xj) ------------------------------------------------------
# The block runs only when the setting is native AND the trial is `tried <ID>`
# with the ID in installed.id. It then stops the session, runs
# taos-native-apply --back (which removes the trial), and starts the old version
# ONCE, staying until the ready check answers. It must not run the tsk-7hzida
# rows, and it must not run twice.
NEEDS_ROOT_OVERRIDE = pytest.mark.skipif(
    os.geteuid() == 0, reason="the state folder is read from TAOS_ROOT when not root")


@NEEDS_ROOT_OVERRIDE
class TestNativeBlock:
    def state_dir(self, tmp_path):
        d = tmp_path / "var" / "lib" / "taos-native-session"
        (d / "current").mkdir(parents=True)
        (d / "trial").write_text("tried B\n")
        (d / "installed.id").write_text("B\n")
        return d

    def test_tried_with_installed_id_starts_the_old_version_once(self, tmp_path):
        r = Rig(tmp_path, screen="native\n")
        self.state_dir(tmp_path)
        done = r.run()
        assert done.returncode == 0, done.stderr
        # --back ran, the old version started once and the run ended here:
        # neither the kiosk nor the status row ran, the panel was not touched.
        assert r.starts() == []
        assert "--back" in r.apply_runs()
        assert not r.panel_written()
        # The block settles BOTH session units before --back.
        assert r.stops() == ["--no-block stop taos-mobile.service",
                             "--no-block stop taos-mobile-ready.service"]

    def test_back_that_did_not_change_the_id_runs_the_rows(self, tmp_path):
        # Item 7 (bus 17950): --back that changes NOTHING (no previous, or the
        # way back was not installed) must NOT start the version that just failed
        # once more. The stand-in keeps installed.id the same, so the block runs
        # the tsk-7hzida rows instead of staying on the old version.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_APPLY_BACK_SAME=1)
        self.state_dir(tmp_path)
        done = r.run()
        assert done.returncode == 0, done.stderr
        assert "--back" in r.apply_runs()
        # The block did not stay on an old version: the rows ran (status started).
        assert "--no-block start taos-status.service" in r.starts()
        # And the "old version is installed; starting it once" line was NOT logged.
        assert "starting it once" not in r.logged()

    def test_old_version_fails_too_no_loop_and_the_rows_run(self, tmp_path):
        # Card test (g): no loop when the old version fails too, and then the rows
        # of tsk-7hzida do run. The block starts the old version ONCE and stays
        # until the ready check answers; when that start fails (the old version
        # fails too), the block does NOT start it again - it falls through to the
        # tsk-7hzida rows. A second fallback run does not loop either.
        r = Rig(tmp_path, screen="native\n", TAOS_TEST_BLOCK_START_FAIL=1)
        self.state_dir(tmp_path)
        done = r.run()
        assert done.returncode == 0, done.stderr
        # --back ran and the old version was started once (the stay-once start).
        assert "--back" in r.apply_runs()
        starts_of_old = [c for c in r.systemctl_calls()
                         if c == "start taos-mobile.service taos-mobile-ready.service"]
        assert len(starts_of_old) == 1, "the old version was started exactly once"
        # The start failed (the old version fails too), so the block fell through
        # to the tsk-7hzida rows: a status page was started.
        assert "--no-block start taos-status.service" in r.starts()
        # No loop: a second fallback run does not start the old version again.
        r.apply_log.write_text("")
        second = r.run()
        assert second.returncode == 0, second.stderr
        starts_of_old_2 = [c for c in r.systemctl_calls()
                           if c == "start taos-mobile.service taos-mobile-ready.service"]
        assert len(starts_of_old_2) == 1, "no loop: the old version is not started again"

    def test_the_block_runs_once_and_not_again(self, tmp_path):
        # --back removes the trial, so a second run finds no trial and the
        # block must stay out. The old version is started exactly once.
        r = Rig(tmp_path, screen="native\n")
        self.state_dir(tmp_path)
        first = r.run()
        assert first.returncode == 0, first.stderr
        assert len(r.apply_runs()) == 1
        starts_after_first = len([c for c in r.systemctl_calls()
                                  if c == "start taos-mobile.service taos-mobile-ready.service"])
        r.apply_log.write_text("")  # reset, keep the systemctl log for counting
        second = r.run()
        assert second.returncode == 0, second.stderr
        assert r.apply_runs() == []  # the block did not run again
        starts_after_second = len([c for c in r.systemctl_calls()
                                   if c == "start taos-mobile.service taos-mobile-ready.service"])
        assert starts_after_second == starts_after_first  # started once, not twice

    def test_without_the_trial_the_block_does_not_run(self, tmp_path):
        r = Rig(tmp_path, screen="native\n")
        # installed.id present, but no trial: the block must stay out.
        d = tmp_path / "var" / "lib" / "taos-native-session"
        d.mkdir(parents=True)
        (d / "installed.id").write_text("B\n")
        done = r.run()  # LoadState defaults to "loaded"
        assert done.returncode == 0, done.stderr
        assert r.apply_runs() == []
        assert r.starts() == ["--no-block start taos-status.service"]

    def test_trial_that_is_not_tried_does_not_run_the_block(self, tmp_path):
        r = Rig(tmp_path, screen="native\n")
        d = self.state_dir(tmp_path)
        (d / "trial").write_text("new B\n")  # a trial that was not tried
        done = r.run()
        assert done.returncode == 0, done.stderr
        assert r.apply_runs() == []
        assert r.starts() == ["--no-block start taos-status.service"]

    def test_journal_left_no_install_the_rows_run(self, tmp_path):
        r = Rig(tmp_path, screen="native\n")
        self.state_dir(tmp_path)
        (r.dir / "var" / "lib" / "taos-native-session" / "txn").mkdir(parents=True)
        (r.dir / "var" / "lib" / "taos-native-session" / "txn" / "undo").write_text("x\n")
        done = r.run()  # LoadState defaults to "loaded"
        assert done.returncode == 0, done.stderr
        assert r.apply_runs() == []
        # The rows ran: a status page was started.
        assert "--no-block start taos-status.service" in r.starts()

    def test_settle_timeout_the_rows_run(self, tmp_path):
        r = Rig(tmp_path, screen="native\n")
        self.state_dir(tmp_path)
        # Both session units stay "active": the settle never answers.
        done = r.run(TAOS_TEST_ACTIVE_CALLS_taos_mobile_service=100,
                     TAOS_TEST_ACTIVE_CALLS_taos_mobile_ready_service=100,
                     TAOS_SCREEN_FALLBACK_NATIVE_SETTLE=0)
        assert done.returncode == 0, done.stderr
        assert r.apply_runs() == []
        assert "--no-block start taos-status.service" in r.starts()
