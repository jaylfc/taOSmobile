"""The package key installer and the device helpers for building in a container.

Run: python3 -m pytest -q -p no:cacheprovider pmos/packages/test_packages.py
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
INSTALL = HERE / "install-package-key.sh"
KEY = "taos-mobile@local-6b2c25de.rsa.pub"


def _install(root: Path, *args: str, script: Path = INSTALL) -> subprocess.CompletedProcess:
    return subprocess.run(["sh", str(script), *args], env={**os.environ, "ROOT": str(root)},
                          capture_output=True, text=True, timeout=20)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    keys = tmp_path / "root/etc/apk/keys"
    keys.mkdir(parents=True)
    (keys / "alpine.rsa.pub").write_text("stock\n")
    return tmp_path / "root"


def _keys(root: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in (root / "etc/apk/keys").iterdir()}


def test_install_twice_then_uninstall_leaves_the_stock_key(root):
    want = {"alpine.rsa.pub": b"stock\n", KEY: (HERE / KEY).read_bytes()}
    for _ in range(2):
        r = _install(root)
        assert r.returncode == 0 and "PASS" in r.stdout, r.stderr
        assert _keys(root) == want
    assert (root / "etc/apk/keys" / KEY).stat().st_mode & 0o777 == 0o644
    r = _install(root, "--uninstall")
    assert r.returncode == 0, r.stderr
    assert _keys(root) == {"alpine.rsa.pub": b"stock\n"}


def test_a_wrong_or_missing_key_or_an_unknown_option_changes_nothing(root, tmp_path):
    before = _keys(root)
    assert _install(root, "--remove").returncode == 64
    src = tmp_path / "src"
    src.mkdir()
    (src / INSTALL.name).write_text(INSTALL.read_text())
    r = _install(root, script=src / INSTALL.name)
    assert r.returncode == 1 and "is missing" in r.stderr
    good = (HERE / KEY).read_text()
    lines = good.splitlines(keepends=True)
    for wrong in ("", good + "\n", lines[0] + lines[2] + lines[1] + "".join(lines[3:])):
        (src / KEY).write_text(wrong)
        r = _install(root, script=src / INSTALL.name)
        assert r.returncode == 1 and "wrong fingerprint" in r.stderr
        assert _keys(root) == before


def test_no_apk_key_folder_is_a_failure(tmp_path):
    r = _install(tmp_path)
    assert r.returncode == 1 and "FAIL" in r.stderr


def test_one_key_name_everywhere_and_no_private_half():
    assert [p.name for p in HERE.glob("*.rsa*")] == [KEY]
    for name in ("install-package-key.sh", "README.md"):
        assert set(re.findall(r"taos-mobile@local-\w+\.rsa\.pub", (HERE / name).read_text())) == {KEY}


def test_no_install_step_skips_the_signature():
    files = [p for p in (REPO / "pmos").rglob("*") if p.is_file() and (p.suffix in (".md", ".sh") or "bin" in p.parts)]
    assert len(files) > 50
    for p in files:
        for line in p.read_text(errors="replace").splitlines():
            words = line.split()
            assert not {"apk", "--allow-untrusted"} <= set(words), f"{p}: {line}"


def test_build_script_refuses_before_it_needs_root(tmp_path):
    def run(*args):
        r = subprocess.run(["sh", str(HERE / "pmb-in-container.sh"), *args], capture_output=True, text=True, timeout=20)
        return r.returncode, r.stderr
    assert run()[0] == 64
    assert run(str(tmp_path), str(tmp_path), "build")[0] == 1  # no pmbootstrap there
    (tmp_path / "pmb").mkdir()
    rc, err = run(str(tmp_path), str(tmp_path), "build")
    assert rc == 1 and "must be mode 0700 and owned by uid 100000" in err


def _shim(tmp_path: Path, name: str, *args: str) -> tuple[int, str]:
    log = tmp_path / "mount.log"
    fake = tmp_path / "bin/mount"
    fake.parent.mkdir(exist_ok=True)
    fake.write_text(f'#!/bin/sh\necho "$@" >> {log}\n')
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{fake.parent}:{os.environ['PATH']}"}
    r = subprocess.run(["sh", str(HERE / "shim" / name), *args], env=env, capture_output=True, timeout=20)
    return r.returncode, log.read_text() if log.exists() else ""


def test_mknod_binds_only_the_known_nodes(tmp_path):
    dev = tmp_path / "dev"
    dev.mkdir()
    os.chmod(dev, 0o1777)
    assert _shim(tmp_path, "mknod", f"{dev}/kvm", "c", "10", "232") == (1, "")
    assert dev.stat().st_mode & 0o7777 == 0o1777 and not list(dev.iterdir())  # refused: nothing changed
    assert _shim(tmp_path, "mknod", f"{dev}/null", "c", "1", "3") == (0, f"--bind /dev/null {dev}/null\n")
    assert dev.stat().st_mode & 0o7777 == 0o755  # sticky: the kernel would refuse writes to the node
    assert _shim(tmp_path, "mknod", f"{dev}/ptmx", "c", "5", "2")[0] == 0
    assert os.readlink(dev / "ptmx") == "pts/ptmx"
    for bad in (("null", "c", "1", "5"), ("sda", "b", "8", "0"), ("kvm", "c", "10", "232")):
        rc, log = _shim(tmp_path, "mknod", f"{dev}/{bad[0]}", *bad[1:])
        assert rc == 1 and log.count("\n") == 1, bad


def test_chmod_skips_only_a_device_that_has_the_mode(tmp_path):
    f = tmp_path / "f"
    f.write_text("x")
    assert _shim(tmp_path, "chmod", "640", str(f))[0] == 0
    assert f.stat().st_mode & 0o777 == 0o640
    assert _shim(tmp_path, "chmod", "666", "/dev/null")[0] == 0
    if os.geteuid() != 0:
        assert _shim(tmp_path, "chmod", "600", "/dev/null")[0] != 0
