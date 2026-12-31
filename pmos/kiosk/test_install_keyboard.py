"""tsk-2wzrkw (S3): install-keyboard.sh follows the S1 rename to taos-kiosk-settings.

S1 renamed the theme/keyboard tool in taOS's session/ folder from `taos-session` to
`taos-kiosk-settings`. The handset installer must take the NEW name, install it, and use it
for `keyboard on` and `resolve-theme`; a checkout that still has only the old name is refused
before anything is changed. An old /usr/local/bin/taos-session left over from a previous
install is removed, but ONLY when it is a regular file (not a link) whose second line is the
old tool's marker; the sign-in client or a link under that name is never touched.

Everything runs under a temp root (TAOS_ROOT); apk, systemctl and the session tool are stubs
on PATH, so nothing touches this machine and nothing goes into the real /usr/local.

Run: python3 -m pytest -q pmos/kiosk/test_install_keyboard.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

KIOSK = Path(__file__).resolve().parent
INSTALL = KIOSK / "install-keyboard.sh"
CONF = KIOSK / "etc" / "sway-kiosk.conf"

# The old tool's second line, the marker the removal predicate keys on (verified on taOS native
# session/bin/taos-session: "# taos-session -- per-device session settings: the theme and the
# system keyboard."). The new taos-kiosk-settings carries a parallel line but a different first
# word, so it never matches this predicate.
OLD_MARKER = "# taos-session -- per-device session settings: the theme and the system keyboard."


def write(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


class Rig:
    """A fake taOS checkout + a temp root, with apk/systemctl/the tool stubbed on PATH."""

    def __init__(self, tmp_path: Path):
        self.root = tmp_path / "root"
        self.checkout = tmp_path / "taos" / "session"
        self.stubs = tmp_path / "stubs"
        self.tool_log = tmp_path / "tool.log"
        for d in ("usr/local/bin", "etc/taos", "usr/share/taos", "var/lib/taos", "usr/bin"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        # Stubs: apk is a no-op that "installs" squeekboard; systemctl is a no-op; id reports root
        # so the installer's root check passes under the test's unprivileged uid.
        write(self.stubs / "apk", "#!/bin/sh\n# fake apk: pretend to install\nexit 0\n", 0o755)
        write(self.stubs / "systemctl", "#!/bin/sh\nexit 0\n", 0o755)
        write(self.stubs / "id", "#!/bin/sh\necho 0\n", 0o755)
        # /usr/bin/squeekboard must exist after "apk add"; the stub apk does not create it, so the
        # installer's post-check would fail. Provide it as a stub the installer can find.
        write(self.root / "usr/bin/squeekboard", "#!/bin/sh\nexit 0\n", 0o755)
        # The session tool stub in the CHECKOUT records every invocation, so the copy the installer
        # puts in /usr/local/bin and then calls also records. The test asserts which tool ran.
        write(self.stubs / "taos-kiosk-settings",
              "#!/bin/sh\necho \"taos-kiosk-settings $*\" >> \"%s\"\nexit 0\n" % self.tool_log, 0o755)

    def stage_checkout(self, *, new_tool: bool = True, keyboard: bool = True, theme: bool = True):
        """Lay out a taOS session/ checkout. new_tool=True puts taos-kiosk-settings (the new name)."""
        bin_ = self.checkout / "bin"
        if new_tool:
            # The checkout's tool records its own invocations to tool_log, so the installed copy
            # (which the installer runs) records too. `keyboard on` also writes the drop-in the
            # installer then checks for, mimicking the real tool's side effect.
            write(bin_ / "taos-kiosk-settings",
                  "#!/bin/sh\n"
                  "echo \"taos-kiosk-settings $*\" >> \"%s\"\n"
                  "case \"$*\" in *\"keyboard on\") mkdir -p \"%s/etc/taos/sway.d\"; "
                  "echo '# keyboard' > \"%s/etc/taos/sway.d/50-keyboard.conf\" ;; esac\n"
                  "exit 0\n" % (self.tool_log, self.root, self.root), 0o755)
        else:
            # An OLD checkout: only the old name, no taos-kiosk-settings.
            write(bin_ / "taos-session",
                  "#!/bin/sh\n%s\nexit 0\n" % OLD_MARKER, 0o755)
        if keyboard:
            write(bin_ / "taos-kiosk-keyboard",
                  "#!/bin/sh\n# taos-kiosk-keyboard\nexit 0\n", 0o755)
        if theme:
            write(self.checkout / "themes/taos-default/theme.json", "{}\n")

    def run(self):
        env = {
            **os.environ,
            "PATH": "%s:%s" % (self.stubs, os.environ["PATH"]),
            "TAOS_ROOT": str(self.root),
            "TAOS_SESSION_SRC": str(self.checkout),
        }
        return subprocess.run(["sh", str(INSTALL)], env=env, capture_output=True, text=True, timeout=60)


# --- the installer itself: it must follow the rename -------------------------------


def test_installer_parses(tmp_path):
    # Control: the script is valid sh and no longer calls the old tool name in code.
    assert subprocess.run(["sh", "-n", str(INSTALL)]).returncode == 0
    code = "\n".join(l for l in INSTALL.read_text().splitlines() if not l.lstrip().startswith("#"))
    # The new tool is invoked for both subcommands (the path is quoted, so match the tool name +
    # subcommand, not a bare "tool subcommand" string).
    assert "taos-kiosk-settings\" keyboard on" in code
    assert "taos-kiosk-settings\" resolve-theme" in code
    # The old keyboard-tool invocation is gone from code (taos-session-mode etc. may remain).
    assert "taos-session\" keyboard on" not in code
    assert "taos-session\" resolve-theme" not in code


def test_fresh_install(tmp_path):
    rig = Rig(tmp_path)
    rig.stage_checkout(new_tool=True)
    r = rig.run()
    assert r.returncode == 0, r.stderr
    # The new tool and the wrapper are installed under the temp root's /usr/local/bin.
    assert (rig.root / "usr/local/bin/taos-kiosk-settings").exists()
    assert (rig.root / "usr/local/bin/taos-kiosk-keyboard").exists()
    # The tool was actually used for keyboard on and resolve-theme.
    log = rig.tool_log.read_text() if rig.tool_log.exists() else ""
    assert "taos-kiosk-settings keyboard on" in log
    assert "taos-kiosk-settings resolve-theme" in log


def test_old_checkout_is_refused_and_changes_nothing(tmp_path):
    rig = Rig(tmp_path)
    rig.stage_checkout(new_tool=False)  # only the old name
    r = rig.run()
    assert r.returncode != 0
    assert "taos-kiosk-settings" in (r.stdout + r.stderr)
    # Nothing was installed: no new tool, no wrapper, no themes copied.
    assert not (rig.root / "usr/local/bin/taos-kiosk-settings").exists()
    assert not (rig.root / "usr/local/bin/taos-kiosk-keyboard").exists()
    assert not (rig.root / "usr/share/taos/themes/taos-default").exists()


def test_install_over_the_old_name_removes_it(tmp_path):
    rig = Rig(tmp_path)
    rig.stage_checkout(new_tool=True)
    # A leftover old tool at /usr/local/bin/taos-session with the old marker (a regular file).
    old = rig.root / "usr/local/bin/taos-session"
    write(old, "#!/bin/sh\n%s\nexit 0\n" % OLD_MARKER, 0o755)
    r = rig.run()
    assert r.returncode == 0, r.stderr
    # The new tool is installed and the old one is removed.
    assert (rig.root / "usr/local/bin/taos-kiosk-settings").exists()
    assert not old.exists()


def test_sign_in_client_under_the_old_name_is_never_touched(tmp_path):
    rig = Rig(tmp_path)
    rig.stage_checkout(new_tool=True)
    # A file at /usr/local/bin/taos-session that is NOT the old keyboard tool: it is a link, or
    # its second line is not the marker. Either way it must stay byte-identical.
    other = rig.root / "usr/local/bin/taos-session"
    body = "#!/bin/sh\n# taos-session -- the sign-in client, not the keyboard tool.\nexit 0\n"
    write(other, body, 0o755)
    r = rig.run()
    assert r.returncode == 0, r.stderr
    # Byte-identical: not removed, not modified.
    assert other.exists()
    assert other.read_text() == body


def test_a_link_at_the_old_name_is_never_touched(tmp_path):
    rig = Rig(tmp_path)
    rig.stage_checkout(new_tool=True)
    target = rig.root / "usr/local/bin/taos-session-target"
    # The target has the old tool's own marker: only the link itself keeps it from being removed.
    write(target, "#!/bin/sh\n%s\nexit 0\n" % OLD_MARKER, 0o755)
    link = rig.root / "usr/local/bin/taos-session"
    link.symlink_to(target)
    r = rig.run()
    assert r.returncode == 0, r.stderr
    # The link is still a link, pointing at the same target, and the target is untouched.
    assert link.is_symlink()
    assert link.readlink() == target


def test_the_wrapper_is_never_without_its_tool(tmp_path):
    """After every install and rm the keyboard wrapper that is in place finds the tool it names: the
    old one needs taos-session, the new one taos-kiosk-settings."""
    rig = Rig(tmp_path)
    rig.stage_checkout(new_tool=True)
    bin_, steps = rig.root / "usr/local/bin", tmp_path / "steps"
    write(rig.checkout / "bin/taos-kiosk-keyboard", "#!/bin/sh\n# needs taos-kiosk-settings\nexit 0\n", 0o755)
    write(bin_ / "taos-kiosk-keyboard", "#!/bin/sh\n# needs taos-session\nexit 0\n", 0o755)
    write(bin_ / "taos-session", "#!/bin/sh\n%s\nexit 0\n" % OLD_MARKER, 0o755)
    for name in ("install", "rm"):
        write(rig.stubs / name, """#!/bin/sh
%s "$@" || exit
need=$(sed -n 's/^# needs //p' "%s/taos-kiosk-keyboard")
[ -x "%s/$need" ] && echo "ok $need" >>"%s" || echo "MISSING $need after %s $*" >>"%s"
""" % (shutil.which(name), bin_, bin_, steps, name, steps), 0o755)
    r = rig.run()
    assert r.returncode == 0, r.stderr
    seen = steps.read_text().splitlines()
    assert not [l for l in seen if l.startswith("MISSING")], seen
    assert seen[0] == "ok taos-session" and seen[-1] == "ok taos-kiosk-settings", seen   # both wrappers were looked at
    assert not (bin_ / "taos-session").exists()
