"""tsk-vnrlsx: install-native-session.sh puts the native session beside the kiosk and can take it out again.

Everything runs under --root in a temp dir; id, uname, chown and systemctl are stubs on PATH, so nothing touches
this machine. The bundle's binaries are just ELF headers.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import socket
import stat
import subprocess
from pathlib import Path

import pytest

KWIN = Path(__file__).resolve().parents[1]
SCRIPT = KWIN / "install-native-session.sh"
AARCH64 = b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x02\x00\xb7\x00" + bytes(44)
X86_64 = AARCH64[:18] + b"\x3e\x00" + AARCH64[20:]
HASH = "$6$salt$hash"
OWN = "home/jay/.local/share/plasma/shells/org.taos.mobileshell"
# Plasma's own settings of the account. The key makes Plasma Mobile load the package in OWN.
RC = "home/jay/.config/plasmashellrc"
KEY = "ShellPackage=org.taos.mobileshell\n"
PLASMA = "[PlasmaViews][Panel 2]\nfloating=0\nshell=org.kde.plasma.mobileshell\n\n[Shell]\n" + KEY + "\n[Updates]\nperformed=a.js,b.js\n"
ELVES = ["bin/taos-bar", "bin/taos-launcher", "bin/taos-power-menu", "bin/taos-session", "bin/taos-overview",
         "lib/libQt6Core.so.6",
         "plugins/platforms/libqwayland.so", "plugins/wayland-shell-integration/liblayer-shell.so"]
# The shape of native/kwin/install.sh: same arguments, copies into destdir/prefix.
KWIN_INSTALL = """#!/bin/sh
set -eu
destdir= prefix=
while [ $# -gt 0 ]; do case $1 in --destdir) destdir=$2 ;; --prefix) prefix=$2 ;; esac; shift 2; done
mkdir -p "$destdir$prefix/bin" "$destdir$prefix/session-bin"
cp "$(dirname "$0")/session" "$destdir$prefix/bin/taos-kwin-session"
ln -sfn ../bin/taos-kwin-session "$destdir$prefix/session-bin/taos-kwin-session"
"""


def write(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    path.chmod(mode)


def manifest(bundle):
    lines = ["%s  ./%s\n" % (hashlib.sha256(p.read_bytes()).hexdigest(), p.relative_to(bundle).as_posix())
             for p in sorted(bundle.rglob("*")) if p.is_file() and p.name != "MANIFEST"]
    write(bundle / "MANIFEST", "".join(lines))


class Rig:
    def __init__(self, tmp_path):
        self.root = tmp_path / "root"
        self.bundle = tmp_path / "bundle"
        self.stubs = tmp_path / "stubs"
        self.log = tmp_path / "systemctl.log"
        for name, text in {
            "etc/os-release": 'ID="postmarketos"\n',
            "etc/passwd": "root:x:0:0::/root:/bin/sh\njay:x:10000:10000::/home/jay:/bin/sh\nbob:x:1001:1001::/home/bob:/bin/sh\n",
            "etc/shadow": "jay:%s:19000:0:::::\n" % HASH,
            "etc/pam.d/kde": "auth include base-auth\n",
        }.items():
            write(self.root / name, text)
        write(self.root / "usr/bin/setfacl", "#!/bin/sh\n", 0o755)
        for d in ("etc/pam.d", "etc/polkit-1/rules.d", "etc/systemd/system", "etc/systemd/user", "usr/local/bin",
                  "var/lib", "opt", "home/jay", "run"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        for f in ELVES:
            write(self.bundle / f, AARCH64 + f.encode(), 0o755)
        write(self.bundle / "bin/taos-shell-session", "#!/bin/sh\n", 0o755)
        write(self.bundle / "bin/qt.conf", "[Paths]\nPrefix=..\n")
        write(self.bundle / "kwin/install.sh", KWIN_INSTALL, 0o755)
        write(self.bundle / "kwin/session", "new session\n", 0o755)
        manifest(self.bundle)
        self.stub("id", "echo 0")
        self.stub("uname", "echo aarch64")
        self.stub("chown", "exit 0")
        self.stub("sync", "exit 0")
        self.stub("runuser", 'echo "runuser $*" >>"%s"' % self.log)
        # The default screen write runs taos-screen-set, which logs with `logger`. Keep that off the
        # host's syslog: the stub records the lines next to the root, where the snapshot never looks.
        self.logger_log = tmp_path / "logger.log"
        self.stub("logger", 'printf "%%s\\n" "$*" >>"%s"' % self.logger_log)
        self.systemctl()

    def stub(self, name, body):
        write(self.stubs / name, "#!/bin/sh\n%s\n" % body, 0o755)

    def systemctl(self, mobile="static", kiosk="enabled", reload="exit 0", active="inactive",
                  screen="disabled"):
        self.stub("systemctl", """echo "$*" >>"%s"
case "$*" in
"is-enabled taos-kiosk.service") echo %s ;;
"is-enabled taos-screen.service") echo %s ;;
"is-enabled taos-mobile.service") echo %s ;;
"is-active taos-mobile.service") echo %s ;;
daemon-reload) %s ;;
esac""" % (self.log, kiosk, screen, mobile, active, reload))

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def run(self, *args):
        env = {**os.environ, "PATH": "%s:%s" % (self.stubs, os.environ["PATH"])}
        return subprocess.run(["sh", str(SCRIPT), *args, "--root", str(self.root)], env=env,
                              capture_output=True, text=True, timeout=60)

    def install(self, *args):
        return self.run("--bundle", str(self.bundle), *args)

    def read(self, path):
        return (self.root / path).read_text()

    def snapshot(self):
        """Every path under the root: kind, mode, content or link target.

        The boot lock file is left out: it is a runtime artifact under /run
        (tmpfs on the phone), created by an uninstall or a screen switch and
        never deleted, so it is not part of what the install changes.
        """
        out = {}
        lock = self.root / "run" / "taos-screen-boot.lock"
        for base, dirs, files in os.walk(self.root):
            for name in dirs + files:
                p = Path(base) / name
                if lock.exists() and p == lock:
                    continue
                mode = stat.S_IMODE(p.lstat().st_mode)
                if p.is_symlink():
                    value = ("link", os.readlink(p))
                elif p.is_dir():
                    value = ("dir", mode)
                elif not p.is_file():
                    # a pipe, socket or device: no content to read (reading one blocks for ever); its
                    # type and mode are the whole of what a run could change here
                    value = ("special", mode)
                else:
                    value = ("file", mode, p.read_bytes())
                out[p.relative_to(self.root).as_posix()] = value
        return out


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def used_phone(rig):
    """A phone with stock pam files, older taOS files and an own lock screen copy."""
    for path, text in {"etc/pam.d/kde-fingerprint": "auth include stock\n", "etc/pam.d/kde-smartcard": "auth include stock2\n",
                       "usr/local/bin/taos-session-mode": "old mode\n", "etc/polkit-1/rules.d/50-taos-session.rules": "old rule\n",
                       "opt/taos/shell/bin/taos-bar": "old bar\n", "opt/taos/shell/only-old": "x\n",
                       "opt/taos/shell.previous/older": "y\n", "opt/taos/kwin/bin/taos-kwin-swaybg": "compiled\n",
                       "opt/taos/kwin/bin/taos-kwin-session": "old session\n", OWN + "/metadata.json": "{old}\n"}.items():
        write(rig.root / path, text)
    write(rig.root / RC, PLASMA, 0o600)
    (rig.root / "opt/taos/shell").chmod(0o750)


def moved(rig):
    return list((rig.root / "var/lib/taos-native-session/moved").glob("org.taos.mobileshell.*"))


def test_good_install(rig):
    used_phone(rig)
    r = rig.install()
    assert r.returncode == 0, r.stderr
    for src, dst in [("systemd/taos-mobile.service", "etc/systemd/system/taos-mobile.service"),
                     ("systemd/taos-mobile-ready.service", "etc/systemd/system/taos-mobile-ready.service"),
                     ("systemd/taos-screen-guard.service", "etc/systemd/user/taos-screen-guard.service"),
                     ("bin/taos-mobile-pin-check", "usr/local/bin/taos-mobile-pin-check"),
                     ("bin/taos-mobile-ready", "usr/local/bin/taos-mobile-ready"),
                     ("bin/taos-screen-guard", "usr/local/bin/taos-screen-guard"),
                     ("../kiosk/bin/taos-session-mode", "usr/local/bin/taos-session-mode"),
                     ("../kiosk/etc/50-taos-session.rules", "etc/polkit-1/rules.d/50-taos-session.rules"),
                     ("etc/40-taos-status.rules", "etc/polkit-1/rules.d/40-taos-status.rules"),
                     ("etc/pam.d/kde-fingerprint", "etc/pam.d/kde-fingerprint"),
                     ("etc/pam.d/kde-smartcard", "etc/pam.d/kde-smartcard")]:
        assert rig.read(dst) == (KWIN / src).read_text(), dst
    # The lock rule is a template: the installed file has the account name where
    # the repo file holds the placeholder, so it is not in the byte-equality loop
    # above. Check it separately.
    assert rig.read("etc/polkit-1/rules.d/60-taos-session-lock.rules") != (KWIN / "etc/60-taos-session-lock.rules").read_text()
    assert os.access(rig.root / "usr/local/bin/taos-mobile-pin-check", os.X_OK)
    assert (rig.root / "opt/taos/shell/bin/taos-bar").read_bytes() == (rig.bundle / "bin/taos-bar").read_bytes()
    assert (rig.root / "opt/taos/shell/plugins/wayland-shell-integration/liblayer-shell.so").is_file()
    assert rig.read("opt/taos/shell.previous/bin/taos-bar") == "old bar\n"
    assert rig.read("opt/taos/kwin/bin/taos-kwin-session") == "new session\n"
    assert rig.read("opt/taos/kwin/bin/taos-kwin-swaybg") == "compiled\n"
    for name in ("taos-bar", "taos-launcher", "taos-overview", "taos-shell-session"):
        assert os.readlink(rig.root / "usr/local/bin" / name) == "/opt/taos/shell/bin/" + name
    assert not os.path.lexists(rig.root / "usr/local/bin/qt.conf")
    # taos-session is required and installed, but NEVER linked into /usr/local/bin: the session
    # finds it in its own folder (find_bin), and that path may hold the kiosk's old tool (tsk-4rdqny).
    assert (rig.root / "opt/taos/shell/bin/taos-session").read_bytes() == (rig.bundle / "bin/taos-session").read_bytes()
    assert not os.path.lexists(rig.root / "usr/local/bin/taos-session")
    listed = rig.read("var/lib/taos-native-session/installed.list").splitlines()
    assert "B\t/etc/pam.d/kde-fingerprint" in listed and "F\t/etc/systemd/system/taos-mobile.service" in listed
    assert "F\t/opt/taos/shell/bin/taos-bar" in listed and "F\t/opt/taos/kwin/bin/taos-kwin-session" in listed
    assert rig.read("var/lib/taos-native-session/backup/etc/pam.d/kde-fingerprint") == "auth include stock\n"
    assert "PIN check: PASS (uid 10000)" in r.stdout and "WARNING" not in r.stderr
    leftovers = [p for p in rig.snapshot() if "taos-new" in p or "taos-old" in p or p.endswith("/txn")]
    assert leftovers == []


def test_only_reload_and_questions_are_ever_asked_of_systemctl(rig):
    assert rig.install().returncode == 0
    assert rig.run("--uninstall").returncode == 0
    assert rig.calls() == ["is-active taos-mobile.service", "is-enabled taos-kiosk.service", "is-enabled taos-screen.service",
                           "daemon-reload", "is-enabled taos-mobile.service", "is-enabled taos-kiosk.service",
                           "is-enabled taos-screen.service", "is-active taos-mobile.service",
                           "is-enabled taos-kiosk.service", "daemon-reload"]


def test_the_old_lock_copy_is_moved_and_kept(rig):
    used_phone(rig)
    assert rig.install().returncode == 0
    assert not (rig.root / OWN).exists()
    [saved] = moved(rig)
    assert (saved / "metadata.json").read_text() == "{old}\n"
    assert "plasma" not in saved.relative_to(rig.root).as_posix()


def refused(rig, why, *args):
    before = rig.snapshot()
    r = rig.install(*args)
    assert r.returncode != 0 and why in r.stderr, r.stderr
    assert rig.snapshot() == before
    assert "daemon-reload" not in rig.calls()


def bad_checksum(rig):
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"tampered", 0o755)


def unlisted(rig):
    write(rig.bundle / "lib/extra.so", AARCH64)


def missing(rig):
    (rig.bundle / "lib/libQt6Core.so.6").unlink()


def link(rig):
    (rig.bundle / "lib/libQt6Core.so").symlink_to("/etc/hostname")


def wrong_arch(rig):
    write(rig.bundle / "lib/libQt6Core.so.6", X86_64)
    manifest(rig.bundle)


def not_elf(rig):
    write(rig.bundle / "bin/taos-bar", "#!/bin/sh\n", 0o755)
    manifest(rig.bundle)


def no_layer_shell(rig):
    (rig.bundle / "plugins/wayland-shell-integration/liblayer-shell.so").unlink()
    manifest(rig.bundle)


def not_executable(rig):
    (rig.bundle / "bin/taos-launcher").chmod(0o644)


def no_taos_session(rig):
    (rig.bundle / "bin/taos-session").unlink()
    manifest(rig.bundle)


def no_kwin(rig):
    (rig.bundle / "kwin/install.sh").unlink()
    manifest(rig.bundle)


@pytest.mark.parametrize("spoil, why", [
    (not_executable, "not executable"), (no_kwin, "no kwin/install.sh"),
    (bad_checksum, "checksum mismatch"), (unlisted, "does not list exactly"), (missing, "does not list exactly"),
    (link, "links or special files"), (wrong_arch, "not an aarch64 ELF"), (not_elf, "bin/taos-bar is missing or is not"),
    (no_layer_shell, "liblayer-shell.so is missing"), (no_taos_session, "bin/taos-session is missing"),
])
def test_a_bad_bundle_changes_nothing(rig, spoil, why):
    used_phone(rig)
    spoil(rig)
    refused(rig, why)


@pytest.mark.parametrize("change, why", [
    (lambda rig: write(rig.root / "etc/os-release", "ID=debian\n"), "not a postmarketOS"),
    (lambda rig: rig.stub("uname", "echo x86_64"), "not aarch64"),
    (lambda rig: rig.stub("id", "echo 1000"), "must run as root"),
    (lambda rig: rig.systemctl(kiosk="disabled"), "neither taos-kiosk.service nor taos-screen.service is enabled"),
    (lambda rig: write(rig.root / "usr/local/bin/taos-bar", "someone else's\n"), "is not ours"),
])
def test_refuses_the_wrong_machine_or_a_strangers_file(rig, change, why):
    change(rig)
    refused(rig, why)


def test_a_bundle_without_taos_session_is_refused_and_changes_nothing(rig):
    """tsk-4rdqny: bin/taos-session is required. A bundle without it is refused before anything
    is changed, on the plain install path (check_bundle runs before the copy)."""
    used_phone(rig)
    no_taos_session(rig)
    refused(rig, "bin/taos-session is missing")


def test_a_staged_bundle_without_taos_session_is_refused(rig):
    """The same refusal on the --stage path: check_bundle runs there too, so a staged bundle
    without bin/taos-session is refused before anything is changed (tsk-4rdqny, the --stage note)."""
    used_phone(rig)
    ok(rig, rig.install())                       # a version is installed, so --stage gets that far
    no_taos_session(rig)
    before = rig.snapshot()
    r = stage(rig)
    assert r.returncode != 0 and "bin/taos-session is missing" in r.stderr, r.stderr
    assert rig.snapshot() == before


def test_a_file_at_usr_local_bin_taos_session_is_never_touched(rig):
    """tsk-4rdqny: NO link /usr/local/bin/taos-session. The session finds taos-session in its own
    folder, and /usr/local/bin may still hold the kiosk's old tool, which stays byte-identical
    before and after an install, a reinstall and an uninstall."""
    used_phone(rig)
    write(rig.root / "usr/local/bin/taos-session", "#!/bin/sh\n# the kiosk's old tool\nexit 3\n", 0o755)
    before = (rig.root / "usr/local/bin/taos-session").read_bytes()
    ok(rig, rig.install())
    assert (rig.root / "usr/local/bin/taos-session").read_bytes() == before
    assert not os.path.islink(rig.root / "usr/local/bin/taos-session")
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    ok(rig, rig.install())                       # a reinstall
    assert (rig.root / "usr/local/bin/taos-session").read_bytes() == before
    ok(rig, rig.run("--uninstall"))
    assert (rig.root / "usr/local/bin/taos-session").read_bytes() == before
    assert not os.path.islink(rig.root / "usr/local/bin/taos-session")


def test_the_wallpapers_come_and_go_with_the_shell(rig):
    """The home page lies over the wallpaper; the phone has no other place that holds one."""
    used_phone(rig)
    write(rig.bundle / "wallpapers/index.json", "{}\n")
    write(rig.bundle / "wallpapers/neural/dark-1080x2400.jpg", "picture")
    manifest(rig.bundle)
    ok(rig, rig.install())
    assert rig.read("opt/taos/shell/wallpapers/neural/dark-1080x2400.jpg") == "picture"
    assert "F\t/opt/taos/shell/wallpapers/index.json" in rig.read("var/lib/taos-native-session/installed.list").splitlines()
    ok(rig, rig.run("--uninstall"))
    assert not os.path.lexists(rig.root / "opt/taos/shell/wallpapers")


def test_another_account_than_the_units_is_refused(rig):
    refused(rig, "runs as uid 10000", "--user", "bob")
    assert rig.install("--user", "jay").returncode == 0


def test_the_lock_rule_gets_the_account_name_filled_in(rig):
    # The repo file holds the USER_NAME placeholder; the installed file has the
    # phone's account name (jay, uid 10000) and no placeholder anywhere.
    used_phone(rig)
    assert rig.install().returncode == 0
    installed = rig.read("etc/polkit-1/rules.d/60-taos-session-lock.rules")
    assert '"jay"' in installed, installed
    assert "USER_NAME" not in installed, "the installed lock rule still holds the placeholder"
    # The repo file keeps the placeholder (only the installed file is rendered).
    assert "USER_NAME" in (KWIN / "etc" / "60-taos-session-lock.rules").read_text()


def test_an_odd_account_name_is_refused_before_anything_changes(rig):
    # A name the lock rule's JavaScript must not carry is refused before the journal
    # is opened, so nothing is changed and no daemon-reload runs. The check is
    # valid_polkit_name: first a-z or _, every character a-z, 0-9, _ or -, at most
    # 32. The old `case` glob was not that check: it meant first character, second
    # character, then ANYTHING.
    refused(rig, "not a valid account name", "--user", "Bad-Name")
    refused(rig, "not a valid account name", "--user", "1bad")
    refused(rig, "too long", "--user", "a" * 33)


# The names the owner listed (msg 17804 item 1). On the base commit the old glob
# accepted every one of them (first two characters, then anything), so each of
# these tests is red there: the name goes into the JavaScript, or the run dies
# later with a different error. Each must be refused as an invalid name, before
# anything is read or changed.
ODD_USER_NAMES = [
    'ab"||true||"',
    "jay/x",
    "ja y",
    "ab&c",
    "ja\ny",
]


@pytest.mark.parametrize("name", ODD_USER_NAMES)
def test_an_injected_account_name_is_refused_before_anything_changes(rig, name):
    refused(rig, "not a valid account name", "--user", name)


def test_a_name_from_the_passwd_that_is_not_valid_is_refused(rig):
    # The name resolved from the unit's uid (no --user) goes through the SAME check.
    # The rig's passwd names evil/x (uid 10000) first, so that is the name the
    # installer resolves. On the base commit the second check was the same loose
    # glob, which accepted it and rendered the rule with that name.
    write(rig.root / "etc/passwd",
          "root:x:0:0::/root:/bin/sh\nevil/x:x:10000:10000::/home/evil:/bin/sh\n"
          "jay:x:10000:10000::/home/jay:/bin/sh\nbob:x:1001:1001::/home/bob:/bin/sh\n")
    refused(rig, "not a valid account name")


def test_the_one_letter_name_j_is_accepted(rig):
    # The old glob needed a first AND a second character, so it refused the
    # one-letter name j. j is a valid POSIX name and must pass the check: with a
    # passwd where j owns uid 10000, the install runs. On the base commit this is
    # red: the name check refuses j.
    write(rig.root / "etc/passwd",
          "root:x:0:0::/root:/bin/sh\nj:x:10000:10000::/home/j:/bin/sh\n"
          "bob:x:1001:1001::/home/bob:/bin/sh\n")
    (rig.root / "home/j").mkdir(parents=True, exist_ok=True)
    r = rig.install("--user", "j")
    assert r.returncode == 0, r.stderr
    installed = rig.read("etc/polkit-1/rules.d/60-taos-session-lock.rules")
    assert '"j"' in installed, installed


def test_the_lock_rule_survives_a_reinstall_and_an_uninstall(rig):
    used_phone(rig)
    assert rig.install().returncode == 0
    first = rig.read("etc/polkit-1/rules.d/60-taos-session-lock.rules")
    assert '"jay"' in first and "USER_NAME" not in first
    # A second install renders the same file again (the template is unchanged).
    assert rig.install().returncode == 0
    assert rig.read("etc/polkit-1/rules.d/60-taos-session-lock.rules") == first
    # Uninstall takes the rendered file away.
    assert rig.run("--uninstall").returncode == 0
    assert not (rig.root / "etc/polkit-1/rules.d/60-taos-session-lock.rules").exists()


BREAKS = {
    "kwin install": lambda rig: (write(rig.bundle / "kwin/install.sh", KWIN_INSTALL + "touch %s/broke\nexit 7\n"
                                       % rig.stubs, 0o755), manifest(rig.bundle)),
    "a late copy": lambda rig: rig.stub("cp", 'case "$*" in */systemd/taos-mobile.service" "*) touch %s/broke; exit 1 ;; esac\n'
                                        'exec /bin/cp "$@"' % rig.stubs),
    "daemon-reload": lambda rig: rig.systemctl(reload="if [ ! -e {0}/broke ]; then touch {0}/broke; exit 1; fi".format(rig.stubs)),
    "enabled unit": lambda rig: (rig.systemctl(mobile="enabled"), rig.stub("touch-broke", ""), (rig.stubs / "broke").touch()),
    "kiosk disabled by the end": lambda rig: rig.stub("systemctl", '''case "$*" in
"is-enabled taos-kiosk.service") if [ -e {0}/asked ]; then touch {0}/broke; echo disabled; else touch {0}/asked; echo enabled; fi ;;
"is-enabled taos-mobile.service") echo static ;;
esac'''.format(rig.stubs)),
}


@pytest.mark.parametrize("how", BREAKS)
def test_a_failure_half_way_puts_everything_back(rig, how):
    used_phone(rig)
    BREAKS[how](rig)
    before = rig.snapshot()
    r = rig.install()
    assert (rig.stubs / "broke").exists()
    assert r.returncode != 0 and "put back" in r.stderr, r.stderr
    assert rig.snapshot() == before


def test_a_failed_second_run_keeps_the_first_install(rig):
    used_phone(rig)
    assert rig.install().returncode == 0
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    rig.systemctl(mobile="enabled")
    before = rig.snapshot()
    r = rig.install()
    assert r.returncode != 0 and "must not be enabled" in r.stderr, r.stderr
    assert rig.snapshot() == before


def test_a_killed_run_is_undone_by_the_next(rig):
    used_phone(rig)
    pristine = rig.snapshot()
    rig.systemctl(reload="kill -9 $PPID")
    assert rig.install().returncode == -9
    assert rig.snapshot() != pristine
    rig.systemctl()
    r = rig.install()
    assert r.returncode == 0 and "did not finish" in r.stdout, r.stderr
    assert rig.run("--uninstall").returncode == 0
    assert rig.snapshot() == pristine


def test_second_run_is_safe(rig):
    used_phone(rig)
    assert rig.install().returncode == 0
    once = rig.snapshot()
    r = rig.install()
    assert r.returncode == 0, r.stderr
    assert rig.snapshot() == once


@pytest.mark.parametrize("phone", [used_phone, lambda rig: None], ids=["used", "bare"])
@pytest.mark.parametrize("runs", [1, 3])
def test_uninstall_leaves_the_tree_as_it_was(rig, phone, runs):
    phone(rig)
    pristine = rig.snapshot()
    for n in range(runs):
        write(rig.bundle / "bin/taos-bar", AARCH64 + b"v%d" % n, 0o755)
        manifest(rig.bundle)
        r = rig.install()
        assert r.returncode == 0, r.stderr
    r = rig.run("--uninstall")
    assert r.returncode == 0, r.stderr
    assert rig.snapshot() == pristine


def test_uninstall_leaves_what_it_did_not_install(rig):
    assert rig.install().returncode == 0
    write(rig.root / "opt/taos/shell/mine", "keep\n")
    write(rig.root / "usr/local/bin/other", "keep\n")
    write(rig.root / "var/lib/taos-native-session/backup/not-listed", "keep\n")
    assert rig.run("--uninstall").returncode == 0
    assert rig.read("opt/taos/shell/mine") == "keep\n" and rig.read("usr/local/bin/other") == "keep\n"
    assert rig.read("var/lib/taos-native-session/backup/not-listed") == "keep\n"
    assert not (rig.root / "etc/systemd/system/taos-mobile.service").exists()


def test_a_pin_check_failure_is_a_warning_only(rig):
    write(rig.root / "etc/shadow", "jay::19000:0:::::\n")
    r = rig.install()
    assert r.returncode == 0, r.stderr
    assert "PIN check FAILED" in r.stderr and "has no PIN" in r.stderr
    assert (rig.root / "etc/systemd/system/taos-mobile.service").is_file()


@pytest.mark.parametrize("scale, warns", [("1", True), ("1.0", True), ("2.5", False), ("1.5", False), (None, False)])
def test_scale_one_warning(rig, scale, warns):
    if scale:
        write(rig.root / "home/jay/.config/taos/sway.d/20-display.conf",
              '# Written by taos-display.\noutput "Unknown Unknown Unknown" mode 1080x2400@120Hz scale %s\n' % scale)
    r = rig.install()
    assert r.returncode == 0, r.stderr
    assert ("saves scale 1" in r.stderr) is warns, r.stderr


@pytest.mark.parametrize("again", [True, False], ids=["install again", "uninstall at once"])
def test_a_run_killed_during_cleanup_keeps_its_backups(rig, again):
    used_phone(rig)
    pristine = rig.snapshot()
    # The clean-up is half done when it dies: one file of the displaced kwin tree is already gone.
    rig.stub("rm", 'case "$*" in *kwin.taos-old*) if [ ! -e {0}/broke ]; then touch {0}/broke\n'
                   '/bin/rm "{1}/opt/taos/kwin.taos-old/bin/taos-kwin-swaybg"; kill -9 $PPID; exit 0; fi ;; esac\n'
                   'exec /bin/rm "$@"'.format(rig.stubs, rig.root))
    assert rig.install().returncode == -9
    if again:
        r = rig.install()
        assert r.returncode == 0, r.stderr
    r = rig.run("--uninstall")
    assert r.returncode == 0, r.stderr
    assert rig.snapshot() == pristine


def test_a_later_install_does_not_claim_a_strangers_file(rig):
    used_phone(rig)
    assert rig.install().returncode == 0
    write(rig.root / "opt/taos/kwin/bin/hand-built", "mine\n")
    write(rig.root / "opt/taos/shell/mine", "mine\n")
    write(rig.root / "opt/taos/kwin/bin/taos-kwin-swaybg", "rebuilt\n")
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    assert rig.install().returncode == 0
    assert rig.run("--uninstall").returncode == 0
    assert rig.read("opt/taos/kwin/bin/hand-built") == "mine\n"
    assert rig.read("opt/taos/kwin/bin/taos-kwin-swaybg") == "rebuilt\n"
    assert rig.read("opt/taos/shell.previous/mine") == "mine\n"
    assert rig.read("opt/taos/shell/bin/taos-bar") == "old bar\n"


SHARED = ["etc/pam.d/kde-fingerprint", "etc/pam.d/kde-smartcard", "usr/local/bin/taos-session-mode",
          "etc/polkit-1/rules.d/50-taos-session.rules", "etc/polkit-1/rules.d/40-taos-status.rules",
          "etc/polkit-1/rules.d/60-taos-session-lock.rules", "usr/local/bin/taos-screen-guard",
          "etc/systemd/user/taos-screen-guard.service", "usr/local/bin/taos-mobile-pin-check",
          "usr/local/bin/taos-mobile-ready", "etc/systemd/system/taos-mobile-ready.service",
          "etc/systemd/system/taos-mobile.service"]


@pytest.mark.parametrize("shared", SHARED)
def test_a_shared_file_is_backed_up_listed_and_restored(rig, shared):
    write(rig.root / shared, "the phone's own\n", 0o700)
    pristine = rig.snapshot()
    for _ in range(2):  # the second run must not replace the backup with our own file
        r = rig.install()
        assert r.returncode == 0, r.stderr
    assert rig.read(shared) != "the phone's own\n"
    assert rig.read("var/lib/taos-native-session/installed.list").splitlines().count("B\t/" + shared) == 1
    assert rig.read("var/lib/taos-native-session/backup/" + shared) == "the phone's own\n"
    assert rig.run("--uninstall").returncode == 0
    assert rig.snapshot() == pristine


def die_at_the_commit(rig):
    """kill -9 between the new installed.list landing and the commit rename."""
    rig.stub("mv", 'case "$*" in *txn/undo*) kill -9 $PPID; exit 0 ;; esac\nexec /bin/mv "$@"')


def test_a_first_run_killed_at_the_commit_is_undone(rig):
    used_phone(rig)
    pristine = rig.snapshot()
    die_at_the_commit(rig)
    assert rig.install().returncode == -9
    r = rig.run("--uninstall")
    assert r.returncode == 0, r.stderr
    assert rig.snapshot() == pristine


def test_a_second_run_killed_at_the_commit_keeps_the_first_list(rig):
    used_phone(rig)
    assert rig.install().returncode == 0
    first = rig.snapshot()
    write(rig.bundle / "bin/taos-new-tool", "#!/bin/sh\n", 0o755)
    manifest(rig.bundle)
    die_at_the_commit(rig)
    assert rig.install().returncode == -9
    (rig.stubs / "mv").unlink()
    rig.systemctl(kiosk="disabled")  # recovers, then refuses
    assert rig.install().returncode == 1
    assert rig.snapshot() == first


UNIT = "home/jay/.config/systemd/user/taos-screen-guard.service"


@pytest.mark.parametrize("state", ["active", "activating", "deactivating"])
@pytest.mark.parametrize("args", ["install", "uninstall"])
def test_nothing_is_changed_under_a_running_native_session(rig, state, args):
    used_phone(rig)
    assert rig.install().returncode == 0
    rig.systemctl(active=state)
    before = rig.snapshot()
    r = rig.install() if args == "install" else rig.run("--uninstall")
    assert r.returncode == 1 and "native session is running" in r.stderr
    assert rig.snapshot() == before


@pytest.mark.parametrize("args", ["install", "uninstall"])
def test_a_second_run_at_the_same_time_is_refused(rig, args):
    """The second run must not take the first one's journal for a dead one."""
    used_phone(rig)
    inner = "--uninstall" if args == "uninstall" else '--bundle "%s"' % rig.bundle
    rig.systemctl(reload='[ ! -e "{1}/before" ] || exit 0; find "{0}" >"{1}/before"; sh "{2}" {3} --root "{0}" >"{1}/second" 2>&1; echo "rc $?" >>"{1}/second"; '
                         'find "{0}" >"{1}/after"'.format(rig.root, rig.stubs, SCRIPT, inner))
    r = rig.install()
    assert r.returncode == 0, r.stderr
    second = (rig.stubs / "second").read_text()
    assert "another install or uninstall is running" in second and second.endswith("rc 75\n")
    assert (rig.stubs / "before").read_text() == (rig.stubs / "after").read_text()


def test_a_rollback_that_fails_keeps_the_originals_and_says_so(rig):
    used_phone(rig)
    pristine = rig.snapshot()
    rig.systemctl(mobile="enabled")
    rig.stub("mv", 'case "$*" in *txn/old/etc/pam.d/kde-smartcard*) echo "mv: no space" >&2; exit 1 ;; esac\nexec /bin/mv "$@"')
    r = rig.install()
    assert r.returncode == 1 and "has been put back" not in r.stderr
    assert "could not put back /etc/pam.d/kde-smartcard" in r.stderr and "NOT everything" in r.stderr
    assert rig.read("var/lib/taos-native-session/txn/old/etc/pam.d/kde-smartcard") == "auth include stock2\n"
    r = rig.run("--uninstall")  # still broken: refuses, and still keeps them
    assert r.returncode == 1 and "could not be undone" in r.stderr
    assert rig.read("var/lib/taos-native-session/txn/old/etc/pam.d/kde-smartcard") == "auth include stock2\n"
    (rig.stubs / "mv").unlink()
    assert rig.run("--uninstall").returncode == 0
    assert rig.snapshot() == pristine


def test_a_rollback_needs_no_free_space(rig):
    """No tool may write a new file while undoing: on a full disk it would come out empty."""
    used_phone(rig)
    pristine = rig.snapshot()
    rig.systemctl(mobile="enabled", reload='cd "%s/var/lib/taos-native-session/txn" && ls >"%s/held" && chmod 500 .' % (rig.root, rig.stubs))
    rig.stub("rm", 'chmod 700 "%s/var/lib/taos-native-session/txn" 2>/dev/null; exec /bin/rm "$@"' % rig.root)
    rig.stub("mv", 'case "$*" in *txn/old*) chmod 700 "%s/var/lib/taos-native-session/txn" ;; esac\nexec /bin/mv "$@"' % rig.root)
    r = rig.install()
    assert r.returncode == 1 and "has been put back" in r.stderr, r.stderr
    assert "undo.rev" not in r.stderr
    assert rig.snapshot() == pristine


@pytest.mark.parametrize("at", ["shell.previous.taos-old", "txn/old/usr/local/bin/taos-session-mode"])
def test_a_rollback_that_is_killed_goes_on_where_it_stopped(rig, at):
    """Killed just after it renamed `at` back: a second rollback must not start again from the newest entry."""
    used_phone(rig)
    pristine = rig.snapshot()
    rig.systemctl(mobile="enabled")
    rig.stub("mv", '/bin/mv "$@" || exit 1\ncase "$1" in *%s) kill -9 $PPID ;; esac' % at)
    assert rig.install().returncode == -9
    (rig.stubs / "mv").unlink()
    rig.systemctl()
    r = rig.run("--uninstall")
    assert r.returncode == 0, r.stderr
    assert rig.snapshot() == pristine


def test_a_journal_line_cut_short_is_skipped(rig):
    used_phone(rig)
    pristine = rig.snapshot()
    rig.systemctl(reload="kill -9 $PPID")
    assert rig.install().returncode == -9
    with open(rig.root / "var/lib/taos-native-session/txn/undo", "a") as f:
        f.write("gone\t/etc")
    rig.systemctl()
    assert rig.run("--uninstall").returncode == 0
    assert rig.snapshot() == pristine


def test_every_journal_line_is_on_the_disk_before_its_change(rig):
    used_phone(rig)
    rig.stub("sync", 'u="%s/var/lib/taos-native-session/txn/undo"; [ ! -f "$u" ] || cp "$u" "%s/synced"' % (rig.root, rig.stubs))
    rig.stub("mv", 'u="%s/var/lib/taos-native-session/txn/undo"; [ ! -f "$u" ] || cmp -s "$u" "%s/synced" || touch "%s/unsynced"\n'
                   'exec /bin/mv "$@"' % (rig.root, rig.stubs, rig.stubs))
    assert rig.install().returncode == 0
    assert (rig.stubs / "synced").exists() and not (rig.stubs / "unsynced").exists()


@pytest.mark.parametrize("then", ["uninstall", "install"])
def test_an_uninstall_killed_while_dropping_backups_is_finished(rig, then):
    used_phone(rig)
    pristine = rig.snapshot()
    assert rig.install().returncode == 0
    rig.stub("rm", 'case "$*" in *backup/etc/pam.d/kde-fingerprint*) kill -9 $PPID; exit 0 ;; esac\nexec /bin/rm "$@"')
    rig.run("--uninstall")
    (rig.stubs / "rm").unlink()
    assert (rig.root / "var/lib/taos-native-session/installed.list.removing").exists()
    if then == "install":
        r = rig.install()
        assert r.returncode == 0 and "finishing an earlier uninstall" in r.stdout, r.stderr
    assert rig.run("--uninstall").returncode == 0
    assert rig.snapshot() == pristine


def test_uninstall_never_leaves_a_login_file_missing(rig):
    used_phone(rig)
    assert rig.install().returncode == 0
    gone = rig.stubs / "gone"
    watch = 'for f in etc/pam.d/kde-fingerprint etc/pam.d/kde-smartcard usr/local/bin/taos-session-mode; do [ -e "%s/$f" ] || touch "%s"; done\n' % (rig.root, gone)
    for tool in ("cp", "mv", "rm"):
        rig.stub(tool, watch + 'exec /bin/%s "$@"' % tool)
    assert rig.run("--uninstall").returncode == 0
    assert not gone.exists()
    assert rig.read("etc/pam.d/kde-fingerprint") == "auth include stock\n"


def test_a_different_guard_unit_of_the_account_is_moved_and_put_back(rig):
    write(rig.root / UNIT, "[Service]\nExecStart=/old/guard\n")
    pristine = rig.snapshot()
    r = rig.install()
    assert r.returncode == 0 and "a different screen guard unit" in r.stdout, r.stderr
    assert not (rig.root / UNIT).exists()
    assert rig.run("--uninstall").returncode == 0
    assert rig.snapshot() == pristine


def test_the_same_guard_unit_of_the_account_stays(rig):
    write(rig.root / UNIT, (KWIN / "systemd/taos-screen-guard.service").read_text())
    assert rig.install().returncode == 0
    assert (rig.root / UNIT).exists()


def test_a_running_user_manager_is_reloaded(rig, monkeypatch):
    want = "runuser -u jay -- env XDG_RUNTIME_DIR=/run/user/10000 systemctl --user daemon-reload"
    assert rig.install().returncode == 0
    assert want not in rig.calls()  # no user manager, nothing to reload
    private = rig.root / "run/user/10000/systemd"
    private.mkdir(parents=True)
    monkeypatch.chdir(private)  # a unix socket path has a length limit
    with socket.socket(socket.AF_UNIX) as s:
        s.bind("private")
        assert rig.install().returncode == 0
        assert rig.calls().count(want) == 1
        assert rig.run("--uninstall").returncode == 0
        assert rig.calls().count(want) == 2


def test_it_installs_the_guard_that_writes_the_health_file(rig):
    """The native session ends itself after a minute without it."""
    assert rig.install().returncode == 0
    assert "taos-screen-guard.health" in rig.read("usr/local/bin/taos-screen-guard")


# ---- an uninstall that cannot copy an original back ------------------------------------------------------------
def full_disk(rig, what):
    """cp and a mv to another file system: the first one that writes `what` leaves an empty file and fails."""
    body = """for last; do :; done
last=$(printf '%%%%s' "$last" | sed 's|/\\./|/|g')
case "$last" in *%s|*%s.taos-new) if [ ! -e "%s/full" ]; then touch "%s/full"; rm -rf "$last"; : >"$last"; echo "no space left" >&2; exit 1; fi ;; esac
exec /bin/%%s "$@\"""" % (what, what, rig.stubs, rig.stubs)
    for tool in ("cp", "mv"):
        rig.stub(tool, body % tool)


@pytest.mark.parametrize("what", ["opt/taos/shell/only-old", "opt/taos/shell/bin/taos-bar", "opt/taos/shell.previous/older",
                                  "etc/pam.d/kde-fingerprint", OWN, RC])
def test_an_uninstall_on_a_full_disk_loses_nothing(rig, what):
    used_phone(rig)
    pristine = rig.snapshot()
    assert rig.install().returncode == 0
    full_disk(rig, what)
    r = rig.run("--uninstall")
    assert (rig.stubs / "full").exists()
    assert r.returncode != 0 and "removed the native session" not in r.stdout, r.stdout
    r = rig.run("--uninstall")
    assert r.returncode == 0, r.stderr
    assert rig.snapshot() == pristine


def test_an_original_that_was_replaced_since_is_kept(rig):
    """The person wrote their own file where an original belongs: theirs stays, and so does the original."""
    used_phone(rig)
    assert rig.install().returncode == 0
    write(rig.root / "opt/taos/shell/only-old", "mine\n")
    r = rig.run("--uninstall")
    assert r.returncode == 0, r.stderr
    assert rig.read("opt/taos/shell/only-old") == "mine\n"
    kept = [p for p in (rig.root / "var/lib/taos-native-session/moved").rglob("*only-old*") if p.is_file()]
    assert [p.read_text() for p in kept] == ["x\n"]
    assert "only-old" in r.stderr and str(kept[0].relative_to(rig.root)) in r.stderr


@pytest.mark.parametrize("own", [OWN + "/metadata.json", UNIT], ids=["folder", "file"])
@pytest.mark.parametrize("at", ["before the rename", "after the rename", "dropping the copy"])
def test_an_uninstall_killed_while_putting_a_moved_original_back_is_finished(rig, own, at):
    used_phone(rig)
    write(rig.root / own, "the person's own\n")
    pristine = rig.snapshot()
    assert rig.install().returncode == 0
    here = str(rig.root / (OWN if own.startswith(OWN) else UNIT))
    name = here.rsplit("/", 1)[1]
    tool, body = {
        "before the rename": ("mv", 'case "$last" in "%s") kill -9 $PPID; exit 1 ;; esac\nexec /bin/mv "$@"' % here),
        "after the rename": ("mv", '/bin/mv "$@" || exit 1\ncase "$last" in "%s") kill -9 $PPID ;; esac' % here),
        "dropping the copy": ("rm", 'case "$last" in */moved/%s.*) kill -9 $PPID; exit 1 ;; esac\nexec /bin/rm "$@"' % name),
    }[at]
    rig.stub(tool, "for last; do :; done\n" + body)
    first = rig.run("--uninstall")
    (rig.stubs / tool).unlink()
    assert first.returncode != 0 and "removed the native session" not in first.stdout, first.stdout
    r = rig.run("--uninstall")
    assert r.returncode == 0 and "WARNING" not in r.stderr, r.stderr
    assert rig.snapshot() == pristine


def test_a_moved_original_that_is_gone_is_reported(rig):
    used_phone(rig)
    assert rig.install().returncode == 0
    [saved] = moved(rig)
    (saved / "metadata.json").unlink()
    saved.rmdir()
    r = rig.run("--uninstall")
    assert r.returncode == 0 and "/" + OWN in r.stderr and "missing" in r.stderr, r.stderr


@pytest.mark.parametrize("path", ["etc/pam.d/kde-fingerprint", "etc/pam.d/kde-smartcard", "usr/local/bin/taos-session-mode"])
@pytest.mark.parametrize("args", ["install", "uninstall"])
def test_a_shared_file_is_never_half_written(rig, args, path):
    """Killed in the middle of writing it: what stands there is the old file or the new one, whole."""
    used_phone(rig)
    old = rig.read(path)
    if args == "uninstall":
        assert rig.install().returncode == 0
    whole = {old, rig.read(path), (KWIN / {"usr/local/bin/taos-session-mode": "../kiosk/bin/taos-session-mode"}.get(path, path)).read_text()}
    rig.stub("cp", """for last; do :; done
case "$last" in "%s"|"%s.taos-new") printf half >"$last"; touch "%s/hit"; kill -9 $PPID; exit 1 ;; esac
exec /bin/cp "$@\"""" % (rig.root / path, rig.root / path, rig.stubs))
    assert (rig.install() if args == "install" else rig.run("--uninstall")).returncode != 0
    assert (rig.stubs / "hit").exists()
    assert rig.read(path) in whole


# ---- the kiosk's fallback: Plasma Mobile must still find a shell -----------------------------------------------
def saved_settings(rig):
    return list((rig.root / "var/lib/taos-native-session").rglob("plasmashellrc*"))


def test_plasma_is_not_left_asking_for_the_package_that_was_moved(rig):
    used_phone(rig)
    r = rig.install()
    assert r.returncode == 0, r.stderr
    assert rig.read(RC) == PLASMA.replace(KEY, "")
    assert stat.S_IMODE((rig.root / RC).stat().st_mode) == 0o600
    [saved] = saved_settings(rig)
    assert saved.read_text() == PLASMA
    assert "/" + RC in r.stdout


@pytest.mark.parametrize("text", [
    PLASMA.replace(KEY, ""), PLASMA.replace(KEY, "ShellPackage=org.kde.plasma.nano\n"), PLASMA.replace("[Shell]", "[Other]"),
    PLASMA.replace("[Shell]", "[Shell][Sub]"), PLASMA.replace(KEY, "#" + KEY), PLASMA.replace(KEY, KEY.replace("shell\n", "shell2\n")), ""],
    ids=["no key", "another shell", "another group", "a subgroup", "a comment", "a longer name", "empty"])
def test_other_plasma_settings_are_not_touched(rig, text):
    used_phone(rig)
    write(rig.root / RC, text, 0o600)
    inode = (rig.root / RC).stat().st_ino
    assert rig.install().returncode == 0
    assert rig.read(RC) == text and (rig.root / RC).stat().st_ino == inode and saved_settings(rig) == []
    assert rig.run("--uninstall").returncode == 0
    assert rig.read(RC) == text


@pytest.mark.parametrize("line", ["ShellPackage[$e]=org.taos.mobileshell\n", " ShellPackage = org.taos.mobileshell \n", KEY + KEY],
                         ids=["expanded", "spaces", "twice"])
def test_every_way_to_write_the_key_is_found(rig, line):
    used_phone(rig)
    write(rig.root / RC, PLASMA.replace(KEY, line), 0o600)
    pristine = rig.snapshot()
    assert rig.install().returncode == 0
    assert rig.read(RC) == PLASMA.replace(KEY, "")
    assert rig.run("--uninstall").returncode == 0
    assert rig.snapshot() == pristine


@pytest.mark.parametrize("group", [True, False], ids=["group kept", "group gone"])
def test_uninstall_keeps_what_plasma_wrote_since(rig, group):
    used_phone(rig)
    assert rig.install().returncode == 0
    now = PLASMA.replace(KEY, "").replace("floating=0", "floating=1")
    if not group:
        now = now.replace("[Shell]\n\n", "")
    write(rig.root / RC, now, 0o600)
    r = rig.run("--uninstall")
    assert r.returncode == 0, r.stderr
    want = now.replace("[Shell]\n", "[Shell]\n" + KEY) if group else now + "\n[Shell]\n" + KEY
    assert rig.read(RC) == want
    assert stat.S_IMODE((rig.root / RC).stat().st_mode) == 0o600
    assert not (rig.root / "var/lib/taos-native-session").exists()


def test_uninstall_leaves_a_shell_chosen_since(rig):
    used_phone(rig)
    assert rig.install().returncode == 0
    now = PLASMA.replace(KEY, "ShellPackage=org.kde.plasma.nano\n")
    write(rig.root / RC, now, 0o600)
    r = rig.run("--uninstall")
    assert r.returncode == 0 and "/" + RC in r.stderr, r.stderr
    assert rig.read(RC) == now
    assert [p.read_text() for p in saved_settings(rig)] == [PLASMA]


def test_uninstall_never_names_a_package_that_is_not_back(rig):
    """Plasma would not start at all."""
    used_phone(rig)
    assert rig.install().returncode == 0
    [saved] = moved(rig)
    (saved / "metadata.json").unlink()
    saved.rmdir()
    r = rig.run("--uninstall")
    assert r.returncode == 0 and "/" + RC in r.stderr, r.stderr
    assert rig.read(RC) == PLASMA.replace(KEY, "")


@pytest.mark.parametrize("args", ["install", "uninstall"])
def test_plasma_can_start_at_every_moment(rig, args):
    """Whatever is killed or loses power: the package is there whenever the settings name it, and the settings are whole."""
    used_phone(rig)
    if args == "uninstall":
        assert rig.install().returncode == 0
    look = """for last; do :; done
look() {{
    if grep -q 'ShellPackage=org.taos.mobileshell' "{0}/{1}" && [ ! -f "{0}/{2}/metadata.json" ]; then echo "$1 {3} $*" >>"{4}/broken"; fi
    grep -q 'performed=a.js,b.js' "{0}/{1}" || echo "$1 half {3} $*" >>"{4}/broken"
    echo x >>"{4}/looks"
}}
look before "$@"; /bin/{3} "$@"; rc=$?; look after "$@"; exit $rc"""
    for tool in ("cp", "mv", "rm"):
        rig.stub(tool, look.format(rig.root, RC, OWN, tool, rig.stubs))
    r = rig.install() if args == "install" else rig.run("--uninstall")
    assert r.returncode == 0, r.stderr
    assert (rig.stubs / "looks").exists()
    assert not (rig.stubs / "broken").exists(), (rig.stubs / "broken").read_text()


@pytest.mark.parametrize("args", ["install", "uninstall"])
@pytest.mark.parametrize("when", ["before", "after"])
def test_a_kill_at_the_settings_file_is_finished(rig, args, when):
    used_phone(rig)
    pristine = rig.snapshot()
    if args == "uninstall":
        assert rig.install().returncode == 0
    here = rig.root / RC
    body = {"before": 'case "$last" in "%s") touch "%s/hit"; kill -9 $PPID; exit 1 ;; esac\nexec /bin/mv "$@"',
            "after": '/bin/mv "$@" || exit 1\ncase "$last" in "%s") touch "%s/hit"; kill -9 $PPID ;; esac'}[when]
    rig.stub("mv", "for last; do :; done\n" + body % (here, rig.stubs))
    assert (rig.install() if args == "install" else rig.run("--uninstall")).returncode != 0
    assert (rig.stubs / "hit").exists()
    (rig.stubs / "mv").unlink()
    if args == "install":
        assert rig.install().returncode == 0
        assert rig.read(RC) == PLASMA.replace(KEY, "")
    r = rig.run("--uninstall")
    assert r.returncode == 0 and "WARNING" not in r.stderr, r.stderr
    assert rig.snapshot() == pristine


def test_settings_behind_a_link_are_refused_before_anything_changes(rig):
    used_phone(rig)
    (rig.root / RC).rename(rig.root / "home/jay/dotfile")
    (rig.root / RC).symlink_to("../dotfile")
    refused(rig, "/" + RC)


def test_settings_that_cannot_be_read_stop_the_install(rig):
    """Not taken for settings without the key: Plasma would be left without a shell."""
    used_phone(rig)
    rig.stub("awk", 'for last; do :; done\ncase "$last" in */plasmashellrc) echo "awk: error" >&2; exit 2 ;; esac\nexec /usr/bin/awk "$@"')
    refused(rig, "could not read /" + RC)


# ---- tsk-7mbncy: exactly one of kiosk and screen step ------------------------------------------
SCREEN_FILES = ("usr/local/bin/taos-screen-set", "usr/local/bin/taos-screen-boot",
                "usr/local/bin/taos-screen-start",
                "etc/systemd/system/taos-screen.service")


def screen_setting(rig):
    p = rig.root / "var/lib/taos/screen"
    return p.read_text().strip() if p.exists() else None


def stateful_stub(rig, state):
    """A systemctl stub that keeps the enabled state in a file: enable and
    disable change it, is-enabled reads it, show answers loaded. Every call is
    logged, so a test can replay the log. Used by the taos-screen-boot tests."""
    rig.stub("systemctl", '''echo "$*" >>"%s"
state_file="%s"
unit=""
for a in "$@"; do case "$a" in *.service) unit="$a" ;; esac; done
case "$1" in
enable)  grep -qx "$unit" "$state_file" 2>/dev/null || echo "$unit" >>"$state_file" ;;
disable) grep -vx "$unit" "$state_file" 2>/dev/null >"$state_file.tmp" \\
         || true; mv "$state_file.tmp" "$state_file" ;;
is-enabled) grep -qx "$unit" "$state_file" 2>/dev/null && echo enabled || echo disabled ;;
show) echo loaded ;;
esac''' % (rig.log, state))


def stub_taos_stat(rig, uid, mode):
    """stat reports a fixed uid and mode for /var/lib/taos, and the real one elsewhere."""
    rig.stub("stat", 'for last; do :; done\ncase "$last" in */var/lib/taos) echo "%s %s"; exit 0 ;; esac\nexec /usr/bin/stat "$@"' % (uid, mode))


def test_only_kiosk_enabled_installs_and_writes_the_default(rig):
    """The default rig: kiosk enabled, screen not. Exactly one, so it installs."""
    r = rig.install()
    assert r.returncode == 0, r.stderr
    for f in SCREEN_FILES:
        assert (rig.root / f).exists(), f
    assert screen_setting(rig) == "kiosk"


def test_only_screen_enabled_installs(rig):
    rig.systemctl(kiosk="disabled", screen="enabled")
    r = rig.install()
    assert r.returncode == 0, r.stderr
    for f in SCREEN_FILES:
        assert (rig.root / f).exists(), f


def test_both_units_enabled_is_refused_and_names_both(rig):
    rig.systemctl(kiosk="enabled", screen="enabled")
    refused(rig, "both taos-kiosk.service and taos-screen.service are enabled")


def test_neither_unit_enabled_is_refused(rig):
    rig.systemctl(kiosk="disabled", screen="disabled")
    refused(rig, "neither taos-kiosk.service nor taos-screen.service is enabled")


def test_an_existing_setting_is_kept(rig):
    stub_taos_stat(rig, 0, "755")  # the folder reads as root 755, so the check passes
    write(rig.root / "var/lib/taos/screen", "native\n")
    r = rig.install()
    assert r.returncode == 0, r.stderr
    for f in SCREEN_FILES:
        assert (rig.root / f).exists(), f
    assert screen_setting(rig) == "native"  # not overwritten with the default


def test_the_folder_missing_is_made_root_755(rig):
    r = rig.install()
    assert r.returncode == 0, r.stderr
    d = rig.root / "var/lib/taos"
    assert d.is_dir()
    assert stat.S_IMODE(d.stat().st_mode) == 0o755


def test_the_folder_as_a_link_is_refused(rig):
    (rig.root / "var/lib/taos").symlink_to("/etc")
    refused(rig, "/var/lib/taos is a link")


def test_the_folder_owned_by_another_is_refused(rig):
    write(rig.root / "var/lib/taos/keep", "x\n")  # make the folder exist
    stub_taos_stat(rig, 1000, "755")  # reads as owned by uid 1000, not root
    refused(rig, "/var/lib/taos is not owned by root")


def test_the_folder_writable_for_others_is_refused(rig):
    write(rig.root / "var/lib/taos/keep", "x\n")
    stub_taos_stat(rig, 0, "777")  # root-owned but group/other writable
    refused(rig, "/var/lib/taos is writable by group or others")


def test_uninstall_removes_the_screen_files_and_a_setting_it_wrote(rig):
    r = rig.install()
    assert r.returncode == 0, r.stderr
    assert screen_setting(rig) == "kiosk"
    assert rig.run("--uninstall").returncode == 0
    for f in SCREEN_FILES:
        assert not (rig.root / f).exists(), f
    assert screen_setting(rig) is None  # the default we wrote is gone; kiosk stays the boot


def test_the_boot_command_is_installed_755_and_uninstall_removes_it(rig):
    """tsk-qdfpc4 test 10: the installer puts taos-screen-boot at 755 and --uninstall takes it away."""
    assert rig.install().returncode == 0
    installed = rig.root / "usr/local/bin/taos-screen-boot"
    assert installed.exists()
    assert stat.S_IMODE(installed.stat().st_mode) == 0o755
    assert os.access(installed, os.X_OK)
    assert rig.run("--uninstall").returncode == 0
    assert not installed.exists()


def test_uninstall_refuses_while_a_screen_switch_holds_the_boot_lock(rig):
    """tsk-qdfpc4 item l: --uninstall takes the boot lock before it touches the
    screen files, so an `on` in between cannot leave the files gone with the
    kiosk off. While the lock is held the uninstall refuses and removes nothing."""
    import fcntl
    assert rig.install().returncode == 0
    lock = rig.root / "run" / "taos-screen-boot.lock"
    assert lock.parent.is_dir()
    fd = os.open(str(lock), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
                 | os.O_CLOEXEC, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        before = rig.snapshot()
        r = rig.run("--uninstall")
        assert r.returncode != 0, r.stdout
        assert "a screen switch is running; try again" in r.stderr, r.stderr
        assert rig.snapshot() == before
        # The screen files are still there: nothing was removed.
        assert (rig.root / "usr/local/bin/taos-screen-boot").exists()
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    # Released: the uninstall goes through.
    assert rig.run("--uninstall").returncode == 0
    assert not (rig.root / "usr/local/bin/taos-screen-boot").exists()


def test_uninstall_without_a_run_folder_still_works(rig):
    """tsk-qdfpc4 item l: no "$ROOT/run" folder (a --root prefix with none) means
    no lock, and the uninstall goes on as before."""
    assert rig.install().returncode == 0
    shutil.rmtree(rig.root / "run")
    assert rig.run("--uninstall").returncode == 0
    assert not (rig.root / "usr/local/bin/taos-screen-boot").exists()


def test_uninstall_when_the_lock_path_is_a_folder_says_one_clear_line(rig):
    """tsk-p4xyqp point 4: when "$ROOT/run/taos-screen-boot.lock" cannot be
    opened (it is a folder here), --uninstall ends with one clear line through
    die, nothing removed. A failed redirection on exec ends the shell without a
    word, so the open is tested in a subshell first and the failure is a die."""
    assert rig.install().returncode == 0
    # The lock path is a folder: it cannot be opened for writing. (After a plain
    # install the lock file is not there yet; only an uninstall or a screen
    # switch creates it.)
    lock = rig.root / "run" / "taos-screen-boot.lock"
    if lock.is_dir():
        shutil.rmtree(lock)
    elif lock.exists():
        lock.unlink()
    lock.mkdir()
    before = rig.snapshot()
    r = rig.run("--uninstall")
    assert r.returncode != 0, r.stdout
    # One clear line through die, naming the lock; not a bare shell exit.
    assert "install-native-session:" in r.stderr, r.stderr
    assert "taos-screen-boot.lock" in r.stderr, r.stderr
    # Nothing removed: the screen files are still there.
    assert rig.snapshot() == before
    assert (rig.root / "usr/local/bin/taos-screen-boot").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="TAOS_ROOT counts only when not root")
def test_on_refuses_an_unfinished_install_and_off_works(rig):
    """tsk-qdfpc4 item m: `on` refuses an install that did not finish (no
    installed.list, or an open txn/undo) and changes nothing; `off` works in all
    three states, because it is the way back. The installed.list here is the one
    the installer itself wrote."""
    assert rig.install().returncode == 0
    installed = rig.root / "usr/local/bin/taos-screen-boot"
    state = rig.bundle.parent / "unit.state"
    stateful_stub(rig, state)

    def boot(*args):
        env = {**os.environ, "PATH": "%s:%s" % (rig.stubs, os.environ["PATH"]),
               "TAOS_ROOT": str(rig.root)}
        return subprocess.run(["python3", str(installed), *args], env=env,
                              capture_output=True, text=True, timeout=60)

    lst = rig.root / "var/lib/taos-native-session/installed.list"
    txn = rig.root / "var/lib/taos-native-session/txn"
    # No installed.list: `on` refuses, the systemctl log stays empty.
    lst.unlink()
    n = len(rig.calls())
    r = boot("on")
    assert r.returncode == 1, r.stderr
    assert "the install of the screen step is not finished" in r.stderr
    assert rig.calls()[n:] == [], rig.calls()[n:]
    # An open journal (txn/undo): the same refusal.
    write(lst, "")
    txn.mkdir()
    write(txn / "undo", "gone\t/etc/x\t.\n")
    n = len(rig.calls())
    r = boot("on")
    assert r.returncode == 1, r.stderr
    assert "the install of the screen step is not finished" in r.stderr
    assert rig.calls()[n:] == [], rig.calls()[n:]
    # txn/done only: that run is committed, `on` works.
    (txn / "undo").unlink()
    write(txn / "done", "")
    write(state, "taos-kiosk.service\n", 0o644)
    r = boot("on")
    assert r.returncode == 0, r.stderr
    # `off` works in all three states (the way back): restore the kiosk state.
    write(state, "taos-screen.service\n", 0o644)
    r = boot("off")
    assert r.returncode == 0, r.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="TAOS_ROOT counts only when not root")
def test_a_first_install_gets_the_boot_command_and_on_works_right_after(rig):
    """tsk-qdfpc4 first-install rule: an empty root gets the program and `on` works with nothing set by hand."""
    # Item m: `on` refuses unless installed.list is a file, so the list that
    # satisfies it must be the one the installer itself writes. Remove any list
    # first (the Rig may carry one), so only the installer's write can pass.
    (rig.root / "var/lib/taos-native-session/installed.list").unlink(missing_ok=True)
    assert rig.install().returncode == 0
    installed = rig.root / "usr/local/bin/taos-screen-boot"
    assert installed.exists() and stat.S_IMODE(installed.stat().st_mode) == 0o755
    assert (rig.root / "var/lib/taos-native-session/installed.list").is_file()
    # The default setting the installer wrote, and the unit files it put, are what `on` needs.
    assert screen_setting(rig) == "kiosk"
    assert (rig.root / "etc/systemd/system/taos-screen.service").exists()
    assert (rig.root / "usr/local/bin/taos-screen-start").exists()
    assert (rig.root / "usr/local/bin/taos-screen-set").exists()
    # A stateful systemctl stub: enable/disable change it, is-enabled reads it, show answers loaded.
    # The default kiosk unit is enabled, the screen unit is not, and both are loaded.
    state = rig.bundle.parent / "unit.state"
    stateful_stub(rig, state)
    write(state, "taos-kiosk.service\n", 0o644)
    env = {**os.environ, "PATH": "%s:%s" % (rig.stubs, os.environ["PATH"]), "TAOS_ROOT": str(rig.root)}
    # Only the part of the log written after the program started counts: the
    # installer run above logged its own systemctl calls to the same file.
    n_before = len(rig.calls())
    r = subprocess.run(["python3", str(installed), "on"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    # `on` enabled the screen unit first, read it back, then disabled the kiosk unit.
    log = rig.calls()[n_before:]
    assert "enable taos-screen.service" in log and "disable taos-kiosk.service" in log
    assert log.index("enable taos-screen.service") < log.index("disable taos-kiosk.service")
    now = state.read_text().split()
    assert "taos-screen.service" in now and "taos-kiosk.service" not in now


def answer_only(rig, answers):
    """A systemctl stub that answers only what it is told; every other question gets no answer."""
    lines = 'echo "$*" >>"%s"\ncase "$*" in\n' % rig.log
    for call, word in answers.items():
        lines += '"%s") echo %s ;;\n' % (call, word)
    lines += "esac\n"
    rig.stub("systemctl", lines)


def test_a_screen_unit_that_gives_no_answer_counts_as_not_enabled(rig):
    """The fresh-phone case: the installer installs taos-screen.service itself, so before the
    first run the unit gives no answer. That must read as not enabled, and the kiosk alone is one."""
    answer_only(rig, {"is-enabled taos-kiosk.service": "enabled",
                      "is-enabled taos-mobile.service": "static",
                      "is-active taos-mobile.service": "inactive"})
    r = rig.install()
    assert r.returncode == 0, r.stderr
    assert screen_setting(rig) == "kiosk"
    for f in SCREEN_FILES:
        assert (rig.root / f).exists(), f


def test_no_answer_for_both_units_is_refused(rig):
    """Neither unit answers: the phone has no screen step, and that is refused by name."""
    answer_only(rig, {"is-enabled taos-mobile.service": "static",
                      "is-active taos-mobile.service": "inactive"})
    refused(rig, "neither taos-kiosk.service nor taos-screen.service is enabled")


def test_static_is_read_as_not_enabled_not_as_an_exit_code(rig):
    """`static` exits 0 but has no [Install]: it is not on. The screen unit alone is the one."""
    answer_only(rig, {"is-enabled taos-kiosk.service": "static",
                      "is-enabled taos-screen.service": "enabled",
                      "is-enabled taos-mobile.service": "static",
                      "is-active taos-mobile.service": "inactive"})
    r = rig.install()
    assert r.returncode == 0, r.stderr
    for f in SCREEN_FILES:
        assert (rig.root / f).exists(), f


def test_a_screen_unit_answered_static_is_not_enabled(rig):
    """Both answered, kiosk static and screen static: nothing is enabled, refused by name."""
    answer_only(rig, {"is-enabled taos-kiosk.service": "static",
                      "is-enabled taos-screen.service": "static",
                      "is-enabled taos-mobile.service": "static",
                      "is-active taos-mobile.service": "inactive"})
    refused(rig, "neither taos-kiosk.service nor taos-screen.service is enabled")


# ---- tsk-cujpbe: --uninstall refuses while the kiosk unit is not enabled -----------------------
def test_uninstall_refuses_when_kiosk_is_disabled_and_screen_is_enabled(rig):
    """The screen unit is what the phone boots. Taking it away while the kiosk is off leaves no screen."""
    assert rig.install().returncode == 0
    rig.systemctl(kiosk="disabled", screen="enabled")
    before = rig.snapshot()
    r = rig.run("--uninstall")
    assert r.returncode != 0 and "taos-kiosk.service is not enabled" in r.stderr, r.stderr
    assert rig.snapshot() == before
    assert screen_setting(rig) == "kiosk"
    for f in SCREEN_FILES:
        assert (rig.root / f).exists(), f


def test_uninstall_refuses_when_kiosk_and_screen_are_both_disabled(rig):
    assert rig.install().returncode == 0
    rig.systemctl(kiosk="disabled", screen="disabled")
    before = rig.snapshot()
    r = rig.run("--uninstall")
    assert r.returncode != 0 and "taos-kiosk.service is not enabled" in r.stderr, r.stderr
    assert rig.snapshot() == before
    assert screen_setting(rig) == "kiosk"


def test_uninstall_with_the_kiosk_enabled_still_removes_the_session(rig):
    pristine = rig.snapshot()
    assert rig.install().returncode == 0
    r = rig.run("--uninstall")
    assert r.returncode == 0, r.stderr
    assert rig.snapshot() == pristine


def test_uninstall_with_nothing_installed_says_so_when_the_kiosk_is_disabled(rig):
    rig.systemctl(kiosk="disabled", screen="disabled")
    r = rig.run("--uninstall")
    assert r.returncode == 0, r.stderr
    assert "nothing installed" in r.stdout


# ---- tsk-rvhl43: the phone screen switch, stage 0 -------------------------------------------------
# logind and ctrl-alt-del: the drop-in names both power keys, the mask is recorded, and logind is
# never asked for a restart, a reload or a kill, because that can end the running session.
LOGIND_DROPIN = "etc/systemd/logind.conf.d/50-taos-phone.conf"
CAD_LINK = "etc/systemd/system/ctrl-alt-del.target"
CAD_TARGET = "/usr/lib/systemd/system/reboot.target"


def test_the_phone_screen_files_are_there_after_an_install(rig):
    r = rig.install()
    assert r.returncode == 0, r.stderr
    assert (rig.root / LOGIND_DROPIN).is_file()
    assert os.readlink(rig.root / CAD_LINK) == "/dev/null"
    assert "HandlePowerKey=ignore" in rig.read(LOGIND_DROPIN)
    assert "HandlePowerKeyLongPress=ignore" in rig.read(LOGIND_DROPIN)
    assert "power key setting for logind counts from the next boot" in r.stdout
    # Never a whole logind.conf: a file of that name in /etc hides /usr/lib/systemd/logind.conf.
    assert not (rig.root / "etc/systemd/logind.conf").exists()
    assert not (rig.root / "etc/systemd/logind.conf").is_symlink()


def test_uninstall_puts_the_earlier_ctrl_alt_del_link_back_byte_for_byte(rig):
    os.symlink(CAD_TARGET, rig.root / CAD_LINK)
    assert rig.install().returncode == 0
    assert os.readlink(rig.root / CAD_LINK) == "/dev/null"
    assert rig.run("--uninstall").returncode == 0
    assert os.path.islink(rig.root / CAD_LINK)
    assert os.readlink(rig.root / CAD_LINK) == CAD_TARGET


def test_uninstall_removes_our_ctrl_alt_del_mask_when_there_was_none(rig):
    assert rig.install().returncode == 0
    assert os.readlink(rig.root / CAD_LINK) == "/dev/null"
    assert rig.run("--uninstall").returncode == 0
    assert not os.path.lexists(rig.root / CAD_LINK)
    assert not (rig.root / LOGIND_DROPIN).exists()


def test_a_run_that_fails_after_the_link_was_replaced_puts_the_old_link_back(rig):
    os.symlink(CAD_TARGET, rig.root / CAD_LINK)
    # Fail the install after the mask is in place: the kiosk unit answers disabled at the very end.
    rig.stub("systemctl", '''case "$*" in
"is-enabled taos-kiosk.service") if [ -e "%s/asked" ]; then echo disabled; else touch "%s/asked"; echo enabled; fi ;;
"is-enabled taos-mobile.service") echo static ;;
"is-active taos-mobile.service") echo inactive ;;
esac''' % (rig.stubs, rig.stubs))
    before = rig.snapshot()
    r = rig.install()
    assert r.returncode != 0, r.stdout
    assert (rig.stubs / "asked").exists()  # it got as far as the end
    assert os.path.islink(rig.root / CAD_LINK)
    assert os.readlink(rig.root / CAD_LINK) == CAD_TARGET
    assert rig.snapshot() == before


def test_logind_is_never_asked_for_a_restart_reload_or_kill(rig):
    assert rig.install().returncode == 0
    assert rig.run("--uninstall").returncode == 0
    for call in rig.calls():
        low = call.lower()
        assert "systemd-logind" not in low, call
        assert "logind" not in low, call


def test_the_powerdevil_check_fails_on_a_made_up_unit(tmp_path):
    """A unit that names a Plasma power service fails the check; the ones we ship pass it."""
    check = tmp_path / "tests" / "check.sh"
    check.parent.mkdir()
    shutil.copy(KWIN / "tests" / "check_no_plasma_power_service.sh", check)

    def run(script):
        return subprocess.run(["sh", str(script)], capture_output=True, text=True)

    ours = run(KWIN / "tests" / "check_no_plasma_power_service.sh")
    assert ours.returncode == 0, ours.stderr
    # Nothing to check is no pass.
    units = tmp_path / "systemd"
    units.mkdir()
    assert run(check).returncode == 1
    (units / "good.service").write_text("[Service]\nExecStart=/usr/local/bin/taos-power-key\n")
    assert run(check).returncode == 0
    line = "ExecStart=/usr/lib/org_kde_powerdevil"
    (units / "made-up.service").write_text("[Service]\n" + line + "\n")
    bad = run(check)
    assert bad.returncode == 1
    assert line in bad.stderr and "made-up.service names a Plasma power service" in bad.stderr


# ---- tsk-7hzida: the screen fallback, the logind drop-in, and the first install -------------
def test_the_fallback_program_and_unit_are_installed_755_644_and_uninstall_removes_them(rig):
    """tsk-7hzida point 5: the installer puts taos-screen-fallback (755) and its unit
    (644) with `put`, so the journal and --uninstall handle them like every other
    file. taos-status.service is NOT part of this card."""
    assert rig.install().returncode == 0
    program = rig.root / "usr/local/bin/taos-screen-fallback"
    unit_file = rig.root / "etc/systemd/system/taos-screen-fallback.service"
    assert program.exists() and stat.S_IMODE(program.stat().st_mode) == 0o755
    assert os.access(program, os.X_OK)
    assert unit_file.exists() and stat.S_IMODE(unit_file.stat().st_mode) == 0o644
    # The unit names the program and is the OnFailure target of the session.
    text = unit_file.read_text()
    assert "ExecStart=/usr/local/bin/taos-screen-fallback" in text
    assert "Type=oneshot" in text
    assert "StartLimitIntervalSec=0" in text
    assert "RemainAfterExit" not in text
    assert "[Install]" not in text
    # taos-status.service is not installed by this card.
    assert not (rig.root / "etc/systemd/system/taos-status.service").exists()
    # Both files are in the journal, so --uninstall takes them away.
    assert rig.run("--uninstall").returncode == 0
    assert not program.exists()
    assert not unit_file.exists()


def test_a_first_install_gets_the_fallback_program_and_unit(rig):
    """tsk-7hzida first-install rule: a phone flashed for the first time gets the
    program, its unit and both changed units with nothing set by hand."""
    assert rig.install().returncode == 0
    assert (rig.root / "usr/local/bin/taos-screen-fallback").exists()
    assert (rig.root / "etc/systemd/system/taos-screen-fallback.service").exists()
    # Both changed units name the fallback in OnFailure and not the kiosk there.
    for name in ("taos-mobile.service", "taos-mobile-ready.service"):
        text = (rig.root / "etc/systemd/system" / name).read_text()
        onfailure = [ln for ln in text.splitlines() if ln.startswith("OnFailure=")]
        assert onfailure == ["OnFailure=taos-screen-fallback.service"], (name, onfailure)


def test_a_phone_with_the_old_units_gets_the_new_ones_by_running_the_installer_again(rig):
    """tsk-7hzida first-install rule, the upgrade side: a phone that has the OLD
    units (OnFailure=taos-kiosk.service) and neither the fallback program nor its
    unit gets both, and the new units, by running the installer again."""
    # An old phone has the OLD units and no fallback program or unit. Install
    # once, then put the phone back to that state: the two units hand-edited to
    # the kiosk OnFailure, and the fallback program and unit removed. Running the
    # installer again must bring all of them.
    assert rig.install().returncode == 0
    for name in ("taos-mobile.service", "taos-mobile-ready.service"):
        p = rig.root / "etc/systemd/system" / name
        text = p.read_text().replace("OnFailure=taos-screen-fallback.service",
                                     "OnFailure=taos-kiosk.service")
        p.write_text(text)
    (rig.root / "usr/local/bin/taos-screen-fallback").unlink()
    (rig.root / "etc/systemd/system/taos-screen-fallback.service").unlink()
    # The phone is now old: no fallback program, no fallback unit, kiosk OnFailure.
    assert not (rig.root / "usr/local/bin/taos-screen-fallback").exists()
    assert not (rig.root / "etc/systemd/system/taos-screen-fallback.service").exists()
    # Install again: the program, its unit and the new units all come back.
    assert rig.install().returncode == 0
    assert (rig.root / "usr/local/bin/taos-screen-fallback").exists()
    assert (rig.root / "etc/systemd/system/taos-screen-fallback.service").exists()
    for name in ("taos-mobile.service", "taos-mobile-ready.service"):
        text = (rig.root / "etc/systemd/system" / name).read_text()
        onfailure = [ln for ln in text.splitlines() if ln.startswith("OnFailure=")]
        assert onfailure == ["OnFailure=taos-screen-fallback.service"], (name, onfailure)


def test_the_logind_drop_in_names_killuserprocesses_and_logind_is_never_restarted(rig):
    """tsk-7hzida point 7: the drop-in now names three settings (both power keys
    and KillUserProcesses=yes), and the installer never restarts logind."""
    assert rig.install().returncode == 0
    dropin = rig.root / "etc/systemd/logind.conf.d/50-taos-phone.conf"
    assert dropin.exists()
    text = dropin.read_text()
    assert "KillUserProcesses=yes" in text
    assert "HandlePowerKey=ignore" in text
    assert "HandlePowerKeyLongPress=ignore" in text
    # The installer never restarts, reloads or kills logind.
    assert not [c for c in rig.calls() if "logind" in c]
    # And it says so at the end.
    out = rig.install()
    assert "logind was not restarted" in out.stdout
# ---- tsk-4twa3f: updating: versioned copies under /var/lib/taos-native-session ----------------
# A version that is put aside is one COPY with the layout of the card: kwin/ (without tests,
# __pycache__ and *.pyc), kiosk/bin/taos-session-mode, kiosk/etc/50-taos-session.rules, bundle/
# and SUMS. The ID of a copy is the sha256 of its SUMS file. installed.id holds the ID of the
# version that is installed; a folder counts as installed when its ID equals it, never by exit code.
STATE = "var/lib/taos-native-session"
KIOSK_FILES = ["kiosk/bin/taos-session-mode", "kiosk/etc/50-taos-session.rules"]


def state(rig):
    return rig.root / STATE


def installed_id(rig):
    p = state(rig) / "installed.id"
    return p.read_text().strip() if p.exists() else None


def copy_id(rig, folder):
    sums = state(rig) / folder / "SUMS"
    return hashlib.sha256(sums.read_bytes()).hexdigest() if sums.exists() else None


def ok(rig, r):
    assert r.returncode == 0, r.stderr
    return r


def stage(rig):
    return rig.run("--stage", "--bundle", str(rig.bundle))


def run_from(rig, folder, *args):
    """Run the installer from a copy's own kwin, the way the boot step would."""
    script = state(rig) / folder / "kwin" / "install-native-session.sh"
    assert script.is_file(), script
    env = {**os.environ, "PATH": "%s:%s" % (rig.stubs, os.environ["PATH"])}
    return subprocess.run(["sh", str(script), *args, "--root", str(rig.root)],
                          env=env, capture_output=True, text=True, timeout=60)


def staged_copy(rig, tag=b"v2"):
    """A phone with a version installed, a new version staged, and next moved to applying."""
    ok(rig, rig.install())
    write(rig.bundle / "bin/taos-bar", AARCH64 + tag, 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))
    shutil.copytree(state(rig) / "next", state(rig) / "applying")
    return rig


def test_stage_puts_a_copy_in_next_and_changes_nothing_else(rig):
    """--stage while the session runs: a copy in next, the snapshot outside next unchanged, no daemon-reload."""
    ok(rig, rig.install())
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)   # a NEW version, so staging really puts one aside
    manifest(rig.bundle)
    rig.systemctl(active="active")  # the session runs: --stage is still allowed
    before = rig.snapshot()
    n = len(rig.calls())
    r = stage(rig)
    assert r.returncode == 0, r.stderr
    after = rig.snapshot()
    for key in before:
        assert after.get(key) == before[key], key
    for key in after:
        if key.startswith(STATE + "/"):
            continue
        assert key in before and before[key] == after[key], key
    assert "daemon-reload" not in rig.calls()[n:]
    assert (state(rig) / "next" / "SUMS").is_file()
    for name in ("kwin", "kiosk", "bundle"):
        assert (state(rig) / "next" / name).is_dir(), name
    for rel in KIOSK_FILES:
        assert (state(rig) / "next" / rel).is_file(), rel
    # the copy's kwin carries no tests, no __pycache__ and no *.pyc
    assert not (state(rig) / "next" / "kwin" / "tests").exists()
    # without --stage the same rig refuses, as today
    r2 = rig.install()
    assert r2.returncode != 0 and "native session is running" in r2.stderr


def test_a_stage_needs_something_installed(rig):
    r = stage(rig)
    assert r.returncode != 0 and "nothing is installed" in r.stderr
    assert not (state(rig) / "next").exists()


def test_a_stage_without_installed_id_warns_and_stages(rig):
    """A list without installed.id (installed before this card): allowed, with a warning of no way back."""
    ok(rig, rig.install())
    (state(rig) / "installed.id").unlink()  # an install from before this card
    r = stage(rig)
    assert r.returncode == 0, r.stderr
    assert "no way back" in r.stderr
    assert (state(rig) / "next" / "SUMS").is_file()


def test_a_stage_of_the_installed_version_says_already_installed(rig):
    """Staging the version that is installed: "already installed", no next.partial, and a next that is
    there is left alone (the card's wording is ambiguous; this is the reading: do not create or touch next)."""
    ok(rig, rig.install())                       # installs the original bundle
    id_now = installed_id(rig)
    orig_bar = (rig.bundle / "bin/taos-bar").read_bytes()
    # a next holding a different version, staged earlier
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))                          # next = v2
    next_sums = (state(rig) / "next" / "SUMS").read_bytes()
    # stage the installed (original) version again
    write(rig.bundle / "bin/taos-bar", orig_bar, 0o755)
    manifest(rig.bundle)
    r = stage(rig)
    assert r.returncode == 0, r.stderr
    assert "already installed" in r.stdout
    assert not (state(rig) / "next.partial").exists()
    assert (state(rig) / "next" / "SUMS").read_bytes() == next_sums   # the next that is there is left alone
    assert installed_id(rig) == id_now


def test_a_run_from_the_staged_copy_works(rig):
    staged_copy(rig)
    r = run_from(rig, "applying")
    assert r.returncode == 0, r.stderr
    assert (rig.root / "opt/taos/shell/bin/taos-bar").is_file()


def test_sh_reads_the_whole_script_when_rotate_renames_its_own_folder(tmp_path):
    """tsk-4twa3f, rotate: the installer may lie in the folder that is renamed (a run from $STATE/applying,
    renamed to current). A rename on the same file system keeps the inode, so the running shell's open
    descriptor stays valid and it reads on to the end. Shown here for dash and for busybox sh, the two the
    card names; the real installer's run-from-a-copy tests above cover the same rename under dash."""
    import shutil
    script = ("#!/bin/sh\n"
              "set -eu\n"
              'here=$(cd "$(dirname "$0")" && pwd)\n'
              'parent=$(dirname "$here")\n'
              'sibling=$(dirname "$parent")\n'
              "echo one\n"
              'mv "$parent" "$sibling/renamed"\n'
              "echo two\n"
              "echo three\n")
    busybox = shutil.which("busybox")
    dash = shutil.which("dash")
    shells = ["/bin/sh"]
    if busybox:
        shells.append(busybox)
    if dash:
        shells.append(dash)
    for i, shell in enumerate(shells):
        run = tmp_path / ("run%d" % i)
        (run / "inner").mkdir(parents=True)
        (run / "inner" / "probe.sh").write_text(script)
        probe = str(run / "inner" / "probe.sh")
        cmd = [shell, "sh", probe] if shell == busybox else [shell, probe]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, (shell, r.stderr)
        assert r.stdout.split() == ["one", "two", "three"], (shell, r.stdout)


@pytest.mark.parametrize("missing", KIOSK_FILES)
def test_a_run_from_a_copy_without_a_kiosk_file_fails(rig, missing):
    staged_copy(rig)
    (state(rig) / "applying" / missing).unlink()
    r = run_from(rig, "applying")
    assert r.returncode != 0


# ---- a copy that is not good is refused, each alone -------------------------------------------------
def refuse_copy(rig, corrupt):
    """Stage a good copy, move it to applying, corrupt it, run from it: refused, nothing installed."""
    staged_copy(rig)
    corrupt(rig)
    before = rig.snapshot()
    r = run_from(rig, "applying")
    assert r.returncode != 0, r.stdout
    assert rig.snapshot() == before


def test_a_copy_whose_script_changed_after_staging_is_refused(rig):
    def corrupt(rig):
        p = state(rig) / "applying" / "kwin" / "install-native-session.sh"
        p.write_text(p.read_text() + "\n# changed after staging\n")
    refuse_copy(rig, corrupt)


def test_a_copy_whose_bundle_file_changed_is_refused(rig):
    def corrupt(rig):
        write(state(rig) / "applying" / "bundle" / "bin" / "taos-bar", AARCH64 + b"tampered", 0o755)
    refuse_copy(rig, corrupt)


def test_a_copy_with_an_extra_file_is_refused(rig):
    def corrupt(rig):
        write(state(rig) / "applying" / "kwin" / "extra-file", "extra\n")
    refuse_copy(rig, corrupt)


def test_a_copy_with_a_link_is_refused(rig):
    def corrupt(rig):
        (state(rig) / "applying" / "kwin" / "a-link").symlink_to("/etc/hostname")
    refuse_copy(rig, corrupt)


def test_a_copy_with_a_pipe_is_refused(rig):
    def corrupt(rig):
        os.mkfifo(state(rig) / "applying" / "kwin" / "a-pipe")
    refuse_copy(rig, corrupt)


def test_a_copy_with_a_group_writable_file_is_refused(rig):
    def corrupt(rig):
        (state(rig) / "applying" / "kwin" / "bin" / "taos-screen-set").chmod(0o775)
    refuse_copy(rig, corrupt)


def test_a_copy_with_a_foreign_owner_is_refused(rig):
    def corrupt(rig):
        # stat answers another uid for one file of the copy and the real one for the rest. The
        # foreign uid is os.getuid() + 1, never a fixed number: 1000 IS the owner on a machine
        # whose user is 1000, and then the test would not be refused (tsk-4twa3f round 2, point 8).
        target = str(state(rig) / "applying" / "kwin" / "bin" / "taos-screen-set")
        rig.stub("stat", 'for last; do :; done\n'
                         'case "$last" in "%s") echo "%d 755"; exit 0 ;; esac\n'
                         'exec /usr/bin/stat "$@"' % (target, os.getuid() + 1))
    refuse_copy(rig, corrupt)


def test_a_stage_with_too_little_space_copies_nothing(rig):
    ok(rig, rig.install())
    before = rig.snapshot()
    # the df stub answers "100 blocks free" and marks that it was asked, so the test proves the
    # space check ran BEFORE any copy: no next.partial was made either.
    rig.stub("df", 'touch "%s/df-asked"\n'
                   'echo "Filesystem 1024-blocks Used Available Capacity Mounted on"\n'
                   'echo "none 100 100 1 100%% /"\nexec /bin/df "$@"' % rig.stubs)
    r = stage(rig)
    assert r.returncode != 0, r.stdout
    assert (rig.stubs / "df-asked").exists()
    assert not (state(rig) / "next.partial").exists()
    assert rig.snapshot() == before


# ---- a copy cut in the middle leaves no next ------------------------------------------------------------
def test_a_copy_cut_in_the_middle_leaves_no_next(rig):
    ok(rig, rig.install())
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)   # a NEW version, so staging really makes a copy
    manifest(rig.bundle)
    # the cp stub records that a copy was actually attempted, then cuts the copy of the kwin folder:
    # staging is cut in its middle. Without the marker this test would pass on main too, because main
    # refuses --stage before it copies anything and so never leaves a next either.
    rig.stub("cp", 'for last; do :; done\n'
                   'echo copy-attempted >>"%s/copy-attempts"\n'
                   'case "$last" in */taos-native-session/next.partial/kwin) exit 1 ;; esac\n'
                   'exec /bin/cp "$@"' % str(rig.stubs))
    r = stage(rig)
    assert (rig.stubs / "copy-attempts").exists(), "no copy was attempted; the cut was never reached"
    assert r.returncode != 0, r.stdout
    assert not (state(rig) / "next").exists()


def test_a_copy_cut_keeps_a_next_that_was_there(rig):
    ok(rig, rig.install())
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))            # a good next, the v2 copy
    old_next = (state(rig) / "next" / "SUMS").read_bytes()
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v3", 0o755)   # a third version, staged with the cut
    manifest(rig.bundle)
    rig.stub("cp", 'for last; do :; done\n'
                   'case "$last" in */taos-native-session/next.partial/kwin) exit 1 ;; esac\n'
                   'exec /bin/cp "$@"')
    r = stage(rig)                 # a new stage whose copy is cut
    assert r.returncode != 0
    assert (state(rig) / "next" / "SUMS").read_bytes() == old_next  # the old next stays whole


# ---- install A then B: current, previous, installed.id ------------------------------------------------
def test_install_a_then_b_keeps_previous(rig):
    ok(rig, rig.install())                       # A
    id_a = installed_id(rig)
    assert copy_id(rig, "current") == id_a
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    ok(rig, rig.install())                       # B
    assert installed_id(rig) == copy_id(rig, "current")
    assert copy_id(rig, "previous") == id_a
    assert (state(rig) / "previous").is_dir()
    ok(rig, rig.install())                       # B again
    assert copy_id(rig, "previous") == id_a      # previous is still A


def test_a_failed_install_keeps_id_current_and_previous(rig):
    ok(rig, rig.install())                       # A
    id_a = copy_id(rig, "current")
    assert id_a is not None and id_a == installed_id(rig)
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    ok(rig, rig.install())                       # B
    id_b = installed_id(rig)
    assert id_b is not None and id_b != id_a
    assert copy_id(rig, "previous") == id_a
    # B fails half way: the enabled check at the end, before the transaction was committed
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v3", 0o755)
    manifest(rig.bundle)
    rig.systemctl(mobile="enabled")
    before = rig.snapshot()
    r = rig.install()
    assert r.returncode != 0
    assert rig.snapshot() == before
    assert installed_id(rig) == id_b
    assert copy_id(rig, "current") == id_b
    assert copy_id(rig, "previous") == id_a


# ---- power cuts, each point, then --recover ----------------------------------------------------------------
def kill_at(rig, point):
    """A stub that kill -9's the whole run at the named point. The cut is a real kill -9 of the
    whole run, not an exit that runs the trap. Returns the name of the tool it stubbed, so the
    caller can remove that stub again.

    The kill must come from a tool the installer calls DIRECTLY (not inside a $(...) substitution):
    inside a substitution the stub's $PPID is the substitution subshell, and killing that leaves the
    installer running. The mv/cp/grep calls below are all direct, so $PPID is the installer shell."""
    if point == "before the transaction":
        # the os-release check (a direct grep) is the first external command of the run, before any write
        rig.stub("grep", 'kill -9 $PPID\nexec /bin/grep "$@"')
        return "grep"
    elif point == "in it":
        # inside the transaction, while the version copy is being made (cp is a direct call)
        rig.stub("cp", 'for last; do :; done\n'
                       'case "$last" in */taos-native-session/incoming/kwin) kill -9 $PPID; exit 1 ;; esac\n'
                       'exec /bin/cp "$@"')
        return "cp"
    elif point == "after undo became done":
        # the commit rename (undo -> done) has landed; rotate has not run yet (mv is a direct call)
        rig.stub("mv", 'for last; do :; done\n'
                       'case "$last" in */txn/done) /bin/mv "$@"; kill -9 $PPID ;; esac\n/bin/mv "$@"')
        return "mv"
    elif point == "between the two renames of rotate":
        # the first rotate rename (current -> previous) has landed; the second has not
        rig.stub("mv", 'for last; do :; done\n'
                       'case "$last" in */taos-native-session/previous) /bin/mv "$@"; kill -9 $PPID ;; esac\n'
                       '/bin/mv "$@"')
        return "mv"
    elif point == "after the last rename":
        # the last rotate rename (incoming -> current) has landed
        rig.stub("mv", 'for last; do :; done\n'
                       'case "$last" in */taos-native-session/current) /bin/mv "$@"; kill -9 $PPID ;; esac\n'
                       '/bin/mv "$@"')
        return "mv"
    raise AssertionError(point)


@pytest.mark.parametrize("point", ["before the transaction", "in it", "after undo became done",
                                   "between the two renames of rotate", "after the last rename"])
def test_a_power_cut_is_finished_by_recover(rig, point):
    """A real kill -9 of the whole run at each point; --recover puts files, installed.id and current in
    agreement, and a second --recover changes nothing."""
    used_phone(rig)
    ok(rig, rig.install())                       # A, so there is something to recover toward
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    stubbed = kill_at(rig, point)
    assert rig.install().returncode == -9
    # remove the kill stub and put the normal ones back, so --recover runs unstubbed
    (rig.stubs / stubbed).unlink()
    rig.systemctl()
    r = rig.run("--recover")
    assert r.returncode == 0, r.stderr
    assert (state(rig) / "installed.id").is_file()
    assert copy_id(rig, "current") == installed_id(rig)  # files, id and current agree
    after = rig.snapshot()
    assert rig.run("--recover").returncode == 0
    assert rig.snapshot() == after               # a second --recover changes nothing


def test_recover_refuses_while_the_session_runs(rig):
    ok(rig, rig.install())
    rig.systemctl(active="active")
    before = rig.snapshot()
    r = rig.run("--recover")
    assert r.returncode != 0 and "native session is running" in r.stderr
    assert rig.snapshot() == before


def test_a_stage_with_an_open_journal_refuses_and_leaves_it(rig):
    ok(rig, rig.install())
    txn = state(rig) / "txn"
    txn.mkdir()
    write(txn / "undo", "gone\t/etc/x\t.\n")
    before = rig.snapshot()
    r = stage(rig)
    assert r.returncode != 0, r.stdout
    # the refusal names the journal and points at --recover; main's usage line says neither
    assert "--recover" in r.stderr and "journal" in r.stderr.lower()
    assert (state(rig) / "txn" / "undo").read_text() == "gone\t/etc/x\t.\n"  # the journal is unchanged
    assert rig.snapshot() == before


def test_a_first_install_that_fails_leaves_no_state(rig):
    used_phone(rig)
    pristine = rig.snapshot()
    rig.systemctl(reload="kill -9 $PPID")
    assert rig.install().returncode == -9
    rig.systemctl()
    # the killed run is undone by the next, which then fails too; nothing of $STATE is left behind
    rig.systemctl(mobile="enabled")
    assert rig.install().returncode != 0
    assert not (rig.root / STATE).exists()
    assert rig.snapshot() == pristine


def test_a_first_install_killed_then_recovered_leaves_the_phone_before(rig):
    used_phone(rig)
    pristine = rig.snapshot()
    rig.systemctl(reload="kill -9 $PPID")
    assert rig.install().returncode == -9
    rig.systemctl()
    ok(rig, rig.run("--recover"))
    assert rig.snapshot() == pristine


# ---- a plain install clears applying, next and trial; a run from applying does not -----------------------
def test_a_plain_install_removes_applying_next_and_trial(rig):
    ok(rig, rig.install())
    write(state(rig) / "trial", "trial\n")
    (state(rig) / "applying").mkdir()
    write(state(rig) / "applying" / "kept", "x\n")
    ok(rig, stage(rig))
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    ok(rig, rig.install())
    assert not (state(rig) / "applying").exists()
    assert not (state(rig) / "next").exists()
    assert not (state(rig) / "trial").exists()


def test_a_run_from_applying_leaves_next_and_trial(rig):
    staged_copy(rig)
    write(state(rig) / "trial", "trial\n")
    ok(rig, run_from(rig, "applying"))
    assert (state(rig) / "next").is_dir()
    assert (state(rig) / "trial").is_file()


# ---- a leftover incoming of another version --------------------------------------------------------------
def test_a_leftover_incoming_of_another_version_is_not_current(rig):
    ok(rig, rig.install())                       # A
    # an incoming of another version, left over, with one extra file
    inc = state(rig) / "incoming"
    shutil.copytree(state(rig) / "current", inc)
    write(inc / "kwin" / "extra", "extra\n")
    # the leftover has a SUMS of its own but is NOT the installed version; a later plain install
    # makes a fresh copy in incoming (removing the leftover first), so the extra file cannot end up
    # in current.
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    ok(rig, rig.install())
    names = [p.name for p in (state(rig) / "current" / "kwin").rglob("*") if p.is_file()]
    assert "extra" not in names


# ---- a held lock, and an uninstall killed in forget ------------------------------------------------------
def test_a_held_lock_ends_with_75_in_every_mode(rig):
    import fcntl
    ok(rig, rig.install())
    # the installer locks $ROOT/etc with `exec 9<"$ROOT/etc"` + flock; hold the same lock from here so a
    # second run sees it busy. A directory is opened read-only to get a lockable fd.
    lock = rig.root / "etc"
    fd = os.open(str(lock), os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        for args in (["--bundle", str(rig.bundle)], ["--stage", "--bundle", str(rig.bundle)], ["--recover"]):
            before = rig.snapshot()
            r = rig.run(*args)
            assert r.returncode == 75, (args, r.returncode, r.stderr)
            assert "another install or uninstall is running" in r.stderr
            assert rig.snapshot() == before
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_an_uninstall_killed_in_forget_is_finished_by_the_next(rig):
    before_all = rig.snapshot()          # the phone before the first install
    ok(rig, rig.install())
    ok(rig, stage(rig))
    rig.stub("rm", 'case "$*" in */taos-native-session/current*) kill -9 $PPID; exit 0 ;; esac\nexec /bin/rm "$@"')
    rig.run("--uninstall")               # killed in forget, before the folders are all gone
    (rig.stubs / "rm").unlink()
    ok(rig, rig.run("--uninstall"))      # the next one finishes it
    for name in ("current", "next", "applying", "previous", "refused", "next.partial", "incoming"):
        assert not (state(rig) / name).exists(), name
    assert not (state(rig) / "installed.id").exists()
    assert not (state(rig) / "installed.list.removing").exists()
    assert rig.snapshot() == before_all  # the phone is the phone before it, nothing of the session left


def test_uninstall_after_stage_and_two_installs_leaves_the_phone_before(rig):
    used_phone(rig)
    pristine = rig.snapshot()
    ok(rig, rig.install())                       # A
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    ok(rig, rig.install())                       # B
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v3", 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))
    ok(rig, rig.run("--uninstall"))
    assert rig.snapshot() == pristine


# ---- tsk-4twa3f round 2: the review of 9fa3acde (msg 17752). Red first for 1 to 6 --------------------------------
def extract_function(name):
    """The shell source of a top-level function, between its `name() {` and the closing `}`."""
    text = SCRIPT.read_text()
    start = text.index("\n%s() {" % name)
    end = text.index("\n}", start) + 2
    return text[start:end]


def test_a_run_from_applying_is_recognised_with_root_empty(tmp_path):
    """Point 1. On the phone ROOT is empty, so the boot step runs from the real $STATE/applying/kwin.
    The decision is $HERE equal to $ROOT$STATE/applying/kwin, with --root or WITHOUT it. At 9fa3acde the
    condition `if [ -n "$ROOT" ]` meant a run with ROOT empty was never recognised and the boot step got
    the usage line and exit 2, always. The decision is a small function so this runs exactly that part."""
    src = extract_function("from_copy")
    # ROOT empty (the phone): HERE is the real applying folder -> recognised
    probe = tmp_path / "empty-root.sh"
    probe.write_text(
        "STATE=/var/lib/taos-native-session\n"
        + src + "\n"
        'HERE=/var/lib/taos-native-session/applying/kwin\n'
        'ROOT=\n'
        'if from_copy; then echo RECOGNISED; else echo MISSED; fi\n'
    )
    r = subprocess.run(["sh", str(probe)], capture_output=True, text=True, timeout=30)
    assert "RECOGNISED" in r.stdout, "ROOT empty: a run from applying/kwin must be recognised"
    # ROOT given (the tests): the same folder -> also recognised
    probe2 = tmp_path / "root-given.sh"
    probe2.write_text(
        "STATE=/var/lib/taos-native-session\n"
        + src + "\n"
        'HERE=/mnt/root/var/lib/taos-native-session/applying/kwin\n'
        'ROOT=/mnt/root\n'
        'if from_copy; then echo RECOGNISED; else echo MISSED; fi\n'
    )
    r2 = subprocess.run(["sh", str(probe2)], capture_output=True, text=True, timeout=30)
    assert "RECOGNISED" in r2.stdout, "with --root: a run from applying/kwin must be recognised"
    # a folder that is NOT applying/kwin -> not recognised
    probe3 = tmp_path / "other.sh"
    probe3.write_text(
        "STATE=/var/lib/taos-native-session\n"
        + src + "\n"
        'HERE=/var/lib/taos-native-session/current/kwin\n'
        'ROOT=\n'
        'if from_copy; then echo RECOGNISED; else echo MISSED; fi\n'
    )
    r3 = subprocess.run(["sh", str(probe3)], capture_output=True, text=True, timeout=30)
    assert "MISSED" in r3.stdout, "a run from another folder is not a run from applying"


def test_a_committed_version_is_promoted_by_a_plain_install(rig):
    """Point 2. A installed, B killed right after its commit (installed.id is B and B's copy sits in incoming),
    then a plain install of C: rotate now belongs at the END of the FUNCTION recover, so the committed B is
    promoted here and previous becomes B. At 9fa3acde rotate ran only in the --recover mode, so previous stayed
    A and B's copy was deleted."""
    ok(rig, rig.install())                                   # A
    id_a = installed_id(rig)
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    # B is killed right after its commit: the commit rename (undo -> done) has landed, rotate has not run.
    # installed.id is now B and B's copy sits in incoming (the folder a plain install installs from).
    rig.stub("mv", 'for last; do :; done\n'
                   'case "$last" in */txn/done) /bin/mv "$@"; kill -9 $PPID ;; esac\n/bin/mv "$@"')
    assert rig.install().returncode == -9
    (rig.stubs / "mv").unlink()
    rig.systemctl()
    id_b = installed_id(rig)
    assert id_b != id_a and id_b == copy_id(rig, "incoming")  # installed.id is B, B's copy is incoming
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v3", 0o755)
    manifest(rig.bundle)
    ok(rig, rig.install())                                   # C, a plain install
    # the committed B must have been promoted: previous is B, not A
    assert copy_id(rig, "previous") == id_b, "previous must be the committed B, not A"


def test_a_run_from_applying_whose_folder_was_rotated_exits_1(rig):
    """Point 2. After recover rotates, a run from applying may find its folder gone. One clear line, exit 1,
    nothing changed. The guard is `FROM_COPY=1 and $ROOT$STATE/applying is gone`. Build the state where the
    recover inside the run rotates the applying away (installed.id equals the applying's id, so rotate promotes
    it and removes the folder), then run the script from the applying copy and check the guard fires."""
    ok(rig, rig.install())                                   # A
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))
    shutil.copytree(state(rig) / "next", state(rig) / "applying")
    id_b = copy_id(rig, "applying")
    # make the applying the committed version, so the recover's rotate promotes it and the folder is gone
    (state(rig) / "installed.id").write_text(id_b + "\n")
    script = state(rig) / "applying" / "kwin" / "install-native-session.sh"
    assert script.is_file()
    before = rig.snapshot()
    # run the script from the applying copy's own kwin, the way the boot step would (no --bundle)
    env = {**os.environ, "PATH": "%s:%s" % (rig.stubs, os.environ["PATH"])}
    r = subprocess.run(["sh", str(script), "--root", str(rig.root)], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 1, "a run from a rotated-away applying exits 1"
    assert "no longer there" in r.stderr, "one clear line on stderr"
    # nothing outside the rotation changed
    assert not (state(rig) / "applying").exists(), "the applying folder was rotated away"



def test_a_stale_incoming_of_another_version_is_not_installed(rig):
    """Point 3. rotate takes incoming only when its ID equals installed.id. A stale incoming (an earlier rotate
    that failed) of ANOTHER version, then a run from applying with B: at 9fa3acde the stale incoming was taken,
    applying, next and trial deleted and the OLD version became current while installed.id says B. The stale
    incoming must be removed and the run goes on with applying, so B becomes current."""
    ok(rig, rig.install())                                   # A
    id_a = installed_id(rig)
    # stage B and move next -> applying (applying has B's id)
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))
    shutil.copytree(state(rig) / "next", state(rig) / "applying")
    id_b = copy_id(rig, "applying")
    assert id_b != id_a
    # B was committed: installed.id is B
    (state(rig) / "installed.id").write_text(id_b + "\n")
    # a stale incoming of ANOTHER version (a copy of A): its id is not installed.id
    stale = state(rig) / "incoming"
    shutil.copytree(state(rig) / "current", stale)           # current is A
    assert copy_id(rig, "incoming") == id_a and copy_id(rig, "incoming") != id_b
    # run from applying (the boot step), no --bundle
    script = state(rig) / "applying" / "kwin" / "install-native-session.sh"
    env = {**os.environ, "PATH": "%s:%s" % (rig.stubs, os.environ["PATH"])}
    r = subprocess.run(["sh", str(script), "--root", str(rig.root)], env=env,
                       capture_output=True, text=True, timeout=60)
    # The run from applying installs B (applying), not the stale incoming of A. (On head the recover inside the
    # run rotates the applying into place, so the run-from-applying guard then reports the folder gone and exits
    # 1; the version installed is B either way. At 9fa3acde the stale incoming was taken and A became current
    # while installed.id says B: that is the defect point 3 fixes.)
    assert copy_id(rig, "current") == id_b, "the run from applying installs B, not the stale incoming"
    assert installed_id(rig) == id_b




def test_two_missing_ids_are_not_equal(rig):
    """Point 4. Two missing IDs are not equal. No installed.id and an applying without SUMS: at 9fa3acde
    --recover took the applying (two missing ids compared equal) and ended with exit 1 without a word. An empty
    id never equals anything, so --recover says there is nothing to do and exits 0."""
    # no install: no installed.id. An applying folder WITHOUT a SUMS file (no id).
    (state(rig) / "applying").mkdir(parents=True)
    (state(rig) / "applying" / "kwin").mkdir()
    assert not (state(rig) / "installed.id").exists()
    assert not (state(rig) / "applying" / "SUMS").exists()
    r = rig.run("--recover")
    assert r.returncode == 0, "two missing ids are not equal; --recover must not take the applying"
    assert "nothing to do" in r.stdout or "nothing was changed" in r.stdout, "one clear line, not a silent exit 1"
    assert (state(rig) / "applying").exists(), "the applying without an id was not taken"



def test_a_failed_removal_in_rotate_is_a_warning_and_the_install_stands(rig):
    """Point 5. A failure in rotate must be a warning and the install stands (exit 0). At 9fa3acde a failing rm
    of next or previous ended the script with 1 through set -e, and a failing rename said nothing. Test each rm
    with a stub that fails."""
    ok(rig, rig.install())                                   # A
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))
    shutil.copytree(state(rig) / "next", state(rig) / "applying")
    # make the rm of next fail: rotate removes applying, next, trial in that order; next is the second
    rig.stub("rm", 'case "$*" in */taos-native-session/next*) exit 1 ;; esac\nexec /bin/rm "$@"')
    r = rig.install()
    assert r.returncode == 0, "a failed removal in rotate is a warning; the install stands"
    assert "rotate could not finish" in (r.stderr + r.stdout), "the one warning must be printed"


def test_a_failed_rename_in_rotate_is_a_warning_and_the_install_stands(rig):
    """Point 5. A failing rename current -> previous in rotate must warn and the install stands, not die
    silently through set -e."""
    ok(rig, rig.install())                                   # A, current exists
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))
    shutil.copytree(state(rig) / "next", state(rig) / "applying")
    # make the mv of current -> previous fail
    rig.stub("mv", 'for last; do :; done\ncase "$last" in */taos-native-session/previous) exit 1 ;; esac\n'
                   '/bin/mv "$@"')
    r = rig.install()
    assert r.returncode == 0, "a failed rename in rotate is a warning; the install stands"
    assert "rotate could not finish" in (r.stderr + r.stdout), "the one warning must be printed"


@pytest.mark.parametrize("cut", ["applying", "next", "trial"])
def test_a_kill_after_each_of_the_three_removals_is_finished_by_recover(rig, cut):
    """Point 6. A kill -9 after EACH of the three removals (applying, next, trial, in that order) then
    --recover: never applying without trial, at the end all three gone. At 9fa3acde no such test existed
    though the PR text claimed it; it is added here."""
    ok(rig, rig.install())                                   # A installed
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))                                       # B staged into next
    shutil.copytree(state(rig) / "next", state(rig) / "applying")
    # A plain install of B: rotate takes incoming and removes applying, next, trial in that order.
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v3", 0o755)
    manifest(rig.bundle)
    # kill -9 the run right after the named removal lands. rotate calls rm directly, so an rm stub that
    # removes the named folder and then kills its parent ends the install at exactly that point.
    rig.stub("rm", 'for last; do :; done\n'
                   'case "$last" in */taos-native-session/%s) /bin/rm -rf "$@"; kill -9 $PPID ;; esac\n'
                   '/bin/rm -rf "$@"' % cut)
    assert rig.install().returncode == -9
    (rig.stubs / "rm").unlink()
    rig.systemctl()
    r = rig.run("--recover")
    assert r.returncode == 0, r.stderr
    # never applying without trial; at the end all three gone
    applying = (state(rig) / "applying").exists()
    trial = (state(rig) / "trial").exists()
    assert not (applying and not trial), "never applying without trial"
    assert not applying, "after --recover the applying removal is done"
    assert not (state(rig) / "next").exists(), "after --recover the next removal is done"
    assert not trial, "after --recover the trial removal is done"


# ==================== tsk-4twa3f round 3 (card taosmd-626 msg 17813, six points) ====================
def _install_a(rig):
    ok(rig, rig.install())                       # A installed


def _stage_b(rig):
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))                          # B staged into next


def _copy_current_as_incoming(rig):
    """A leftover incoming holding the INSTALLED version (A): a plain install whose rotate failed."""
    incoming = state(rig) / "incoming"
    shutil.copytree(state(rig) / "current", incoming)
    assert copy_id(rig, "incoming") == installed_id(rig)


# ---- point 1: a waiting update is not lost ---------------------------------------------------------------

def test_a_stage_with_a_leftover_incoming_of_the_installed_version_rotates_it_first(rig):
    """Point 1. A plain install of A whose rotate failed leaves `incoming` with A's id = installed.id.
    Later B is staged into `next`. At the next start rotate sees a good plain install and removes applying,
    next and trial: B is gone without a word. --stage must call rotate first (it only moves folders under
    $STATE, so it is allowed while the session runs) so the leftover incoming is promoted before B is staged."""
    _install_a(rig)
    _copy_current_as_incoming(rig)               # leftover incoming of A (== installed.id)
    _stage_b(rig)                                # B staged into next
    # the stage itself promoted the leftover: incoming is gone, current is A still, next holds B
    assert not (state(rig) / "incoming").exists(), "the stage must clear a leftover incoming first"
    assert (state(rig) / "next").is_dir(), "B stays staged in next"


def test_a_stage_with_a_leftover_incoming_run_from_applying_installs_b(rig):
    """Point 1 (owner's scenario, leg 1). A installed, a copy of current as incoming, B staged into next, next
    renamed to applying, then the installer is RUN FROM the applying copy (the boot step): B is installed and
    current, not dropped. The stage cleared the leftover incoming first, so the run's rotate does not remove
    applying/next over a good plain install."""
    _install_a(rig)
    _copy_current_as_incoming(rig)
    _stage_b(rig)
    assert not (state(rig) / "incoming").exists(), "the stage cleared the leftover incoming"
    shutil.move(state(rig) / "next", state(rig) / "applying")
    id_b = copy_id(rig, "applying")
    assert id_b != installed_id(rig)
    # run from the applying copy (the boot step), no --bundle
    r = run_from(rig, "applying")
    assert r.returncode == 0, r.stderr
    assert installed_id(rig) == id_b, "B was committed"
    assert copy_id(rig, "current") == id_b, "B is installed and current"


def test_a_stage_with_a_leftover_incoming_then_recover_keeps_next(rig):
    """Point 1 (owner's scenario, leg 2). The same setup, but --recover runs BETWEEN the stage and the start
    (next is NOT moved to applying): next still holds B. --recover's rotate must not eat the staged update."""
    _install_a(rig)
    _copy_current_as_incoming(rig)
    _stage_b(rig)
    assert not (state(rig) / "incoming").exists(), "the stage cleared the leftover incoming"
    id_b = copy_id(rig, "next")
    next_sums = (state(rig) / "next" / "SUMS").read_bytes()
    ok(rig, rig.run("--recover"))
    assert (state(rig) / "next").is_dir(), "next still holds B after --recover"
    assert (state(rig) / "next" / "SUMS").read_bytes() == next_sums, "next is unchanged"
    assert copy_id(rig, "next") == id_b, "next is still the staged B"


def test_a_stage_refuses_when_rotate_cannot_remove_the_leftover_incoming(rig):
    """Point 1. rotate cannot remove the leftover incoming (rm stub fails on it): --stage refuses with one
    line, exit 1, and `next` is unchanged."""
    _install_a(rig)
    _stage_b(rig)                                # B staged into next (no leftover yet)
    assert (state(rig) / "next").is_dir()
    next_sums = (state(rig) / "next" / "SUMS").read_bytes()
    # a leftover incoming of ANOTHER version (B's copy) appears; its id is not installed.id (A), and the rm of
    # it will fail
    stale = state(rig) / "incoming"
    shutil.copytree(state(rig) / "next", stale)
    assert copy_id(rig, "incoming") != installed_id(rig), "the leftover is a different version"
    rig.stub("rm", 'case "$*" in */taos-native-session/incoming*) exit 1 ;; esac\nexec /bin/rm "$@"')
    r = stage(rig)
    assert r.returncode == 1, "the stage refuses when the leftover incoming cannot be removed"
    assert "an earlier install is not finished, run --recover first" in r.stderr, r.stderr
    assert not (state(rig) / "next.partial").exists(), "nothing was written to next.partial"
    assert (state(rig) / "next").is_dir() and (state(rig) / "next" / "SUMS").read_bytes() == next_sums, (
        "next unchanged")


def test_a_stage_control_older_applying_and_next_still_go(rig):
    """Point 1 control (kept). applying and next that are OLDER than a plain install still go: the plain
    install of B (rotate takes incoming) removes applying and next even though they hold an older version."""
    _install_a(rig)
    _stage_b(rig)
    shutil.move(state(rig) / "next", state(rig) / "applying")
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v3", 0o755)
    manifest(rig.bundle)
    ok(rig, rig.install())                       # plain install of C; rotate takes incoming, clears applying+next
    assert not (state(rig) / "applying").exists()
    assert not (state(rig) / "next").exists()


# ---- point 2: ROTATED is set only after the last successful step ------------------------------------------

def test_recover_says_rotated_only_when_rotate_succeeded(rig):
    """Point 2. --recover says "rotated the committed version into place" only when rotate actually finished.
    When rotate fails (rm stub on current), the line must not claim a rotation."""
    _install_a(rig)
    _copy_current_as_incoming(rig)
    # rotate takes incoming (== installed.id): src=incoming. It removes applying (absent), next (absent),
    # trial (absent); current has the SAME id, so the last step removes the src folder (incoming) and that
    # rm must fail -> warn and stop, so nothing is promoted and the line must not claim a rotation.
    rig.stub("rm", 'for last; do :; done\ncase "$last" in */taos-native-session/incoming) exit 1 ;; esac\n'
                   'exec /bin/rm "$@"')
    r = rig.run("--recover")
    assert r.returncode == 0, r.stderr
    out = r.stdout + r.stderr
    assert "rotated the committed version into place" not in out, (
        "a failed rotate must not be reported as a rotation")
    assert "rotate could not finish" in out, "the warning is printed"


def test_recover_says_only_a_leftover_incoming_was_removed(rig):
    """Point 2. When rotate removed ONLY a leftover incoming (no promotion), --recover says that instead of
    "rotated the committed version into place"."""
    _install_a(rig)
    # a leftover incoming of ANOTHER version (not installed.id): rotate removes it, promotes nothing
    stale = state(rig) / "incoming"
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"other", 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))                          # stages "other" into next
    shutil.copytree(state(rig) / "next", stale)  # stale incoming holds "other", id != installed.id
    (rig.stubs / "rm").unlink() if (rig.stubs / "rm").exists() else None
    r = rig.run("--recover")
    assert r.returncode == 0, r.stderr
    out = r.stdout + r.stderr
    assert "removed a leftover" in out or "leftover" in out, out
    assert "rotated the committed version into place" not in out, out
    assert not (state(rig) / "incoming").exists()


# ---- point 3: a stale incoming of another version is removed before applying is taken ----------------------

def test_recover_removes_a_stale_incoming_of_another_version_then_applies_b(rig):
    """Point 3. With a matching applying, a stale incoming of another version stays at fa590ede because it
    is removed only when src is empty. Remove it first, then go on with applying; after --recover current is B
    and incoming is gone."""
    _install_a(rig)
    id_a = installed_id(rig)
    _stage_b(rig)
    shutil.copytree(state(rig) / "next", state(rig) / "applying")
    id_b = copy_id(rig, "applying")
    assert id_b != id_a
    (state(rig) / "installed.id").write_text(id_b + "\n")
    # stale incoming of A (a different version)
    shutil.copytree(state(rig) / "current", state(rig) / "incoming")
    assert copy_id(rig, "incoming") == id_a
    ok(rig, rig.run("--recover"))
    assert not (state(rig) / "incoming").exists(), "the stale incoming is removed"
    assert copy_id(rig, "current") == id_b, "B becomes current"


# ---- point 4: the three-removal test writes trial and checks right after the kill --------------------------

def test_the_three_removals_write_trial_and_check_before_recover(rig, cut=None):
    """Point 4. The kill-after-each-removal test never wrote a trial, so "never applying without trial"
    could not fail. Write trial with the id of applying, and check the state right after the kill as well as
    after --recover."""
    for c in ("applying", "next", "trial"):
        _one_cut(rig, c)


def _one_cut(rig, cut):
    ok(rig, rig.install())                                   # A installed
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))                                       # B staged into next
    shutil.copytree(state(rig) / "next", state(rig) / "applying")
    # trial holds the id of applying (B), so "never applying without trial" can actually fail
    applying_sums = (state(rig) / "applying" / "SUMS")
    assert applying_sums.is_file(), "the applying copy must carry its SUMS"
    write(state(rig) / "trial", applying_sums.read_text().strip() + "\n")
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v3", 0o755)
    manifest(rig.bundle)
    rig.stub("rm", 'for last; do :; done\n'
                   'case "$last" in */taos-native-session/%s) /bin/rm -rf "$@"; kill -9 $PPID ;; esac\n'
                   '/bin/rm -rf "$@"' % cut)
    assert rig.install().returncode == -9
    (rig.stubs / "rm").unlink()
    rig.systemctl()
    # state right after the kill, BEFORE --recover: never applying without trial
    applying = (state(rig) / "applying").exists()
    trial = (state(rig) / "trial").exists()
    assert not (applying and not trial), "never applying without trial, right after the kill"
    r = rig.run("--recover")
    assert r.returncode == 0, r.stderr
    assert not (state(rig) / "applying").exists()
    assert not (state(rig) / "next").exists()
    assert not (state(rig) / "trial").exists()


# ---- point 5: parametrized over each rm and each mv --------------------------------------------------------


@pytest.mark.parametrize("target", ["applying", "next", "trial", "previous"])
def test_each_removal_in_rotate_fails_as_a_warning(rig, target):
    """Point 5. A failing rm of each of applying, next, trial and previous in rotate is one warning and the
    install stands (exit 0)."""
    _install_a(rig)
    _stage_b(rig)
    shutil.copytree(state(rig) / "next", state(rig) / "applying")
    write(state(rig) / "trial", "trial\n")
    write(state(rig) / "previous", "old\n")
    rig.stub("rm", 'for last; do :; done\ncase "$last" in */taos-native-session/%s) exit 1 ;; esac\n'
                   '/bin/rm -rf "$@"' % target)
    r = rig.install()
    assert r.returncode == 0, "a failed removal in rotate is a warning; the install stands"
    assert "rotate could not finish" in (r.stderr + r.stdout) or "could not remove" in (r.stderr + r.stdout), (
        "the warning must be printed")


@pytest.mark.parametrize("dest", ["previous", "current"])
def test_each_rename_in_rotate_fails_as_a_warning(rig, dest):
    """Point 5. A failing mv to previous or to current in rotate is one warning and the install stands."""
    _install_a(rig)
    _stage_b(rig)
    shutil.copytree(state(rig) / "next", state(rig) / "applying")
    write(state(rig) / "trial", "trial\n")
    rig.stub("mv", 'for last; do :; done\ncase "$last" in */taos-native-session/%s) exit 1 ;; esac\n'
                   '/bin/mv "$@"' % dest)
    r = rig.install()
    assert r.returncode == 0, "a failed rename in rotate is a warning; the install stands"
    assert "rotate could not finish" in (r.stderr + r.stdout), "the warning must be printed"


# ---- point 6: CHANGED is removed (no behaviour test; the script must not set an unread variable) ----------

def test_the_script_no_longer_sets_the_unread_changed_variable():
    """Point 6. CHANGED is set and never read; it is removed. (A text check pins that the unread variable is
    gone; the behaviour is unchanged.)"""
    script = Path(SCRIPT).read_text()
    assert "CHANGED" not in script, "the unread CHANGED variable must be removed"


# ---- 17916 (found by taOS-dev in #116, wording only): --recover must tell the truth in two more cases --------

def test_recover_says_both_when_a_stale_incoming_was_removed_and_applying_promoted(rig):
    """17916 a. A stale incoming of another version removed AND applying promoted (its id is installed.id):
    --recover must say BOTH. At c88aeedc it said only "removed a leftover incoming; nothing else was changed",
    which is not true: the committed version was promoted into place."""
    _install_a(rig)
    _stage_b(rig)
    # a matching applying of B, and installed.id = B: the state after a commit whose rotate did not finish
    shutil.copytree(state(rig) / "next", state(rig) / "applying")
    write(state(rig) / "installed.id", copy_id(rig, "applying") + "\n")
    id_b = copy_id(rig, "applying")
    # a stale incoming of ANOTHER version beside it
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"other", 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))
    shutil.copytree(state(rig) / "next", state(rig) / "incoming")
    r = rig.run("--recover")
    assert r.returncode == 0, r.stderr
    out = r.stdout + r.stderr
    assert "removed a leftover incoming" in out, out
    assert "nothing else was changed" not in out, ("the applying was promoted; the line must not say "
                                                   "nothing else was changed")
    assert "rotated the committed version into place" in out, out
    assert not (state(rig) / "incoming").exists()
    assert copy_id(rig, "current") == id_b, "B was promoted into place"


def test_recover_says_a_leftover_was_removed_when_the_rotation_is_not_finished(rig):
    """17916 b. A leftover incoming removed, then the promotion fails: --recover must say that the leftover was
    removed and the rotation is not finished. At c88aeedc the warning was followed by "nothing to do; nothing
    was changed", which is not true: a leftover WAS removed."""
    _install_a(rig)
    _stage_b(rig)
    shutil.copytree(state(rig) / "next", state(rig) / "applying")
    write(state(rig) / "installed.id", copy_id(rig, "applying") + "\n")
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"other", 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))
    shutil.copytree(state(rig) / "next", state(rig) / "incoming")
    # the promotion rename (applying -> current) fails
    rig.stub("mv", 'for last; do :; done\ncase "$last" in */taos-native-session/current) exit 1 ;; esac\n'
                   '/bin/mv "$@"')
    r = rig.run("--recover")
    assert r.returncode == 0, "a failed rotation is a warning; the install stands"
    out = r.stdout + r.stderr
    assert "removed a leftover incoming" in out, ("the leftover was removed; the line must say so, "
                                                  "got: " + out)
    assert "nothing to do" not in out and "nothing was changed" not in out, (
        "a leftover WAS removed; the line must not say nothing was changed")
    assert "not finished" in out, "the rotation is not finished; the line must say so"
    assert not (state(rig) / "incoming").exists()
