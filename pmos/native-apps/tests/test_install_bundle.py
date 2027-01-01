"""Tests for pmos/native-apps/install-bundle.sh (checksum, upgrade, rollback, failure recovery)."""

from __future__ import annotations

import hashlib
import os
import subprocess
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
INSTALL = HERE / "install-bundle.sh"


def _make_stage(
    root: Path,
    version: str,
    *,
    extra_usr_local: dict[str, str] | None = None,
    missing_from_stage: list[str] | None = None,
) -> Path:
    stage = root
    phone = stage / "opt/taos/phone"
    (phone / "apps/bin").mkdir(parents=True, exist_ok=True)
    (stage / "usr/local/bin").mkdir(parents=True, exist_ok=True)
    (phone / "VERSION").write_text(f"taos_native_sha={version}\nqt=6.12.1\nmesa=26.3.0\n")
    (phone / "PACKAGES").write_text("qt6-qtbase-6.12.1-r0\nmesa-26.3.0-r0\n")
    bin_file = phone / "apps/bin/taos-agents"
    bin_file.write_text(f"#!/bin/sh\necho {version}\n")
    bin_file.chmod(0o755)
    wrapper = stage / "usr/local/bin/taos-agents"
    wrapper.write_text(f"#!/bin/sh\necho wrapper-{version}\n")
    wrapper.chmod(0o755)
    if extra_usr_local:
        for rel, body in extra_usr_local.items():
            p = stage / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body)
            p.chmod(0o755 if rel.startswith("usr/local/bin/") else 0o644)
    entries = sorted(
        f"./{p.relative_to(stage)}"
        for p in stage.rglob("*")
        if p.is_file() and p.name != "MANIFEST"
    )
    if missing_from_stage:
        for rel in missing_from_stage:
            entries.append(f"./{rel}")
        entries.sort()
    (phone / "MANIFEST").write_text("\n".join(entries) + "\n")
    return stage


def _pack_tarball(stage: Path, out: Path) -> Path:
    with tarfile.open(out, "w:gz") as tf:
        tf.add(stage / "opt", arcname="opt")
        tf.add(stage / "usr", arcname="usr")
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    (out.with_name(out.name + ".sha256")).write_text(f"{digest}  {out.name}\n")
    return out


def _run_install(
    args: list[str],
    *,
    fake_root: Path,
    script: Path = INSTALL,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["TAOS_INSTALL_ROOT"] = str(fake_root)
    return subprocess.run(
        ["sh", str(script), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=20,
        env=env,
    )


def _patch_script_for_fake_root(src: Path, dst: Path, fake_root: Path) -> Path:
    """Only used to test unmodified 9d3300a scripts without root privileges."""
    text = src.read_text()
    text = text.replace('"$stage$P/', '"$stage/opt/taos/phone/')
    text = text.replace('"$stage$P"', '"$stage/opt/taos/phone"')
    text = text.replace('P=/opt/taos/phone', f'P={fake_root}/opt/taos/phone')
    text = text.replace('mkdir -p /opt/taos', f'mkdir -p {fake_root}/opt/taos')
    text = text.replace('rmdir /opt/taos', f'rmdir {fake_root}/opt/taos')
    text = text.replace('/etc/taos/shell.env', f'{fake_root}/etc/taos/shell.env')
    text = text.replace('chown -R root:root', 'true')
    text = text.replace('if [ -e "$f" ]', f'if [ -e "{fake_root}$f" ]')
    text = text.replace('"$stage$f" "$f"', f'"$stage$f" "{fake_root}$f"')
    text = text.replace(r'grep -v "^\./opt/taos/phone/"', r'grep -v "^\./opt/taos/phone/"')
    text = text.replace('here=$(dirname "$(readlink -f "$0")")', f'here="{HERE}"')
    dst.write_text(text)
    dst.chmod(0o755)
    return dst


def test_wrong_sha256_fails_and_changes_nothing(tmp_path: Path) -> None:
    fake_root = tmp_path / "root"
    s1 = _make_stage(tmp_path / "s1", "aaa1111")
    tb = _pack_tarball(s1, tmp_path / "bundle-v1.tar.gz")
    sha_file = tb.with_name(tb.name + ".sha256")
    sha_file.write_text("0" * 64 + f"  {tb.name}\n")

    res = _run_install([str(tb)], fake_root=fake_root)
    assert res.returncode != 0
    assert not (fake_root / "opt/taos/phone").exists()


def test_install_upgrade_rollback_and_stale_cleanup(tmp_path: Path) -> None:
    fake_root = tmp_path / "root"
    s1 = _make_stage(
        tmp_path / "s1",
        "aaa1111",
        extra_usr_local={"usr/local/share/applications/my.taos.old.desktop": "old\n"},
    )
    tb1 = _pack_tarball(s1, tmp_path / "bundle-v1.tar.gz")

    r1 = _run_install([str(tb1)], fake_root=fake_root)
    assert r1.returncode == 0, r1.stderr
    assert "aaa1111" in (fake_root / "opt/taos/phone/VERSION").read_text()
    assert (fake_root / "usr/local/share/applications/my.taos.old.desktop").exists()

    s2 = _make_stage(
        tmp_path / "s2",
        "bbb2222",
        extra_usr_local={"usr/local/share/applications/my.taos.new.desktop": "new\n"},
    )
    tb2 = _pack_tarball(s2, tmp_path / "bundle-v2.tar.gz")

    r2 = _run_install([str(tb2)], fake_root=fake_root)
    assert r2.returncode == 0, r2.stderr
    assert "bbb2222" in (fake_root / "opt/taos/phone/VERSION").read_text()
    assert (fake_root / "opt/taos/phone.prev/VERSION").exists()
    assert "aaa1111" in (fake_root / "opt/taos/phone.prev/VERSION").read_text()
    assert not (fake_root / "usr/local/share/applications/my.taos.old.desktop").exists()
    assert (fake_root / "usr/local/share/applications/my.taos.new.desktop").exists()

    rb = _run_install(["--rollback"], fake_root=fake_root)
    assert rb.returncode == 0, rb.stderr
    assert "aaa1111" in (fake_root / "opt/taos/phone/VERSION").read_text()
    assert (fake_root / "usr/local/share/applications/my.taos.old.desktop").exists()
    assert not (fake_root / "usr/local/share/applications/my.taos.new.desktop").exists()


def test_halfway_broken_install_leaves_previous_version_intact(tmp_path: Path) -> None:
    fake_root = tmp_path / "root"
    s1 = _make_stage(
        tmp_path / "s1",
        "aaa1111",
        extra_usr_local={"usr/local/share/applications/my.taos.old.desktop": "old\n"},
    )
    tb1 = _pack_tarball(s1, tmp_path / "bundle-v1.tar.gz")

    script = INSTALL
    if os.environ.get("TAOS_TEST_LEGACY_INSTALL_SCRIPT") == "1":
        script = _patch_script_for_fake_root(INSTALL, tmp_path / "install-legacy.sh", fake_root)

    r1 = _run_install([str(tb1)], fake_root=fake_root, script=script)
    assert r1.returncode == 0, r1.stderr
    assert "aaa1111" in (fake_root / "opt/taos/phone/VERSION").read_text()

    # MANIFEST claims usr/local/bin/taos-missing exists, but the file is absent from the stage.
    s2 = _make_stage(
        tmp_path / "s2",
        "bbb2222",
        missing_from_stage=["usr/local/bin/taos-missing"],
    )
    tb2 = _pack_tarball(s2, tmp_path / "bundle-v2.tar.gz")

    r2 = _run_install([str(tb2)], fake_root=fake_root, script=script)
    assert r2.returncode != 0
    assert "aaa1111" in (fake_root / "opt/taos/phone/VERSION").read_text(), (
        "halfway-broken install replaced the working previous version!"
    )
    assert (fake_root / "usr/local/bin/taos-agents").read_text() == "#!/bin/sh\necho wrapper-aaa1111\n"
    assert (fake_root / "usr/local/share/applications/my.taos.old.desktop").exists()
