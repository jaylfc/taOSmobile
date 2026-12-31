"""tsk-vnrlsx: the phone session's unit, its PIN check and its ready check."""
from __future__ import annotations

import configparser
import os
import re
import shutil
import socket
import stat
import subprocess
from pathlib import Path

import pytest

KWIN = Path(__file__).resolve().parents[1]
KIOSK = KWIN.parent / "kiosk"
HASH = "$6$salt$hash"
DENY = "# comment\nauth required pam_deny.so\n"


# ---- the unit -------------------------------------------------------------------------------------------------
def unit(name="taos-mobile"):
    c = configparser.ConfigParser(strict=False, interpolation=None)
    c.optionxform = str
    c.read(KWIN / "systemd" / (name + ".service"))
    return c


def test_unit_gives_the_screen_step_back_and_never_starts_at_boot():
    # tsk-7hzida: the way back is the fallback, not the kiosk. The fallback reads
    # the setting and starts the kiosk for a trial, or a status page for native.
    u = unit()
    assert u["Unit"]["OnFailure"] == "taos-screen-fallback.service"
    assert "taos-kiosk.service" not in u["Unit"]["OnFailure"]
    assert set(u["Unit"]["Conflicts"].split()) == {"taos-kiosk.service", "plasma-mobile.service", "getty@tty1.service"}
    assert u["Service"]["Restart"] == "no"
    assert not u.has_section("Install")


def test_unit_runs_both_checks_and_the_mobile_profile():
    s = unit()["Service"]
    assert s["ExecStartPre"] == "+/usr/local/bin/taos-mobile-pin-check " + s["User"]
    assert unit()["Unit"]["Requires"] == "taos-mobile-ready.service"
    assert s["ExecStart"].endswith("/taos-kwin-session --profile mobile")


def test_unit_opens_its_login_as_wayland_so_it_wins_the_display_session():
    # tsk-2t26uj: the phone's session must become the account's Display session whatever
    # was open before. An ssh login (type tty) of the same rank would otherwise keep the
    # older Display slot, and logind's power actions then answer 2 (password) instead of 0.
    # XDG_SESSION_TYPE is read by pam_systemd at session open, so it has to be on the unit.
    # Read the raw text: the unit has several Environment= lines and configparser keeps
    # only the last, so the key/value view cannot see this one.
    text = (KWIN / "systemd" / "taos-mobile.service").read_text()
    env_lines = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("Environment=")]
    assert "Environment=XDG_SESSION_TYPE=wayland" in env_lines, (
        "the phone's session must open as wayland to win the Display session; Environment lines: %r" % env_lines)
    # exactly one, and not a tty one that would lose the Display slot again
    assert [ln for ln in env_lines if "XDG_SESSION_TYPE=" in ln] == ["Environment=XDG_SESSION_TYPE=wayland"]


def test_only_the_session_opens_a_login():
    # ExecStartPost runs beside the session with the same PAMName and TTYPath, and either could get the login on tty1.
    assert not [k for k in unit()["Service"] if k in ("ExecStartPost", "ExecCondition")]
    ready = unit("taos-mobile-ready")["Service"]
    assert not [k for k in ready if k.startswith(("PAM", "TTY", "Standard", "Utmp"))]


def test_ready_check_brings_the_screen_step_back_but_not_on_top_of_a_switch():
    # tsk-7hzida: OnFailure names the fallback, not the kiosk.
    u, s = unit("taos-mobile-ready"), unit("taos-mobile-ready")["Service"]
    assert u["Unit"]["OnFailure"] == "taos-screen-fallback.service"
    assert "taos-kiosk.service" not in u["Unit"]["OnFailure"]
    assert u["Unit"]["After"] == u["Unit"]["PartOf"] == "taos-mobile.service"
    assert u["Unit"]["Conflicts"] == unit()["Unit"]["Conflicts"]
    assert u["Unit"]["StartLimitIntervalSec"] == "0"
    assert not u.has_section("Install")
    assert (s["Type"], s["User"], s["SuccessExitStatus"]) == ("oneshot", unit()["Service"]["User"], "SIGTERM")
    assert s["ExecStart"] == "/usr/local/bin/taos-mobile-ready"
    assert int(s["TimeoutStartSec"]) > 30  # longer than the ready check, which has the better message


# ---- the PIN check --------------------------------------------------------------------------------------------
def pin_check(tmp_path, shadow, pam=(DENY, DENY), uid="10000", kde="auth include base-auth\n", path=os.environ["PATH"]):
    etc = tmp_path / "etc"
    (etc / "pam.d").mkdir(parents=True)
    (etc / "passwd").write_text("root:x:0:0::/root:/bin/sh\njay:x:10000:10000::/nowhere:/bin/sh\n")
    (etc / "shadow").write_text(shadow)
    for name, text in zip(("kde-fingerprint", "kde-smartcard", "kde"), (*pam, kde)):
        if text is not None:
            (etc / "pam.d" / name).write_text(text)
    return subprocess.run([str(KWIN / "bin" / "taos-mobile-pin-check"), uid], capture_output=True, text=True,
                          env={**os.environ, "TAOS_ETC": str(etc), "PATH": path})


@pytest.mark.parametrize("shadow, why", [
    ("jay::19000:0:::::\n", "has no PIN"),
    ("jay:!:19000:0:::::\n", "is locked"),
    ("jay:!%s:19000:0:::::\n" % HASH, "is locked"),
    ("jay:*:19000:0:::::\n", "is locked"),
    ("jay:x:19000:0:::::\n", "does not know"),
    ("jay2:%s:19000:0:::::\n" % HASH, "is not in"),
])
def test_pin_check_refuses_an_account_without_a_pin(tmp_path, shadow, why):
    r = pin_check(tmp_path, shadow)
    assert r.returncode == 1 and why in r.stderr, r.stderr
    assert HASH not in r.stderr


@pytest.mark.parametrize("pam", [(None, DENY), (DENY, None), (DENY, "auth sufficient pam_permit.so\n"),
                                 (DENY + "auth include base-auth\n", DENY), ("# auth required pam_deny.so\n", DENY)])
def test_pin_check_refuses_a_way_in_without_the_pin(tmp_path, pam):
    r = pin_check(tmp_path, "jay:%s:19000:0:::::\n" % HASH, pam)
    assert r.returncode == 1 and "pam_deny.so" in r.stderr, r.stderr


@pytest.mark.parametrize("kde", [None, "", "# auth include base-auth\n", "account include base-account\n"])
def test_pin_check_refuses_when_the_pin_could_not_unlock(tmp_path, kde):
    r = pin_check(tmp_path, "jay:%s:19000:0:::::\n" % HASH, kde=kde)
    assert r.returncode == 1 and "pam.d/kde has no login rule" in r.stderr, r.stderr


def test_pin_check_refuses_an_unknown_account(tmp_path):
    assert pin_check(tmp_path, "jay:%s:1::::::\n" % HASH, uid="4242").returncode == 1


@pytest.mark.parametrize("unreadable", ["passwd", "shadow"])
def test_pin_check_says_which_file_it_could_not_read(tmp_path, unreadable):
    good = "jay:%s:19000:0:::::\n" % HASH
    (tmp_path / "control").mkdir()
    assert pin_check(tmp_path / "control", good).returncode == 0
    stub = tmp_path / "bin" / "awk"
    stub.parent.mkdir()
    stub.write_text('#!/bin/sh\ncase "$*" in *etc/%s) exit 2 ;; esac\nexec %s "$@"\n' % (unreadable, shutil.which("awk")))
    stub.chmod(0o755)
    r = pin_check(tmp_path, good, path="%s:%s" % (stub.parent, os.environ["PATH"]))
    assert r.returncode == 1 and "not starting: cannot read" in r.stderr and "etc/" + unreadable in r.stderr, r.stderr


def test_pin_check_accepts_a_pin_and_the_shipped_pam_files(tmp_path):
    shipped = tuple((KWIN / "etc" / "pam.d" / n).read_text() for n in ("kde-fingerprint", "kde-smartcard"))
    r = pin_check(tmp_path, "jay:%s:19000:0:::::\n" % HASH, shipped)
    assert r.returncode == 0, r.stderr


# ---- the ready check ------------------------------------------------------------------------------------------
def ready(tmp_path, have):
    rt = tmp_path / "rt"
    rt.mkdir()
    sock = None
    if "socket" in have:
        sock = socket.socket(socket.AF_UNIX)
        cwd = os.getcwd()
        os.chdir(rt)  # a unix socket path has a length limit
        try:
            sock.bind("wayland-1")
        finally:
            os.chdir(cwd)
    stub = tmp_path / "bin" / "busctl"
    stub.parent.mkdir()
    stub.write_text("#!/bin/sh\ncase \"$*\" in\n*' status org.kde.KWin') exit %d ;;\n*GetActive) echo 'b %s' ;;\n*) exit 9 ;;\nesac\n"
                    % (0 if "KWin" in have else 1, "true" if "lock" in have else "false"))
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    try:
        return subprocess.run([str(KWIN / "bin" / "taos-mobile-ready")], capture_output=True, text=True, timeout=20,
                              env={**os.environ, "PATH": "%s:%s" % (stub.parent, os.environ["PATH"]),
                                   "XDG_RUNTIME_DIR": str(rt), "TAOS_MOBILE_READY_SECS": "1"})
    finally:
        if sock:
            sock.close()


@pytest.mark.parametrize("absent", ["socket", "KWin", "lock"])
def test_ready_fails_when_any_one_part_is_missing(tmp_path, absent):
    r = ready(tmp_path, {"socket", "KWin", "lock"} - {absent})
    assert r.returncode == 1
    assert r.stderr.strip().endswith("(missing: %s)" % absent)


def test_ready_when_all_parts_are_there(tmp_path):
    r = ready(tmp_path, {"socket", "KWin", "lock"})
    assert (r.returncode, r.stdout) == (0, "taos-mobile: ready\n"), r.stderr


# ---- switching ------------------------------------------------------------------------------------------------
def session_mode(tmp_path, *args):
    log = tmp_path / "log"
    stub = tmp_path / "systemctl"
    stub.write_text('#!/bin/sh\necho "$*" >>"%s"\n' % log)
    stub.chmod(0o755)
    r = subprocess.run([str(KIOSK / "bin" / "taos-session-mode"), *args], capture_output=True, text=True,
                       env={**os.environ, "PATH": "%s:%s" % (tmp_path, os.environ["PATH"])})
    return r, log.read_text().splitlines() if log.exists() else []


@pytest.mark.parametrize("mode, name", [("native", "taos-mobile"), ("kiosk", "taos-kiosk"), ("plasma", "plasma-mobile")])
def test_session_mode_is_one_start(tmp_path, mode, name):
    r, calls = session_mode(tmp_path, mode)
    assert (r.returncode, calls) == (0, ["start %s.service" % name])


def test_session_mode_status_names_all_three(tmp_path):
    r, _ = session_mode(tmp_path, "status")
    assert re.findall(r"^([a-z-]+):", r.stdout, re.M) == ["taos-kiosk", "taos-mobile", "plasma-mobile"]


def test_polkit_rule_allows_exactly_the_three_sessions():
    rule = (KIOSK / "etc" / "50-taos-session.rules").read_text()
    assert set(re.findall(r'unit !== "([^"]+)"', rule)) == {"taos-kiosk.service", "taos-mobile.service", "plasma-mobile.service"}
