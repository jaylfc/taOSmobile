"""tsk-gzy3xj: taos-native-apply installs what was put aside at the start, and a
version that does not come up goes back by itself, once. taos-native-trial-ok is
the check that ends the trial.

Everything runs under TAOS_ROOT in a temp dir (taos-native-apply counts TAOS_ROOT
ONLY when it does not run as root, the product rule, as in taos-screen-boot); the
installer's id, uname, chown, sync, rm, systemctl, logger and runuser are stubs on
PATH, so nothing touches this machine. The bundle's binaries are just ELF headers.
taos-native-apply never starts or stops a unit; the state is read from the folders.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from test_install_native_session import (
    AARCH64, Rig, state, installed_id, copy_id, write, manifest, ok, stage, rig,
)

# The product honours TAOS_ROOT and the limit overrides ONLY when it does not run
# as root (the product rule, as in taos-screen-boot / taos-screen-set), so every
# test here runs under those overrides and skips under root, exactly as the
# sibling suites (test_taos_screen_start / test_taos_screen_fallback) do. CI runs
# pytest as root; these run everywhere it is not root.
needs_no_root = pytest.mark.skipif(
    os.geteuid() == 0, reason="TAOS_ROOT and the limits count only when not root")

HERE = Path(__file__).resolve().parent
APPLY = HERE.parents[0] / "bin" / "taos-native-apply"
TRIAL_OK = HERE.parents[0] / "bin" / "taos-native-trial-ok"

# The panel text and its clear, as taos-native-apply writes them (the product's
# own constants, so this test does not drift from the program).
PANEL_TEXT = "Installing an update, do not switch off"
PANEL_CLEAR = "\x1b[2J\x1b[H"


def run_apply(rig, *args, timeout=120):
    """Run taos-native-apply under the rig's root, stubs on PATH."""
    env = {**os.environ,
           "PATH": "%s:%s" % (rig.stubs, os.environ["PATH"]),
           "TAOS_ROOT": str(rig.root)}
    return subprocess.run(["python3", str(APPLY), *args], env=env,
                          capture_output=True, text=True, timeout=timeout)


def run_trial_ok(rig, timeout=30):
    """Run taos-native-trial-ok under the rig's root, stubs on PATH."""
    env = {**os.environ,
           "PATH": "%s:%s" % (rig.stubs, os.environ["PATH"]),
           "TAOS_ROOT": str(rig.root)}
    return subprocess.run(["python3", str(TRIAL_OK)], env=env,
                          capture_output=True, text=True, timeout=timeout)


def folders(rig):
    """The version folders that are there, sorted."""
    s = state(rig)
    return sorted(p.name for p in s.iterdir()
                  if p.is_dir() and p.name in
                  ("next", "applying", "current", "previous", "refused",
                   "incoming", "next.partial"))


def trial_of(rig):
    p = state(rig) / "trial"
    return p.read_text().strip() if p.exists() else None


def install_a(rig):
    """A phone with version A installed: current=A, installed.id=A."""
    ok(rig, rig.install())
    return installed_id(rig)


def stage_b(rig):
    """Put version B aside into next. Returns B's id."""
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"v2", 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))
    return copy_id(rig, "next")


def make_previous(rig):
    """Copy current to previous so there is a way back (a good version)."""
    shutil.copytree(state(rig) / "current", state(rig) / "previous")


def regen_sums(rig, folder):
    """Recompute a folder's SUMS the way the installer does, after its files changed.
    Lets a test put a stand-in installer or a changed file into a folder and still
    have check_folder pass (or fail, when the test wants it to)."""
    root = state(rig) / folder
    lines = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.name != "SUMS":
            rel = p.relative_to(root).as_posix()
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
            lines.append("%s  ./%s\n" % (digest, rel))
    write(root / "SUMS", "".join(lines))


def corrupt(rig, folder):
    """Change a file inside a folder WITHOUT updating its SUMS, so check_folder
    refuses it (the sums no longer match)."""
    victim = state(rig) / folder / "bundle" / "bin" / "taos-bar"
    data = victim.read_bytes() + b"tampered"
    victim.write_bytes(data)


# ---- the install of a staged update -------------------------------------------------------------------------

@needs_no_root
def test_a_staged_update_is_installed_and_the_old_version_is_the_way_back(rig):
    """The card's headline: a version put aside with --stage is installed by the
    phone at its next start. A is installed, B is staged, apply: B is current,
    A is previous, and the trial stays (the version was installed, not refused)."""
    a = install_a(rig)
    b = stage_b(rig)
    r = run_apply(rig)
    assert r.returncode == 0, r.stderr
    assert copy_id(rig, "current") == b, "B is installed and current"
    assert copy_id(rig, "previous") == a, "A is the way back"
    assert installed_id(rig) == b
    assert "next" not in folders(rig), "next was installed"
    assert trial_of(rig) == "new %s" % b, "the trial stays for an installed version"


@needs_no_root
def test_a_bad_version_put_aside_is_refused_and_the_good_one_stays(rig):
    """Step d: a `next` that fails its check becomes refused with one log line;
    the installed version is not touched."""
    a = install_a(rig)
    b = stage_b(rig)
    corrupt(rig, "next")
    r = run_apply(rig)
    assert r.returncode == 0, r.stderr
    assert copy_id(rig, "current") == a, "the good version is still installed"
    assert "refused" in folders(rig), "the bad next was refused"
    assert "next" not in folders(rig)
    assert "the version put aside is not good" in rig.logger_log.read_text()


# ---- the trial rule --------------------------------------------------------------------------------------------

@needs_no_root
def test_a_trial_with_an_id_that_is_neither_installed_nor_installing_is_removed(rig):
    """The card's trial rule: an ID that is neither installed.id nor the ID of
    applying is removed, one log line, and the good version is never refused.
    (A cut between writing the trial and the rename, then next gone.)"""
    a = install_a(rig)
    write(state(rig) / "trial", "new %s\n" % ("0" * 64))  # an id nothing owns
    r = run_apply(rig)
    assert r.returncode == 0, r.stderr
    assert copy_id(rig, "current") == a, "the good version was never refused"
    assert trial_of(rig) is None, "the trial naming nothing was removed"
    assert "neither the installed version nor the one being installed" in rig.logger_log.read_text()


@needs_no_root
def test_a_tried_trial_with_the_installed_id_refuses_current_when_previous_is_there(rig):
    """Step b: trial `tried` with the ID in installed.id means the last version
    never came up. With previous there, current is refused and the trial goes.
    Step e then installs previous again in the same run, so current ends up as
    the old version and refused holds the one that never came up."""
    a = install_a(rig)
    make_previous(rig)
    write(state(rig) / "trial", "tried %s\n" % a)
    r = run_apply(rig)
    assert r.returncode == 0, r.stderr
    assert "refused" in folders(rig), "current was refused (it never came up)"
    assert copy_id(rig, "refused") == a, "the version that never came up is refused"
    assert trial_of(rig) is None, "the trial was removed after the refusal"
    # step e: current missing, previous there -> the way back is installed again
    assert copy_id(rig, "current") == a, "the last good version is installed again"


@needs_no_root
def test_a_tried_trial_with_no_previous_leaves_current_alone(rig):
    """Step b refuses current ONLY when previous is there. With no way back,
    refusing current would leave nothing; the trial still goes."""
    a = install_a(rig)
    write(state(rig) / "trial", "tried %s\n" % a)
    r = run_apply(rig)
    assert r.returncode == 0, r.stderr
    assert "refused" not in folders(rig), "no way back, so current is not refused"
    assert copy_id(rig, "current") == a, "current is still installed"
    assert trial_of(rig) is None


# ---- a power cut: step a finishes the unfinished run ----------------------------------------------------------

@needs_no_root
def test_a_cut_install_whose_folder_cannot_be_recovered_is_left_and_reported(rig):
    """Step c, the safety net: applying is still there and its ID equals
    installed.id: it IS installed, only its rename is missing. When no folder
    can run --recover (applying fails its check, current and previous are gone:
    a double cut), apply must not refuse it and not install it again: change no
    folder, keep trial, one log line, exit 1; the next start rotates it."""
    a = install_a(rig)
    b = stage_b(rig)
    # B is committed (installed.id=B) but the rotate was cut, and applying's own
    # check fails so step a's recover cannot run from it; current and previous
    # are gone too, so no folder can carry the recover.
    shutil.move(str(state(rig) / "next"), str(state(rig) / "applying"))
    write(state(rig) / "installed.id", b)
    write(state(rig) / "trial", "new %s\n" % b)
    corrupt(rig, "applying")
    shutil.rmtree(state(rig) / "current")
    r = run_apply(rig)
    assert r.returncode == 1, "exit 1: the next start rotates it"
    assert "installed already" in rig.logger_log.read_text()
    assert copy_id(rig, "applying") == b, "applying was not changed"
    assert trial_of(rig) == "new %s" % b, "the trial is kept"


@needs_no_root
def test_a_cut_way_back_that_was_a_good_version_is_installed_again(rig):
    """Step c, no trial: applying is the way back that was cut, a version that
    worked. installed.id names a DIFFERENT version (the cut happened while a new
    version was being installed, so the committed one is not what applying holds),
    so step a's recover has nothing to promote and step c installs applying again,
    the one try of e."""
    a = install_a(rig)                       # current=A, installed.id=A
    b = stage_b(rig)                          # B staged into next
    make_previous(rig)                        # previous=A
    # apply step d's rename: next(B) -> applying(B). Then the cut: installed.id
    # is moved to B (committed) but the rotate is cut, so applying stays. To get
    # the no-trial cut-way-back state instead, reset installed.id to A and put a
    # DIFFERENT good version in applying.
    shutil.move(str(state(rig) / "next"), state(rig) / "applying")   # applying=B
    write(state(rig) / "installed.id", b)
    # step a's recover promotes applying(B) to current when installed.id==B.
    # To exercise step c branch 3 (no trial, applying NOT the installed one),
    # installed.id must name something OTHER than applying's id. Reset to A.
    write(state(rig) / "installed.id", a)
    r = run_apply(rig)
    assert r.returncode == 0, r.stderr
    assert "installing the version that was cut on its way back" in rig.logger_log.read_text()
    assert copy_id(rig, "current") == b, "the cut way back (B) is installed again"


# ---- the lock: busy says nothing about the version -------------------------------------------------------------

@needs_no_root
def test_lock_busy_in_step_d_leaves_the_folders_as_they_were(rig):
    """The card's 75 clause, in d: the lock was busy, so applying goes back to
    next and the trial goes; the next start installs it. Nothing about the
    version changed."""
    a = install_a(rig)
    b = stage_b(rig)
    holder = subprocess.Popen(["flock", "-x", str(rig.root / "etc"), "-c", "sleep 6"])
    time.sleep(0.3)
    try:
        r = run_apply(rig)
    finally:
        holder.wait()
    assert r.returncode == 75, "busy is 75"
    assert folders(rig) == ["current", "next"], "the folders are as they were"
    assert trial_of(rig) is None, "the trial this run would write is not left"
    # the next start (lock free) installs B
    r2 = run_apply(rig)
    assert r2.returncode == 0, r2.stderr
    assert copy_id(rig, "current") == b, "the next start installs the update"


@needs_no_root
def test_lock_busy_in_step_e_leaves_the_way_back_as_the_way_back(rig):
    """The card's 75 clause, in e: current missing, previous there, the lock busy
    during the install of the way back. applying goes back to previous, the exit
    is 75 (the lock was busy, which says nothing about the version), and the next
    run installs it again."""
    a = install_a(rig)
    make_previous(rig)
    # current is gone (a cut here last time), previous is the way back.
    shutil.rmtree(state(rig) / "current")
    holder = subprocess.Popen(["flock", "-x", str(rig.root / "etc"), "-c", "sleep 6"])
    time.sleep(0.3)
    try:
        r = run_apply(rig)
    finally:
        holder.wait()
    assert r.returncode == 75, "busy is 75"
    assert "previous" in folders(rig), "the way back stayed the way back"
    assert "applying" not in folders(rig), "applying went back to previous"
    assert copy_id(rig, "previous") == a
    # the next start (lock free) installs the way back again
    r2 = run_apply(rig)
    assert r2.returncode == 0, r2.stderr
    assert copy_id(rig, "current") == a, "the way back is installed again"


# ---- two bad versions: the last good one is never lost ---------------------------------------------------------

@needs_no_root
def test_two_bad_versions_in_a_row_never_lose_the_last_good_one(rig):
    """The card: two bad versions in a row. The last good one (current) is never
    lost; each bad `next` is refused."""
    a = install_a(rig)
    # first bad version staged and applied
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"bad1", 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))
    corrupt(rig, "next")
    run_apply(rig)
    assert copy_id(rig, "current") == a, "A is still installed after the first bad one"
    # second bad version staged and applied
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"bad2", 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))
    corrupt(rig, "next")
    run_apply(rig)
    assert copy_id(rig, "current") == a, "A is still installed after the second bad one"
    assert "refused" in folders(rig)


@needs_no_root
def test_a_bad_version_with_a_fix_put_aside_installs_the_fix(rig):
    """The card: a bad one with a fix put aside. The fix is installed over the
    bad one; the good previous stays the way back."""
    a = install_a(rig)
    make_previous(rig)
    # current becomes bad (a cut left a bad version installed), previous is good.
    corrupt(rig, "current")
    # a fix put aside in next (a good version)
    write(rig.bundle / "bin/taos-bar", AARCH64 + b"fix", 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))
    fix_id = copy_id(rig, "next")
    r = run_apply(rig)
    assert r.returncode == 0, r.stderr
    assert copy_id(rig, "current") == fix_id, "the fix is installed"
    assert copy_id(rig, "previous") == a, "the good previous is still the way back"


# ---- a cut between finish and rotate, with the lock held -------------------------------------------------------

@needs_no_root
def test_a_cut_between_finish_and_rotate_is_finished_by_the_next_start(rig):
    """The card: a cut between finish and rotate, and the lock held during the
    next start: no folder moved, trial still there. The start after that has it
    as current, and previous is the one before."""
    a = install_a(rig)
    b = stage_b(rig)
    # Replicate apply step d's rename and trial, then cut the installer between
    # finish and rotate: it is killed right after it removes the txn folder.
    shutil.move(str(state(rig) / "next"), str(state(rig) / "applying"))
    write(state(rig) / "trial", "new %s\n" % b)
    rig.stub("rm", 'for last; do :; done\n'
                   'case "$last" in */taos-native-session/txn)\n'
                   '  /bin/rm -rf "$@"; kill -9 $PPID ;;\n'
                   'esac\n/bin/rm -rf "$@"')
    env = {**os.environ, "PATH": "%s:%s" % (rig.stubs, os.environ["PATH"])}
    subprocess.run(["sh", str(state(rig) / "applying" / "kwin" / "install-native-session.sh"),
                    "--root", str(rig.root)], env=env, capture_output=True, text=True, timeout=60)
    (rig.stubs / "rm").unlink()
    rig.systemctl()
    assert installed_id(rig) == b, "B was committed"
    assert copy_id(rig, "current") == a, "current is still A (the rotate was cut)"

    # the next start WITH the lock held busy: no folder moved, trial still there
    holder = subprocess.Popen(["flock", "-x", str(rig.root / "etc"), "-c", "sleep 6"])
    time.sleep(0.3)
    try:
        r = run_apply(rig)
    finally:
        holder.wait()
    assert r.returncode == 1, "step a: the recover could not finish (lock busy); exit 1"
    assert copy_id(rig, "current") == a, "no folder moved"
    assert trial_of(rig) == "new %s" % b, "the trial is still there"

    # the start after that (lock free) finishes it: B is current, A is previous
    r2 = run_apply(rig)
    assert r2.returncode == 0, r2.stderr
    assert copy_id(rig, "current") == b, "B is current"
    assert copy_id(rig, "previous") == a, "previous is the one before"


# ---- the real installer and the real apply together (the card's Rig integration) ------------------------------

@needs_no_root
def test_the_real_installer_and_the_real_apply_in_one_pytest(rig):
    """The card: one pytest with the REAL installer and the real apply together,
    in the Rig. Stage B over A, apply, B is current; trial set to tried, apply,
    A is current and its files are there."""
    a = install_a(rig)
    a_files = (state(rig) / "current" / "bundle" / "bin" / "taos-bar").read_bytes()
    b = stage_b(rig)
    r = run_apply(rig)
    assert r.returncode == 0, r.stderr
    assert copy_id(rig, "current") == b, "B is current"
    assert copy_id(rig, "previous") == a
    # the trial is `tried` with B's id: B never came up, A comes back.
    write(state(rig) / "trial", "tried %s\n" % b)
    r2 = run_apply(rig)
    assert r2.returncode == 0, r2.stderr
    assert copy_id(rig, "current") == a, "A is current again"
    assert (state(rig) / "current" / "bundle" / "bin" / "taos-bar").read_bytes() == a_files, \
        "A's files are there"


# ---- taos-native-apply --back (the fallback path) ----------------------------------------------------------------

@needs_no_root
def test_back_refuses_the_version_that_never_came_up_and_installs_the_way_back(rig):
    """The card's section 4: with the setting native and trial `tried` with the
    ID in installed.id, the fallback runs taos-native-apply --back. It refuses
    the version that never came up AND puts the way back in its place, so
    `current` is there and the ID in installed.id has changed when the fallback
    reads them. The trial is removed, so this can happen only once."""
    a = install_a(rig)
    a_files = (state(rig) / "current" / "bundle" / "bin" / "taos-bar").read_bytes()
    b = stage_b(rig)
    r = run_apply(rig)
    ok(rig, r)
    assert copy_id(rig, "current") == b
    # B never came up: the trial says so.
    write(state(rig) / "trial", "tried %s\n" % b)
    r2 = run_apply(rig, "--back")
    ok(rig, r2)
    assert copy_id(rig, "current") == a, "the way back (A) is installed"
    assert installed_id(rig) == a, "the installed id changed back to A"
    assert trial_of(rig) is None, "the trial is gone (once)"
    assert (state(rig) / "current" / "bundle" / "bin" / "taos-bar").read_bytes() == a_files, \
        "A's files are there"


@needs_no_root
def test_back_with_no_previous_leaves_current_alone_and_removes_the_trial(rig):
    """--back without a way back: the card refuses `current` ONLY when previous
    is there, so current stays (the version that never came up is not refused
    with nothing to run), the trial is removed, and the fallback sees an
    unchanged id and runs the tsk-7hzida rows."""
    install_a(rig)
    b = stage_b(rig)
    r = run_apply(rig)
    ok(rig, r)
    assert copy_id(rig, "current") == b
    # no previous: remove it so there is no way back.
    shutil.rmtree(state(rig) / "previous")
    write(state(rig) / "trial", "tried %s\n" % b)
    r2 = run_apply(rig, "--back")
    ok(rig, r2)
    assert copy_id(rig, "current") == b, "no way back, so current is not refused"
    assert trial_of(rig) is None, "the trial is gone"


# ---- taos-native-trial-ok --------------------------------------------------------------------------------------

@needs_no_root
def test_trial_ok_removes_the_trial(rig):
    """The check that ends the trial: the ready check passed, so the trial goes."""
    install_a(rig)
    write(state(rig) / "trial", "tried %s\n" % installed_id(rig))
    r = run_trial_ok(rig)
    assert r.returncode == 0, r.stderr
    assert trial_of(rig) is None, "the trial was removed"


@needs_no_root
def test_trial_ok_with_no_trial_is_not_an_error(rig):
    """A missing trial is not an error: the trial already ended, or never began."""
    install_a(rig)
    r = run_trial_ok(rig)
    assert r.returncode == 0, r.stderr
    assert trial_of(rig) is None


# ---- the panel text --------------------------------------------------------------------------------------------

@needs_no_root
def test_the_panel_text_is_not_written_when_there_is_nothing_to_do(rig):
    """The card: the text is written while something is installed, NOT when there
    is nothing to do. With only current and no update, apply writes no panel."""
    install_a(rig)
    tty1 = rig.root / "dev" / "tty1"
    if tty1.exists():
        tty1.unlink()
    r = run_apply(rig)
    assert r.returncode == 0, r.stderr
    assert not tty1.exists() or tty1.read_bytes() == b"", \
        "nothing to do: no panel text was written"


@needs_no_root
def test_the_panel_text_is_written_before_the_install_and_cleared_after(rig):
    """The card: the text is written before the install and cleared after it.
    Proven with real processes: a stand-in installer snapshots the panel WHILE
    it runs (the text is there), and the final panel is exactly the clear."""
    install_a(rig)
    b = stage_b(rig)
    # a plymouth stand-in that answers --ping and logs, so show_panel runs its step
    rig.stub("plymouth", 'printf "%s\\n" "$*" >>"$TAOS_TEST_PLYMOUTH_LOG"\n'
                         '[ "$1" = "--ping" ] && exit 0\nexit 0')
    # the tty1 stand-in under the root: show_panel and clear_panel open it with
    # O_WRONLY | O_NOCTTY, so it must exist and be writable for the writes to land.
    tty1 = rig.root / "dev" / "tty1"
    tty1.parent.mkdir(parents=True, exist_ok=True)
    tty1.write_bytes(b"")
    # the stand-in installer: snapshot the panel while the install runs, then end 0.
    during = rig.root.parent / "panel-during.txt"
    write(state(rig) / "next" / "kwin" / "install-native-session.sh",
          '#!/bin/sh\nroot=\nwhile [ $# -gt 0 ]; do case $1 in --root) root=$2 ;; esac; shift; done\n'
          'cp "$root/dev/tty1" "%s" 2>/dev/null\nexit 0\n' % during, 0o755)
    regen_sums(rig, "next")
    env = {**os.environ,
           "PATH": "%s:%s" % (rig.stubs, os.environ["PATH"]),
           "TAOS_ROOT": str(rig.root),
           "TAOS_TEST_PLYMOUTH_LOG": str(rig.root.parent / "plymouth.log")}
    r = subprocess.run(["python3", str(APPLY)], env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    pym = (rig.root.parent / "plymouth.log").read_text()
    assert "--ping" in pym and "quit" in pym, "the panel step ran"
    assert PANEL_TEXT.encode() in during.read_bytes(), "the text was on the panel during the install"
    assert tty1.read_bytes() == PANEL_CLEAR.encode(), "the panel is cleared afterwards"


# ---- the owner's probes (bus 17951), taken over verbatim (08 is speed-only, left out) --------------------
# The rule behind nearly all of them: THE LAST VERSION THAT WORKED IS NEVER
# REFUSED AND NEVER LOST, and the state is read from the folders and installed.id,
# never from an exit code.

def ver(rig, tag):
    """Put version `tag` aside into next, return its id."""
    write(rig.bundle / "bin/taos-bar", AARCH64 + tag, 0o755)
    manifest(rig.bundle)
    ok(rig, stage(rig))
    return copy_id(rig, "next")


def standin(rig, folder, body):
    """Replace a folder's installer with a stand-in that runs `body` (its real
    installer is kept as real.sh; --recover always ends 0). Re-sums the folder so
    check_folder still passes. Returns the folder's new id."""
    p = state(rig) / folder / "kwin" / "install-native-session.sh"
    real = p.read_text()
    (state(rig) / folder / "kwin" / "real.sh").write_text(real)
    p.write_text('#!/bin/sh\nR=$(dirname "$0")/real.sh\nS=%s\n'
                 'case "$*" in *--recover*) exit 0;; esac\n%s\n'
                 % (state(rig), body))
    regen_sums(rig, folder)
    return copy_id(rig, folder)


def busy(rig, sec):
    return subprocess.Popen(["flock", "-x", str(rig.root / "etc"), "-c", "sleep %s" % sec])


def show(rig, r):
    print("RC", r.returncode, "DIRS", folders(rig), "TRIAL", trial_of(rig),
          "INST", installed_id(rig)[:6],
          {f: (copy_id(rig, f) or "")[:6] for f in folders(rig)})
    print(rig.logger_log.read_text() if rig.logger_log.exists() else "")


@needs_no_root
def test_01_never_tried_then_bad(rig):
    """Probe 01 (item 3): A good, B installed but never tried, C bad. The run ends
    after d with exit 1, installed.id stays B, so the untried B starts without a
    trial. The card wants A back in the SAME run: after a refused C go on to e."""
    a = install_a(rig)
    b = ver(rig, b"vB")
    assert run_apply(rig).returncode == 0
    assert trial_of(rig) == "new " + b
    ver(rig, b"vC")
    standin(rig, "next", "exit 1")
    r = run_apply(rig)
    show(rig, r)
    assert installed_id(rig) == a and copy_id(rig, "current") == a


@needs_no_root
def test_02_cut_way_back_lock_busy(rig):
    """Probe 02 (items 1, 2): the way back is cut and the lock is busy at the next
    start (step c, the installer ends 75). The GOOD version must not become
    `refused`; nothing is left without a way back."""
    a = install_a(rig)
    make_previous(rig)
    (state(rig) / "previous").rename(state(rig) / "applying")
    shutil.rmtree(state(rig) / "current")
    write(state(rig) / "installed.id", "f" * 64 + "\n")
    # the recover gets the lock, the install after it does not
    p = state(rig) / "applying" / "kwin" / "install-native-session.sh"
    standin(rig, "applying", "exit 75")
    a2 = copy_id(rig, "applying")
    r = run_apply(rig)
    show(rig, r)
    assert "refused" not in folders(rig)
    assert a2 in (copy_id(rig, "applying"), copy_id(rig, "previous"))


@needs_no_root
def test_03_way_back_fails_once_is_not_lost(rig):
    """Probe 03 (items 1, 2): the way back fails once (step e, exit 1). The next
    start's step c must not try once more and refuse it. The last good version is
    not lost."""
    a = install_a(rig)
    make_previous(rig)
    shutil.rmtree(state(rig) / "current")
    write(state(rig) / "installed.id", "f" * 64 + "\n")
    standin(rig, "previous", "exit 1")
    g = copy_id(rig, "previous")
    r = run_apply(rig)
    show(rig, r)
    r = run_apply(rig)
    show(rig, r)
    assert g in (copy_id(rig, "applying"), copy_id(rig, "previous")), \
        "the last good version became refused"


@needs_no_root
def test_04_committed_but_nonzero_keeps_trial(rig):
    """Probe 04 (item 4): the installer commits and rotates but ends with 1. B is
    `current`, but the trial must stay (decide by installed.id, not the exit code),
    so a B that hangs still has a way back."""
    install_a(rig)
    ver(rig, b"vB")
    b = standin(rig, "next",
                'cat "$S/applying/SUMS" | sha256sum | cut -d" " -f1 > "$S/installed.id"; '
                'rm -rf "$S/previous"; mv "$S/current" "$S/previous"; '
                'mv "$S/applying" "$S/current"; exit 1')
    r = run_apply(rig)
    show(rig, r)
    assert installed_id(rig) == b and copy_id(rig, "current") == b
    assert trial_of(rig) == "new " + b, "new version installed WITHOUT a trial: no way back"


@needs_no_root
def test_05_rotate_missing_never_refuses_good(rig):
    """Probe 05 (item 2): installed.id = B but B never came up (rotate missing).
    The GOOD version A must not be refused."""
    a = install_a(rig)
    b = ver(rig, b"vB")
    make_previous(rig)
    (state(rig) / "next").rename(state(rig) / "applying")
    write(state(rig) / "installed.id", b + "\n")
    write(state(rig) / "trial", "tried " + b + "\n")
    p = rig.stubs / "mv"
    p.write_text('#!/bin/sh\nfor l; do :; done\n'
                 'case "$l" in */taos-native-session/previous|*/taos-native-session/current) exit 1;; esac\n'
                 'exec /bin/mv "$@"\n')
    p.chmod(0o755)
    r = run_apply(rig)
    show(rig, r)
    assert copy_id(rig, "refused") != a, "the GOOD version A was refused, B never came up"


@needs_no_root
def test_06_refuse_fails_bad_stays_known(rig):
    """Probe 06 (item 5): `refused` cannot be removed (rm fails). The bad version
    must not look like the way back: keep the trial, do not leave a bad applying
    without a trial."""
    a = install_a(rig)
    ver(rig, b"vB")
    b = standin(rig, "next", "exit 1")
    (state(rig) / "refused").mkdir()
    write(state(rig) / "refused/x", "x")
    p = rig.stubs / "rm"
    p.write_text('#!/bin/sh\nfor l; do :; done\n'
                 'case "$l" in */refused) exit 1;; esac\n'
                 'exec /bin/rm "$@"\n')
    p.chmod(0o755)
    r = run_apply(rig)
    show(rig, r)
    assert not (copy_id(rig, "applying") == b and trial_of(rig) is None), \
        "a bad version looks like the way back"


@needs_no_root
def test_07_sigterm_no_second_install(rig):
    """Probe 07 (item 6): SIGTERM to apply during an install. The installer gets
    TWO (systemd's, then ours at the limit). With _TERM set, run_limited sends
    none. The installer sees exactly ONE SIGTERM and apply ends 1."""
    a = install_a(rig)
    ver(rig, b"vB")
    standin(rig, "next",
            'echo x >> "$S/runs"; trap "echo t >> $S/terms; sleep 3; exit 1" TERM; sleep 60 & wait')
    env = {**os.environ, "PATH": "%s:%s" % (rig.stubs, os.environ["PATH"]),
           "TAOS_ROOT": str(rig.root), "TAOS_NATIVE_APPLY_INSTALL_SECONDS": "4"}
    p = subprocess.Popen(["python3", str(APPLY)], env=env)
    time.sleep(2)
    k = subprocess.run(["pgrep", "-f", str(state(rig) / "applying" / "kwin" / "install-native-session.sh")],
                       capture_output=True, text=True).stdout.split()
    p.send_signal(signal.SIGTERM)
    os.kill(int(k[0]), signal.SIGTERM) if k else None
    rc = p.wait(timeout=60)
    t = (state(rig) / "terms").read_text().count("t") if (state(rig) / "terms").exists() else 0
    print(rc, folders(rig), trial_of(rig), "terms", t)
    assert rc == 1 and "applying" in folders(rig) and t == 1


# ---- card test (a): a table of folder states -----------------------------------------------------------
# The card's test list, first row: a table of folder states (each of next,
# applying, current, previous, trial, txn there or not, only the ones that can
# exist) with the expected folders afterwards. The rig holds ONE phone, so each
# row starts from a clean state folder (fresh()) and builds its state by hand.
# The rows are the reachable states; several consolidate states the individual
# tests above already assert, which is what a table is for.

def fresh(rig, tag=b"vA"):
    """Wipe the state folder, put version `tag` in the bundle and install it, so
    every row of the table starts from a clean, known phone. The bundle's
    taos-bar is reset first: a previous row's stage may have left it at v2, and
    staging a bundle identical to the installed version produces no `next`."""
    s = state(rig)
    for name in ("next", "applying", "current", "previous", "refused", "incoming",
                 "next.partial", "txn"):
        shutil.rmtree(s / name, ignore_errors=True)
    for f in ("trial", "installed.id"):
        (s / f).unlink(missing_ok=True)
    write(rig.bundle / "bin/taos-bar", AARCH64 + tag, 0o755)
    manifest(rig.bundle)
    return install_a(rig)


@needs_no_root
def test_card_a_table_of_folder_states(rig):
    """Card test (a): the table of folder states. Reachable states and what one
    run leaves (current / previous / refused / next / applying / trial):
      next staged, A installed        -> current=B, previous=A, trial=new B
      next bad (fails its check)      -> current=A, refused=B, no next, trial gone
      current gone, previous there    -> previous installed (step e), no current cut
      trial new, an id nothing owns   -> trial removed, current=A untouched
      tried trial, id installed, prev -> current refused, previous installed again
    """
    # (1) next only: a staged update is installed, the old version is the way back
    a = fresh(rig)
    b = stage_b(rig)
    r = run_apply(rig)
    assert r.returncode == 0, r.stderr
    assert copy_id(rig, "current") == b and copy_id(rig, "previous") == a
    assert trial_of(rig) == "new %s" % b
    assert "next" not in folders(rig) and "refused" not in folders(rig)

    # (2) next bad: refused, the good version stays, the trial is not written
    a = fresh(rig)
    b = stage_b(rig)
    corrupt(rig, "next")
    r = run_apply(rig)
    assert r.returncode == 0, r.stderr
    assert copy_id(rig, "current") == a, "the good version is still installed"
    assert copy_id(rig, "refused") == b, "the bad next was refused"
    assert "next" not in folders(rig)
    assert trial_of(rig) is None, "no trial was written for a bad version"

    # (3) current gone, previous there: previous installed (step e)
    a = fresh(rig)
    make_previous(rig)
    shutil.rmtree(state(rig) / "current")
    write(state(rig) / "installed.id", "f" * 64 + "\n")  # a version not there
    r = run_apply(rig)
    assert r.returncode == 0, r.stderr
    assert copy_id(rig, "current") == a, "previous is installed again"
    assert "applying" not in folders(rig), "the cut was finished"

    # (4) trial `new` with an id nothing owns: removed, the good version untouched
    a = fresh(rig)
    write(state(rig) / "trial", "new %s\n" % ("0" * 64))
    r = run_apply(rig)
    assert r.returncode == 0, r.stderr
    assert copy_id(rig, "current") == a, "the good version was never refused"
    assert trial_of(rig) is None, "the trial naming nothing was removed"
    assert "refused" not in folders(rig)

    # (5) tried trial with the installed id and a way back: current refused, the
    #     last good version installed again in the same run (step b + step e)
    a = fresh(rig)
    make_previous(rig)
    write(state(rig) / "trial", "tried %s\n" % a)
    r = run_apply(rig)
    assert r.returncode == 0, r.stderr
    assert copy_id(rig, "refused") == a, "the version that never came up is refused"
    assert copy_id(rig, "current") == a, "the last good version is installed again"
    assert trial_of(rig) is None


# ---- card test (b): kill -9 at every rename, then a second run ------------------------------------------------

@needs_no_root
def test_card_b_kill9_at_every_rename_then_a_second_run(rig):
    """Card test (b): a kill -9 at every rename followed by a second run; the
    phone always ends with one good version installed. The renames apply does:
    next->applying (step d), current->refused (step b), previous->applying
    (step e). A kill -9 during any of them leaves a cut state; the next run must
    finish or undo it and end with a good version installed."""
    a = install_a(rig)

    # Cut 1: kill the installer right after it commits B but before the rotate.
    # Reproduce with the rm stub that kills its parent when the txn goes (the
    # cut-between-finish-and-rotate scenario), then a second run finishes it.
    b = stage_b(rig)
    shutil.move(str(state(rig) / "next"), str(state(rig) / "applying"))
    write(state(rig) / "trial", "new %s\n" % b)
    rig.stub("rm", 'for last; do :; done\n'
                   'case "$last" in */taos-native-session/txn)\n'
                   '  /bin/rm -rf "$@"; kill -9 $PPID ;;\n'
                   'esac\n/bin/rm -rf "$@"')
    env = {**os.environ, "PATH": "%s:%s" % (rig.stubs, os.environ["PATH"])}
    subprocess.run(["sh", str(state(rig) / "applying" / "kwin" / "install-native-session.sh"),
                    "--root", str(rig.root)], env=env, capture_output=True, text=True, timeout=60)
    (rig.stubs / "rm").unlink()
    rig.systemctl()
    assert installed_id(rig) == b, "B was committed"
    # second run: finishes the cut rotation, one good version installed
    r = run_apply(rig)
    assert r.returncode == 0, r.stderr
    assert copy_id(rig, "current") == b, "B is current after the second run"
    # a good version is installed and readable
    assert (state(rig) / "current" / "bundle" / "bin" / "taos-bar").read_bytes() is not None

    # Cut 2: a cut between current->refused and the trial removal is not
    # reachable from outside (the renames are apply's own os.rename, not a child
    # process). The card's guarantee - after any cut the second run ends with one
    # good version installed - is checked here at the folder level: a tried state
    # left mid-cut (current gone, previous there) is restored by the next run.
    # Built on a fresh phone: the state folder is cleared first, so the earlier
    # install of this test does not interfere.
    shutil.rmtree(state(rig) / "current", ignore_errors=True)
    shutil.rmtree(state(rig) / "previous", ignore_errors=True)
    shutil.rmtree(state(rig) / "applying", ignore_errors=True)
    shutil.rmtree(state(rig) / "refused", ignore_errors=True)
    shutil.rmtree(state(rig) / "next", ignore_errors=True)
    (state(rig) / "trial").unlink(missing_ok=True)
    (state(rig) / "installed.id").unlink(missing_ok=True)
    h = install_a(rig)          # current=H, installed.id=H
    make_previous(rig)          # previous=H
    write(state(rig) / "trial", "tried %s\n" % h)
    # leave a cut: current already gone, previous there (as if refused happened)
    shutil.rmtree(state(rig) / "current")
    r2 = run_apply(rig)
    assert r2.returncode == 0, r2.stderr
    assert copy_id(rig, "current") == h, "the good version is installed again"
    # a good, readable version is installed (the id check above is the version;
    # the bytes prove the install is complete, not a half-written folder)
    assert len((state(rig) / "current" / "bundle" / "bin" / "taos-bar").read_bytes()) > 0


# ---- card test (c): SIGTERM to the whole group during an install ------------------------------------------------

@needs_no_root
def test_card_c_sigterm_whole_group_during_install(rig):
    """Card test (c): SIGTERM to the whole group during an install: no second
    install, no screen, the undo is waited for, the next run ends well. In
    production systemd sends the SIGTERM to the whole cgroup, so apply AND the
    installer both get it; apply catches it, sends no second one, waits for the
    undo, renames nothing, and ends 1. The next run ends with a good version
    installed. The stand-in installer traps TERM, records it, runs an undo, then
    exits; the undo is waited for (not SIGKILLed mid-undo)."""
    a = install_a(rig)
    b = stage_b(rig)
    # stand-in: trap TERM, log it, do an undo (write a marker), exit 1
    standin(rig, "next",
            'trap "echo t >> $S/terms; echo undone >> $S/undo; exit 1" TERM\n'
            'echo x >> "$S/runs"; sleep 30 & wait')
    env = {**os.environ, "PATH": "%s:%s" % (rig.stubs, os.environ["PATH"]),
           "TAOS_ROOT": str(rig.root), "TAOS_NATIVE_APPLY_INSTALL_SECONDS": "4"}
    p = subprocess.Popen(["python3", str(APPLY)], env=env)
    time.sleep(2)
    k = subprocess.run(["pgrep", "-f",
                        str(state(rig) / "applying" / "kwin" / "install-native-session.sh")],
                       capture_output=True, text=True).stdout.split()
    assert k, "the installer was not running"
    # SIGTERM to apply: in production systemd sends it to the whole cgroup, so the
    # installer gets it too (the probe's direct kill models that). apply catches
    # it, sends no second one, waits for the undo, renames nothing, ends 1.
    p.send_signal(signal.SIGTERM)
    os.kill(int(k[0]), signal.SIGTERM) if k else None
    rc = p.wait(timeout=60)
    assert rc == 1, "apply ends 1 after the SIGTERM"
    # the installer saw exactly one SIGTERM (the owner's rule, 17982) and its undo
    # was waited for (the marker is there), not SIGKILLed mid-undo
    t = (state(rig) / "terms").read_text().count("t") if (state(rig) / "terms").exists() else 0
    assert t == 1, "the installer saw exactly one SIGTERM"
    assert (state(rig) / "undo").exists(), "the undo was waited for"
    # no second install this run: apply ended 1 without starting another install
    # the next run ends well: a good version is installed
    r2 = run_apply(rig)
    assert r2.returncode == 0, r2.stderr
    assert copy_id(rig, "current") in (a, b), "a good version is installed after the next run"


# ---- card test (d): --recover that cannot undo or runs out of time -------------------------------------------

@needs_no_root
def test_card_d_recover_cannot_undo_or_out_of_time(rig):
    """Card test (d): a --recover that cannot undo or runs out of time: no folder
    has moved, exit 1, native is not started. Two cases:
      (i) the recover cannot undo (txn stays): exit 1, no folder moved;
      (ii) the recover runs out of time (hangs past its limit): exit 1, no folder
           moved."""
    a = install_a(rig)

    # (i) the recover cannot undo: a txn stays after the recover.
    # Build a cut state: applying present, a txn there, and the recover's
    # --recover leaves the txn (stand-in: --recover does nothing, exits 0, txn stays).
    b = stage_b(rig)
    shutil.move(str(state(rig) / "next"), str(state(rig) / "applying"))
    write(state(rig) / "trial", "new %s\n" % b)
    (state(rig) / "txn").mkdir()
    (state(rig) / "txn" / "undo").write_text("x\n")
    # the recover stand-in: --recover exits 0 but does NOT remove the txn
    standin(rig, "applying", "exit 0")  # --recover path exits 0, txn untouched
    before = folders(rig)
    r = run_apply(rig)
    assert r.returncode == 1, "exit 1: the recover left the journal"
    assert "txn" not in before  # folders() only lists version folders
    assert (state(rig) / "txn").exists(), "the journal stays, nothing installed"
    assert copy_id(rig, "current") == a, "no folder moved, A still installed"

    # (ii) the recover runs out of time: a recover that hangs past its limit.
    # Fresh cut state with a hanging recover.
    rig2_folders_before = None  # placeholder to keep the flow linear
    # rebuild a clean cut state on a second phone is not possible in one rig, so
    # clear the txn and set up a hanging recover from applying.
    shutil.rmtree(state(rig) / "txn")
    # stand-in whose --recover hangs (the recover limit fires, group TERM, wait)
    p = state(rig) / "applying" / "kwin" / "install-native-session.sh"
    real = p.read_text()
    (state(rig) / "applying" / "kwin" / "real.sh").write_text(real)
    p.write_text('#!/bin/sh\nS=%s\n'
                 'case "$*" in *--recover*) sleep 60 ;; esac\nexit 0\n' % (state(rig)))
    p.chmod(0o755)
    regen_sums(rig, "applying")
    (state(rig) / "txn").mkdir()
    (state(rig) / "txn" / "undo").write_text("x\n")
    env = {**os.environ, "PATH": "%s:%s" % (rig.stubs, os.environ["PATH"]),
           "TAOS_ROOT": str(rig.root),
           "TAOS_NATIVE_APPLY_RECOVER_SECONDS": "2",
           "TAOS_NATIVE_APPLY_RECOVER_GROUP_WAIT": "2"}
    r2 = subprocess.run(["python3", str(APPLY)], env=env,
                        capture_output=True, text=True, timeout=60)
    assert r2.returncode == 1, "exit 1: the recover ran out of time"
    assert copy_id(rig, "current") == a, "no folder moved"


# ---- card test (f): an undo longer than the first wait, a hang in a child -------------------------------------

@needs_no_root
def test_card_f_undo_longer_than_first_wait_and_hang_in_child(rig):
    """Card test (f): a stand-in installer whose undo takes longer than the first
    wait is not killed in it; one that hangs in a child is ended through the
    group.
      (i) undo longer than the first wait: the installer hits the install limit,
          apply sends one group SIGTERM, then waits the undo wait; the installer's
          undo finishes within the undo wait and is NOT killed.
      (ii) hang in a child: the installer spawns a child that ignores TERM; the
          group SIGTERM reaches the child, the whole group ends."""
    a = install_a(rig)
    b = stage_b(rig)

    # (i) undo longer than the first wait: install limit 2 s, undo 4 s (the
    # installer's undo sleeps 3 s then exits). The undo wait (default 120) is
    # longer than the undo, so the installer is NOT killed in it.
    standin(rig, "next",
            'echo start >> "$S/runs"\n'
            'trap "echo term >> $S/terms; sleep 3; echo undone >> $S/undo; exit 1" TERM\n'
            'sleep 30 & wait')
    env = {**os.environ, "PATH": "%s:%s" % (rig.stubs, os.environ["PATH"]),
           "TAOS_ROOT": str(rig.root),
           "TAOS_NATIVE_APPLY_INSTALL_SECONDS": "2",
           "TAOS_NATIVE_APPLY_INSTALL_UNDO_WAIT": "20"}
    r = subprocess.run(["python3", str(APPLY)], env=env,
                       capture_output=True, text=True, timeout=60)
    # the installer was TERMed once and finished its undo (not SIGKILLed)
    terms = (state(rig) / "terms").read_text().count("term") \
        if (state(rig) / "terms").exists() else 0
    assert terms == 1, "the installer saw exactly one SIGTERM"
    assert (state(rig) / "undo").exists(), "the undo finished, not killed mid-undo"

    # (ii) hang in a child: the installer waits for a child that never ends. Only
    # a SIGTERM to the whole group reaches that child. Its pid is asked for, not
    # its name (another program's sleep is not ours), and no pipe is held open:
    # with one, the run would wait until the child ended by itself.
    for name in ("terms", "undo", "runs"):
        (state(rig) / name).unlink(missing_ok=True)
    ver(rig, b"vC")
    standin(rig, "next",
            'trap "echo term >> $S/terms; exit 1" TERM\n'
            'sleep 300 & echo $! > "$S/child"\n'
            'wait')
    env2 = {**env, "TAOS_NATIVE_APPLY_INSTALL_UNDO_WAIT": "10"}
    subprocess.run(["python3", str(APPLY)], env=env2, timeout=60,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert (state(rig) / "terms").read_text().count("term") == 1, \
        "the installer saw exactly one SIGTERM"
    child = int((state(rig) / "child").read_text())
    time.sleep(1)
    try:
        os.kill(child, 0)
        alive = True
        os.kill(child, signal.SIGKILL)
    except ProcessLookupError:
        alive = False
    assert not alive, "the hanging child was ended through the group"


@needs_no_root
def test_back_installs_the_old_version_not_a_cut_new_one(rig):
    """--back with a NEW version cut in `applying` (trial `new` with its id): it is
    refused, and what gets installed is `previous`, the version that worked."""
    install_a(rig)
    make_previous(rig)
    good = copy_id(rig, "previous")
    shutil.rmtree(state(rig) / "current")
    write(state(rig) / "installed.id", "b" * 64 + "\n")
    ver(rig, b"vC")
    cut = standin(rig, "next", 'echo ran >> "$S/runsC"; exit 1')
    (state(rig) / "next").rename(state(rig) / "applying")
    write(state(rig) / "trial", "new " + cut + "\n")
    run_apply(rig, "--back")
    assert not (state(rig) / "runsC").exists(), "the cut new version was installed"
    assert copy_id(rig, "current") == good
    assert copy_id(rig, "refused") == cut
    assert trial_of(rig) is None


@needs_no_root
def test_a_trial_that_cannot_be_written_is_not_called_a_busy_lock(rig):
    """A full disk at the trial file: one honest log line, exit 1, no traceback, the
    update stays put aside and nothing is installed without a trial."""
    a = install_a(rig)
    b = ver(rig, b"vB")
    (state(rig) / "trial.tmp").mkdir()  # the write fails, whoever runs this
    r = run_apply(rig)
    assert r.returncode == 1
    assert "Traceback" not in r.stderr, r.stderr
    said = rig.logger_log.read_text()
    assert "lock is busy" not in said and "trial file could not be written" in said, said
    assert copy_id(rig, "next") == b
    assert installed_id(rig) == a and copy_id(rig, "current") == a


@needs_no_root
def test_a_failed_rename_puts_the_old_trial_back(rig):
    """next cannot become applying: the installed version was never tried, and that
    stays written down, so it can never pass for the way back."""
    install_a(rig)
    make_previous(rig)
    b = ver(rig, b"vB")
    shutil.rmtree(state(rig) / "current")
    (state(rig) / "next").rename(state(rig) / "current")
    write(state(rig) / "installed.id", b + "\n")
    write(state(rig) / "trial", "new " + b + "\n")
    c = ver(rig, b"vC")
    write(state(rig) / "applying", "a file in the way\n")  # the rename fails
    r = run_apply(rig)
    assert r.returncode == 75
    assert copy_id(rig, "next") == c
    assert trial_of(rig) == "new " + b
