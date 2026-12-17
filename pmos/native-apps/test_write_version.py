#!/usr/bin/env python3
"""Tests for pmos/native-apps/write-version.sh (RED-FIRST: written before the script).

Run: python3 -m pytest -q -p no:cacheprovider pmos/native-apps
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPT = ROOT / "pmos" / "native-apps" / "write-version.sh"


def run_script(src: Path, out: Path, root: Path | None = None) -> subprocess.CompletedProcess:
    args = [str(SCRIPT), str(src), str(out)]
    if root is not None:
        args.append(str(root))
    return subprocess.run(args, capture_output=True, text=True)


def make_git_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    (path / "file").write_text("x\n")
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "t@t"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "t"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "add", "file"], check=True, capture_output=True)
    res = subprocess.run(["git", "-C", str(path), "commit", "-q", "-m", "base"], check=True, capture_output=True, text=True)
    sha = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    return sha


def make_root(tmp_path: Path, qt: str | None = "6.12.1", mesa: list[str] | None = None) -> Path:
    root = tmp_path / "root"
    lib = root / "usr" / "lib"
    lib.mkdir(parents=True)
    if qt:
        (lib / f"libQt6Core.so.{qt}").write_text("")
        (lib / "libQt6Core.so.6").symlink_to(f"libQt6Core.so.6.{qt}")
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


def test_manifest_trap_version_is_a_bundle_path(tmp_path: Path) -> None:
    # install-bundle.sh reads MANIFEST line by line (lines 14-41): every line must
    # be a file path. A non-path header line breaks install/uninstall. VERSION is
    # written to $T/VERSION so MANIFEST (step 7 of build-bundle.sh) lists it as
    # ./opt/taos/phone/VERSION, a normal bundle path handled like any other file
    # under $P.
    stage = tmp_path / "stage"
    phone = stage / "opt" / "taos" / "phone"
    phone.mkdir(parents=True)
    (phone / "VERSION").write_text("taos_native_sha=abc\nqt=6.12.1\nmesa=26.3.2\n")
    manifest = subprocess.run(
        ["sh", "-c", f"cd {stage} && find . -type f | sort"],
        capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    assert "./opt/taos/phone/VERSION" in manifest
    # install-bundle.sh's own path filter: lines starting with ./opt/taos/phone/
    # are bundle-internal (removed with rm -rf $P), everything else is /usr/local.
    filtered = subprocess.run(
        ["sh", "-c", "grep -v '^\\./opt/taos/phone/' | sed 's|^\\.||'"],
        input="\n".join(manifest) + "\n", capture_output=True, text=True, check=True,
    ).stdout.split()
    assert "opt/taos/phone/VERSION" not in filtered
