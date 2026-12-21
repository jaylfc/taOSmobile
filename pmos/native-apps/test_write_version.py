#!/usr/bin/env python3
"""Tests for pmos/native-apps/write-version.sh (RED-FIRST: written before the script).

Run: python3 -m pytest -q -p no:cacheprovider pmos/native-apps
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPT = ROOT / "pmos" / "native-apps" / "write-version.sh"
BUNDLE = ROOT / "pmos" / "native-apps" / "build-bundle.sh"
INSTALL = ROOT / "pmos" / "native-apps" / "install-bundle.sh"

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


def test_no_git_native_rev_valid(tmp_path: Path) -> None:
    # No git repo, but NATIVE_REV file with a valid sha: should be used.
    src = tmp_path / "src"
    src.mkdir()
    (src / "NATIVE_REV").write_text("67aa3c8ee\n")
    root = make_root(tmp_path, qt="6.12.1", mesa=["26.3.2"])
    out = tmp_path / "VERSION"
    res = run_script(src, out, root)
    assert res.returncode == 0, res.stderr
    assert out.read_text() == "taos_native_sha=67aa3c8ee\nqt=6.12.1\nmesa=26.3.2\n"


def test_no_git_native_rev_junk(tmp_path: Path) -> None:
    # No git repo, NATIVE_REV with junk content: should fall back to unknown.
    src = tmp_path / "src"
    src.mkdir()
    (src / "NATIVE_REV").write_text("not a sha\n")
    root = make_root(tmp_path, qt="6.12.1", mesa=["26.3.2"])
    out = tmp_path / "VERSION"
    res = run_script(src, out, root)
    assert res.returncode == 0, res.stderr
    assert out.read_text() == "taos_native_sha=unknown\nqt=6.12.1\nmesa=26.3.2\n"


def test_git_and_native_rev_different_sha_wins(tmp_path: Path) -> None:
    # Git repo exists AND NATIVE_REV has a different sha: git HEAD wins.
    src = tmp_path / "src"
    sha = make_git_repo(src)
    (src / "NATIVE_REV").write_text("deadbeef1234\n")
    root = make_root(tmp_path, qt="6.12.1", mesa=["26.3.2"])
    out = tmp_path / "VERSION"
    res = run_script(src, out, root)
    assert res.returncode == 0, res.stderr
    assert out.read_text() == f"taos_native_sha={sha}\nqt=6.12.1\nmesa=26.3.2\n"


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


def step7_lines() -> list[str]:
    """The real build-bundle.sh text that writes VERSION and MANIFEST: the here=, P= and T= lines,
    then everything from '# 7. manifest' up to the final echo."""
    lines = BUNDLE.read_text().splitlines()

    def index_of(prefix: str) -> int:
        found = [i for i, l in enumerate(lines) if l.startswith(prefix)]
        assert len(found) == 1, f"build-bundle.sh: expected one line starting {prefix!r}, got {len(found)}"
        return found[0]

    picked = [lines[index_of(p)] for p in ("here=", "P=", "T=")]
    return picked + lines[index_of("# 7. manifest"):index_of('echo "bundle:')]


def run_step7(tmp_path: Path, through_symlink: bool = False) -> tuple[Path, list[str]]:
    """Run step 7 beside a copy of write-version.sh; return the stage and the MANIFEST lines."""
    real = tmp_path / "real"
    real.mkdir()
    script = real / "step7.sh"
    script.write_text("\n".join(["set -eu", "src=$1", "stage=$2", *step7_lines()]) + "\n")
    shutil.copy2(SCRIPT, real / "write-version.sh")
    if through_symlink:
        link = tmp_path / "elsewhere" / "step7.sh"
        link.parent.mkdir()
        link.symlink_to(script)
        script = link
    src = tmp_path / "src"
    make_git_repo(src)
    stage = tmp_path / "stage"
    (stage / "opt" / "taos" / "phone").mkdir(parents=True)
    res = subprocess.run(["sh", str(script), str(src), str(stage)], capture_output=True, text=True, env=CLEAN_ENV)
    assert res.returncode == 0, res.stderr
    return stage, (stage / "opt" / "taos" / "phone" / "MANIFEST").read_text().splitlines()


def test_version_is_written_and_listed_in_the_manifest(tmp_path: Path) -> None:
    stage, manifest = run_step7(tmp_path)
    assert (stage / "opt/taos/phone/VERSION").is_file()
    assert "./opt/taos/phone/VERSION" in manifest


def test_build_bundle_finds_write_version_through_a_symlink(tmp_path: Path) -> None:
    stage, manifest = run_step7(tmp_path, through_symlink=True)
    assert (stage / "opt/taos/phone/VERSION").is_file()
    assert "./opt/taos/phone/VERSION" in manifest


def test_every_manifest_line_names_a_file_in_the_stage(tmp_path: Path) -> None:
    # install-bundle.sh reads MANIFEST line by line, so a line that is not a path breaks it.
    stage, manifest = run_step7(tmp_path)
    assert manifest
    for line in manifest:
        assert line.startswith("./") and (stage / line).is_file(), line


def test_install_bundle_never_treats_version_as_a_system_file(tmp_path: Path) -> None:
    # install-bundle.sh copies or removes what is left after this filter, outside the bundle directory.
    pattern = r"^\./opt/taos/phone/"
    assert f'grep -v "{pattern}"' in INSTALL.read_text()
    _, manifest = run_step7(tmp_path)
    wrapper = "./usr/local/bin/taos-example"
    res = subprocess.run(["grep", "-v", pattern], input="\n".join([*manifest, wrapper]) + "\n", capture_output=True, text=True)
    assert res.stdout.splitlines() == [wrapper]
