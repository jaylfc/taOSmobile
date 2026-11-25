"""The kiosk's own helpers prove they are the console with a file, not a constant.

The controller treats a loopback request as this device's own screen only when
it carries the per-boot secret in /run/taos/console-secret. Every script here
that calls the controller as the console must therefore:

* send that secret as an X-taOS-Console header,
* hand it to curl on STDIN (`curl -K -`), never on argv or in the environment,
* read it fresh on each call (it changes every boot),
* refuse to call at all, and say so once, when the file is missing or unusable.

The launcher must start the browser at the URL `taos-console-url` prints (it
carries a one-time ticket) and must never start it at an unauthenticated URL.

Run: python3 -m pytest -q pmos/kiosk/test_console_secret_callers.py
"""
import os
import pathlib
import signal
import stat
import subprocess
import time

import pytest

HERE = pathlib.Path(__file__).resolve().parent
BIN = HERE / "bin"
SECRET = "c0ffee5ec12e7-0123456789abcdef-DEADBEEF"
BASE = "http://127.0.0.1:6969"


def _exe(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class Rig:
    """Stubs on PATH that record what the script under test did."""

    def __init__(self, tmp_path, secret=SECRET, secret_mode=0o600):
        self.tmp = tmp_path
        self.bin = tmp_path / "stubs"
        self.bin.mkdir()
        self.run_dir = tmp_path / "run"
        self.run_dir.mkdir()
        self.secret_file = tmp_path / "console-secret"
        if secret is not None:
            self.secret_file.write_text(secret + "\n1234-boot-id\n")
            self.secret_file.chmod(secret_mode)
        # curl: argv, environment and stdin config, one set per call.
        _exe(self.bin / "curl",
             '#!/bin/sh\n'
             'n=$(ls "%(d)s" 2>/dev/null | grep -c "^curl.argv" || true)\n'
             'printf "%%s\\n" "$@" > "%(d)s/curl.argv.$n"\n'
             'env > "%(d)s/curl.env.$n"\n'
             'cat > "%(d)s/curl.stdin.$n"\n'
             'printf \'{"state":"idle"}\'\n' % {"d": tmp_path})
        _exe(self.bin / "logger", '#!/bin/sh\necho "$*" >> "%s/logger.log"\n' % tmp_path)
        # A lit panel, so the scripts take their ordinary path.
        _exe(self.bin / "swaymsg",
             '#!/bin/sh\ncase "$*" in *get_outputs*) printf \'[{"power": true}]\\n\' ;; esac\nexit 0\n')
        _exe(self.bin / "busctl", "#!/bin/sh\nexit 1\n")
        self.env = dict(
            os.environ,
            PATH="%s:%s" % (self.bin, os.environ["PATH"]),
            XDG_RUNTIME_DIR=str(self.run_dir),
            TAOS_CONSOLE_SECRET_FILE=str(self.secret_file),
        )
        self.env.pop("TAOS_PORT", None)

    # -- what the stubs saw -------------------------------------------------
    def calls(self):
        return sorted(p.name.split(".")[-1] for p in self.tmp.glob("curl.argv.*"))

    def argv(self, n=0):
        return (self.tmp / ("curl.argv.%s" % n)).read_text().splitlines()

    def stdin(self, n=0):
        return (self.tmp / ("curl.stdin.%s" % n)).read_text()

    def curl_env(self, n=0):
        return (self.tmp / ("curl.env.%s" % n)).read_text()

    def logged(self):
        p = self.tmp / "logger.log"
        return p.read_text().splitlines() if p.exists() else []

    def wait_for(self, pred, secs=5.0):
        end = time.time() + secs
        while time.time() < end:
            if pred():
                return True
            time.sleep(0.02)
        return False


def run_script(rig, name, *args, timeout=15):
    return subprocess.run(["sh", str(BIN / name), *args], env=rig.env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=timeout)


# Each caller: (script, args, how to run it so that it makes one controller call).
def _hold(rig):
    rig.env["TAOS_KIOSK_POWER_HOLD_SECS"] = "0.05"
    r = run_script(rig, "taos-kiosk-power-hold", "press")
    assert r.returncode == 0, r.stderr
    # The call is made by a background subshell once the hold time has passed.
    rig.wait_for(lambda: rig.calls() or rig.logged())
    time.sleep(0.3)


def _screen(rig):
    r = run_script(rig, "taos-kiosk-screen", "on")
    assert r.returncode == 0, r.stderr


def _charge(rig):
    r = run_script(rig, "taos-kiosk-charge-play")
    assert r.returncode == 0, r.stderr


def _volume(rig):
    r = run_script(rig, "taos-kiosk-volume", "up", "press")
    assert r.returncode == 0, r.stderr


def _live(rig):
    # A loop that never ends: run it until it has made (or refused) a call.
    p = subprocess.Popen(["sh", str(BIN / "taos-kiosk-live")], env=rig.env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        rig.wait_for(lambda: rig.calls() or rig.logged())
        time.sleep(0.3)
    finally:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()


CALLERS = [
    pytest.param(_hold, "lock-power-menu", id="power-hold"),
    pytest.param(_screen, "lock-screen-on", id="screen"),
    pytest.param(_charge, "lock-charge", id="charge-play"),
    pytest.param(_volume, "lock-volume-key", id="volume"),
    pytest.param(_live, "lock-call", id="live"),
]


@pytest.mark.parametrize("drive,route", CALLERS)
def test_the_secret_goes_to_curl_on_stdin_and_nowhere_else(tmp_path, drive, route):
    rig = Rig(tmp_path)
    drive(rig)
    assert rig.calls(), "the script never called the controller"
    argv = rig.argv()
    assert any(a.endswith("/auth/" + route) for a in argv), argv
    # Not on argv, in any form (the process list is readable by every local user).
    assert not any(SECRET in a for a in argv), argv
    assert "-K" in argv and argv[argv.index("-K") + 1] == "-", argv
    # The header is in the config curl reads from stdin.
    assert 'header = "X-taOS-Console: %s"' % SECRET in rig.stdin()
    # Not in curl's environment either.
    assert SECRET not in rig.curl_env()
    # The constant that used to pass for "I am the console" is gone.
    assert "X-taOS-Console: 1" not in " ".join(argv)
    assert rig.logged() == []


@pytest.mark.parametrize("drive,route", CALLERS)
def test_no_secret_file_means_no_call_and_one_log_line(tmp_path, drive, route):
    rig = Rig(tmp_path, secret=None)
    drive(rig)
    assert rig.calls() == [], "called the controller with no secret: %s" % rig.argv()
    first = rig.logged()
    assert len(first) == 1 and "console secret" in first[0], first
    drive(rig)          # a second attempt does not repeat the line
    assert rig.calls() == []
    assert rig.logged() == first


@pytest.mark.parametrize("bad", ["", "   ", "has space", 'quote"inject', "new\\nline", "semi;colon"])
def test_an_unusable_secret_is_refused_not_passed_on(tmp_path, bad):
    rig = Rig(tmp_path, secret=bad)
    _screen(rig)
    assert rig.calls() == []
    assert len(rig.logged()) == 1


def test_a_missing_runtime_dir_cannot_fail_the_helper(tmp_path):
    # No secret AND no place to keep the "already said" marker: still exit 0.
    rig = Rig(tmp_path, secret=None)
    rig.env["XDG_RUNTIME_DIR"] = str(tmp_path / "nope" / "deeper")
    r = run_script(rig, "taos-kiosk-screen", "on")
    assert r.returncode == 0, r.stderr
    assert rig.calls() == []


def test_the_secret_is_read_on_every_call(tmp_path):
    rig = Rig(tmp_path)
    _screen(rig)
    rig.secret_file.write_text("second-boot-secret\n")
    _screen(rig)
    assert 'X-taOS-Console: %s"' % SECRET in rig.stdin(0)
    assert 'X-taOS-Console: second-boot-secret"' in rig.stdin(1)


def test_the_log_line_comes_back_once_the_secret_does(tmp_path):
    rig = Rig(tmp_path, secret=None)
    _screen(rig)
    assert len(rig.logged()) == 1
    rig.secret_file.write_text(SECRET + "\n")
    _screen(rig)
    assert len(rig.calls()) == 1          # works again
    rig.secret_file.unlink()
    _screen(rig)
    assert len(rig.logged()) == 2         # missing again: said again, once


# ---------------------------------------------------------------- the launcher

LAUNCH = BIN / "taos-kiosk-launch"
TICKET_URL = BASE + "/?console_ticket=TICKET123"


def launch_rig(tmp_path, kind, helper):
    """The launcher against stand-ins; returns (Popen, argv-log path, helper-log path)."""
    stubs = tmp_path / "lstubs"
    stubs.mkdir()
    run_dir = tmp_path / "lrun"
    run_dir.mkdir()
    conf = tmp_path / "sway.conf"
    conf.write_text("# stub\n")
    argv_log = tmp_path / "browser.argv"
    helper_log = tmp_path / "helper.calls"
    _exe(stubs / "wget", "#!/bin/sh\nexit 0\n")
    _exe(stubs / "chromium", '#!/bin/sh\nprintf "%%s\\n" "$@" > "%s"\n' % argv_log)
    if kind == "sway":
        # What sway does with the include the launcher writes: run its command.
        _exe(stubs / "sway", '#!/bin/sh\neval "$(cat "$XDG_RUNTIME_DIR/taos-kiosk-app.conf")"\n')
    else:
        _exe(stubs / "cage", '#!/bin/sh\nshift\nexec "$@"\n')
    tool = tmp_path / "taos-console-url"
    if helper == "ok":
        _exe(tool, '#!/bin/sh\necho x >> "%s"\necho "%s"\n' % (helper_log, TICKET_URL))
    elif helper == "missing-secret":
        # What the real helper prints when it has no ticket: exit 0, flagged URL.
        _exe(tool, '#!/bin/sh\necho x >> "%s"\necho "$1/auth/login?console_missing=1"\n' % helper_log)
    elif helper == "fails":
        _exe(tool, '#!/bin/sh\necho x >> "%s"\nexit 1\n' % helper_log)
    elif helper == "ok-on-third":
        _exe(tool, '#!/bin/sh\necho x >> "%s"\n'
                   '[ "$(wc -l < "%s")" -ge 3 ] && { echo "%s"; exit 0; }\n'
                   'echo "$1/auth/login?console_missing=1"\n' % (helper_log, helper_log, TICKET_URL))
    # helper == "absent": no file at all.
    env = dict(os.environ, PATH="%s:%s" % (stubs, os.environ["PATH"]),
               XDG_RUNTIME_DIR=str(run_dir), TAOS_KIOSK_SWAY_CONF=str(conf),
               TAOS_KIOSK_COMPOSITOR=str(stubs / kind), TAOS_KIOSK_BROWSER=str(stubs / "chromium"),
               TAOS_CONSOLE_URL_TOOL=str(tool), TAOS_KIOSK_CONSOLE_RETRY_S="0.1")
    env.pop("TAOS_KIOSK_URL", None)
    p = subprocess.Popen(["sh", str(LAUNCH)], env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         start_new_session=True)
    return p, argv_log, helper_log


def stop(p):
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    return p.communicate()


def wait_for(pred, secs=5.0):
    end = time.time() + secs
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


@pytest.mark.parametrize("kind", ["sway", "cage"])
def test_the_browser_starts_at_the_url_the_helper_prints(tmp_path, kind):
    p, argv_log, _ = launch_rig(tmp_path, kind, "ok")
    try:
        assert wait_for(argv_log.exists), "the browser was never started"
        time.sleep(0.1)
        args = argv_log.read_text().splitlines()
    finally:
        stop(p)
    assert "--app=" + TICKET_URL in args, args
    # The plain controller URL is not a start page any more.
    assert "--app=" + BASE not in args and "--app=" + BASE + "/" not in args, args


@pytest.mark.parametrize("kind", ["sway", "cage"])
@pytest.mark.parametrize("helper", ["missing-secret", "fails", "absent"])
def test_no_ticket_means_no_browser_and_no_unauthenticated_page(tmp_path, kind, helper):
    p, argv_log, helper_log = launch_rig(tmp_path, kind, helper)
    try:
        time.sleep(1.5)
        started = argv_log.exists()
        retried = helper_log.exists() and len(helper_log.read_text().splitlines()) >= 3
    finally:
        _, err = stop(p)
    assert not started, "the browser started without a console ticket: %s" % (
        argv_log.read_text() if started else "")
    if helper != "absent":
        assert retried, "the launcher gave up instead of retrying"
    assert "console" in err, err


@pytest.mark.parametrize("kind", ["sway", "cage"])
def test_it_keeps_trying_and_starts_once_a_ticket_comes(tmp_path, kind):
    p, argv_log, helper_log = launch_rig(tmp_path, kind, "ok-on-third")
    try:
        assert wait_for(argv_log.exists), "never recovered"
        time.sleep(0.1)
        args = argv_log.read_text().splitlines()
    finally:
        stop(p)
    assert "--app=" + TICKET_URL in args, args
    assert len(helper_log.read_text().splitlines()) == 3
