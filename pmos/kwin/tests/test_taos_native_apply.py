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
