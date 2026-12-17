#!/usr/bin/env python3
"""Tests for pmos/native-apps/write-version.sh (RED-FIRST: written before the script).

Run: python3 -m pytest -q -p no:cacheprovider pmos/native-apps
"""
from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPT = ROOT / "pmos" / "native-apps" / "write-version.sh"
BUNDLE = ROOT / "pmos" / "native-apps" / "build-bundle.sh"

# No inherited GIT_* (a git hook exports GIT_DIR): fixtures must touch only their own repo.
CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def run_script(src: Path, out: Path, root: Path | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
    args = [str(SCRIPT), str(src), str(out)]
    if root is not None:
        args.append(str(root))
    return subprocess.run(args, capture_output=True, text=True, env=CLEAN_ENV if env is None else env)


def make_git_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    (path / "file").write_text("x\n")
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True, env=CLEAN_ENV)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "t@t"], check=True, capture_output=True, env=CLEAN_ENV)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "t"], check=True, capture_output=True, env=CLEAN_ENV)
    subprocess.run(["git", "-C", str(path), "add", "file"], check=True, capture_output=True, env=CLEAN_ENV)
    res = subprocess.run(["git", "-C", str(path), "commit", "-q", "-m", "base"], check=True, capture_output=True, text=True, env=CLEAN_ENV)
    sha = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], check=True, capture_output=True, text=True, env=CLEAN_ENV).stdout.strip()
    return sha


def make_root(tmp_path: Path, qt: str | None = "6.12.1", mesa: list[str] | None = None) -> Path:
    root = tmp_path / "root"
    lib = root / "usr" / "lib"
    lib.mkdir(parents=True)
    if qt:
        (lib / f"libQt6Core.so.{qt}").write_text("")
        (lib / "libQt6Core.so.6").symlink_to(f"libQt6Core.so.{qt}")
        (lib / "libQt6Core.so.6.1.2.3").symlink_to(f"libQt6Core.so.{qt}")
    for ver in mesa or []:
        (lib / f"libgallium-{ver}.so").write_text("")
    return root


def test_all_three_keys_exact(tmp_path: Path) -> None:
    src = tmp_path / "src"
    sha = make_git_repo(src)
    root = make_root(tmp_path, qt="6.12.1", mesa=["26.3.2"])
    out = tmp_path / "VERSION"
    res = run_script(src, out, root)
    assert res.returncode == 0, res.stderr
    assert out.read_text() == f"taos_native_sha={sha}\nqt=6.12.1\nmesa=26.3.2\n"
    # install-bundle.sh copies with cp -a, so this mode is what the phone gets.
    assert out.stat().st_mode & 0o777 == 0o644



def test_inherited_git_dir_does_not_leak(tmp_path: Path) -> None:
    # A git hook exports GIT_DIR for the repo being committed; the writer must
    # still record the SOURCE checkout's SHA, not that repo's.
    other = tmp_path / "other"
    make_git_repo(other)
    subprocess.run(["git", "-C", str(other), "commit", "-q", "--allow-empty", "-m", "other"], check=True, capture_output=True, env=CLEAN_ENV)
    other_sha = subprocess.run(["git", "-C", str(other), "rev-parse", "HEAD"], check=True, capture_output=True, text=True, env=CLEAN_ENV).stdout.strip()
    src = tmp_path / "src"
    sha = make_git_repo(src)
    assert sha != other_sha
    root = make_root(tmp_path, qt="6.12.1", mesa=["26.3.2"])
    out = tmp_path / "VERSION"
    env = dict(CLEAN_ENV, GIT_DIR=str(other / ".git"))
    res = run_script(src, out, root, env=env)
    assert res.returncode == 0, res.stderr
    assert out.read_text().splitlines()[0] == f"taos_native_sha={sha}"


def test_no_git_repo_sha_unknown_exit_zero(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    root = make_root(tmp_path, qt="6.12.1", mesa=["26.3.2"])
    out = tmp_path / "VERSION"
    res = run_script(src, out, root)
    assert res.returncode == 0, res.stderr
    assert out.read_text() == "taos_native_sha=unknown\nqt=6.12.1\nmesa=26.3.2\n"


def test_no_qt_file_unknown(tmp_path: Path) -> None:
    src = tmp_path / "src"
    sha = make_git_repo(src)
    root = make_root(tmp_path, qt=None, mesa=["26.3.2"])
    out = tmp_path / "VERSION"
    res = run_script(src, out, root)
    assert res.returncode == 0, res.stderr
    assert out.read_text() == f"taos_native_sha={sha}\nqt=unknown\nmesa=26.3.2\n"


def test_two_libgallium_ambiguous(tmp_path: Path) -> None:
    src = tmp_path / "src"
    sha = make_git_repo(src)
    root = tmp_path / "root"
    lib = root / "usr" / "lib"
    lib.mkdir(parents=True)
    (lib / "libQt6Core.so.6.12.1").write_text("")
    (lib / "libgallium-26.3.2.so").write_text("")
    (lib / "libgallium-26.4.0.so").write_text("")
    out = tmp_path / "VERSION"
    res = run_script(src, out, root)
    assert res.returncode == 0, res.stderr
    assert out.read_text() == f"taos_native_sha={sha}\nqt=6.12.1\nmesa=ambiguous\n"


def test_two_qt_files_ambiguous(tmp_path: Path) -> None:
    src = tmp_path / "src"
    sha = make_git_repo(src)
    root = tmp_path / "root"
    lib = root / "usr" / "lib"
    lib.mkdir(parents=True)
    (lib / "libQt6Core.so.6.12.1").write_text("")
    (lib / "libQt6Core.so.6.11.1").write_text("")
    out = tmp_path / "VERSION"
    res = run_script(src, out, root)
    assert res.returncode == 0, res.stderr
    assert out.read_text() == f"taos_native_sha={sha}\nqt=ambiguous\nmesa=unknown\n"


def test_manifest_trap_version_is_a_bundle_path() -> None:
    # build-bundle.sh must write VERSION ($T/VERSION) before MANIFEST so the
    # manifest lists VERSION as a normal bundle path; install-bundle.sh reads
    # MANIFEST line by line and every line must be a file path.
    lines = BUNDLE.read_text().splitlines()
    invocations = [
        (i, line)
        for i, line in enumerate(lines)
        if line.strip() and not line.lstrip().startswith("#") and "write-version.sh" in line
    ]
    assert len(invocations) == 1, invocations
    idx, line = invocations[0]
    argv = shlex.split(line, posix=False)
    assert argv[-2:] == ['"$src"', '"$T/VERSION"'], argv
    # VERSION is inside the tree MANIFEST walks only because T is under stage.
    assert 'T=$stage$P' in [l.strip() for l in lines], "T must be $stage$P"
    manifest_idx = next(i for i, l in enumerate(lines) if '> "$T/MANIFEST"' in l)
    assert idx < manifest_idx, (idx, manifest_idx)
