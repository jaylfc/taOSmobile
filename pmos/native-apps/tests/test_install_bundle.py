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


def _make_three_outside_versions(tmp_path: Path) -> tuple[Path, Path, dict[str, str], dict[str, str]]:
    v1_outside = {
        "usr/local/bin/taos-messages": "#!/bin/sh\necho msg-v1\n",
        "usr/local/bin/taos-decisions": "#!/bin/sh\necho dec-v1\n",
        "usr/local/share/applications/my.taos.old.desktop": "old-desktop-v1\n",
    }
    v2_outside = {
        "usr/local/bin/taos-messages": "#!/bin/sh\necho msg-v2\n",
        "usr/local/bin/taos-decisions": "#!/bin/sh\necho dec-v2\n",
        "usr/local/share/applications/my.taos.new.desktop": "new-desktop-v2\n",
    }
    s1 = _make_stage(tmp_path / "s1", "aaa1111", extra_usr_local=v1_outside)
    s2 = _make_stage(tmp_path / "s2", "bbb2222", extra_usr_local=v2_outside)
    tb1 = _pack_tarball(s1, tmp_path / "v1.tar.gz")
    tb2 = _pack_tarball(s2, tmp_path / "v2.tar.gz")
    return tb1, tb2, v1_outside, v2_outside


def _assert_v1_intact(fake_root: Path, v1_outside: dict[str, str], v2_only: list[str]) -> None:
    assert "aaa1111" in (fake_root / "opt/taos/phone/VERSION").read_text()
    assert not (fake_root / "opt/taos/phone.new").exists()
    assert (fake_root / "usr/local/bin/taos-agents").read_text() == "#!/bin/sh\necho wrapper-aaa1111\n"
    for rel, body in v1_outside.items():
        assert (fake_root / rel).read_text() == body, f"corrupted v1 file: {rel}"
    for rel in v2_only:
        assert not (fake_root / rel).exists(), f"stale v2-only file left behind: {rel}"


def _write_install_shim(bin_dir: Path, mode: str, state_file: Path) -> Path:
    real_install = subprocess.check_output(["which", "install"], text=True).strip()
    bin_dir.mkdir(parents=True, exist_ok=True)
    shim = bin_dir / "install"
    # Modes:
    #   fail_new_1: fail on 1st call installing into fake_root/usr/local/
    #   fail_new_2: fail on 2nd call installing into fake_root/usr/local/
    #   fail_save:  fail on 2nd call saving into .prev-usr/
    #   hup_new_2:  send SIGHUP to install-bundle.sh on 2nd call installing into fake_root/usr/local/
    #   fail_first_2: fail on 2nd call during first install
    shim.write_text(
        f"""#!/bin/sh
mode="{mode}"
state="{state_file}"
real="{real_install}"
dst=""
for arg in "$@"; do dst="$arg"; done
count=0
if [ -f "$state" ]; then count=$(cat "$state"); fi
case "$mode:$dst" in
    fail_save:*/.prev-usr/*)
        count=$((count + 1)); echo "$count" > "$state"
        if [ "$count" -eq 2 ]; then echo "shim: save failed" >&2; exit 1; fi
        ;;
    fail_new_1:*/usr/local/*)
        case "$dst" in */.prev-usr/*) ;; *)
            count=$((count + 1)); echo "$count" > "$state"
            if [ "$count" -eq 1 ]; then echo "shim: new 1 failed" >&2; exit 1; fi
        ;; esac
        ;;
    fail_new_2:*/usr/local/*|fail_first_2:*/usr/local/*)
        case "$dst" in */.prev-usr/*) ;; *)
            count=$((count + 1)); echo "$count" > "$state"
            if [ "$count" -eq 2 ]; then echo "shim: new 2 failed" >&2; exit 1; fi
        ;; esac
        ;;
    hup_new_2:*/usr/local/*)
        case "$dst" in */.prev-usr/*) ;; *)
            count=$((count + 1)); echo "$count" > "$state"
            if [ "$count" -eq 2 ]; then
                target=$(ps -eo pid,comm,args | awk '$2 == "sh" && $4 ~ /install-bundle\.sh$/ {{print $1; exit}}')
                if [ -z "$target" ]; then
                    echo "shim: could not find install-bundle.sh pid" >&2
                    exit 99
                fi
                echo "shim: sending HUP to install-bundle.sh pid $target" >&2
                kill -HUP "$target"
                sleep 1
                exit 1
            fi
        ;; esac
        ;;
esac
exec "$real" "$@"
"""
    )
    shim.chmod(0o755)
    return shim


def _run_with_shim(args: list[str], *, fake_root: Path, shim_dir: Path | None = None, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["TAOS_INSTALL_ROOT"] = str(fake_root)
    if shim_dir is not None:
        env["PATH"] = f"{shim_dir}:{env.get('PATH', '')}"
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["sh", str(INSTALL), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=20,
        env=env,
    )


def test_shim_fail_new_first_outside_file(tmp_path: Path) -> None:
    fake_root = tmp_path / "root"
    tb1, tb2, v1_out, _ = _make_three_outside_versions(tmp_path)
    assert _run_with_shim([str(tb1)], fake_root=fake_root).returncode == 0
    shim_dir = tmp_path / "shim"
    _write_install_shim(shim_dir, "fail_new_1", tmp_path / "count")
    res = _run_with_shim([str(tb2)], fake_root=fake_root, shim_dir=shim_dir)
    assert res.returncode != 0
    _assert_v1_intact(fake_root, v1_out, ["usr/local/share/applications/my.taos.new.desktop"])


def test_shim_fail_new_second_outside_file(tmp_path: Path) -> None:
    fake_root = tmp_path / "root"
    tb1, tb2, v1_out, _ = _make_three_outside_versions(tmp_path)
    assert _run_with_shim([str(tb1)], fake_root=fake_root).returncode == 0
    shim_dir = tmp_path / "shim"
    _write_install_shim(shim_dir, "fail_new_2", tmp_path / "count")
    res = _run_with_shim([str(tb2)], fake_root=fake_root, shim_dir=shim_dir)
    assert res.returncode != 0
    _assert_v1_intact(fake_root, v1_out, ["usr/local/share/applications/my.taos.new.desktop"])


def test_shim_fail_while_saving_old_outside_files(tmp_path: Path) -> None:
    fake_root = tmp_path / "root"
    tb1, tb2, v1_out, _ = _make_three_outside_versions(tmp_path)
    assert _run_with_shim([str(tb1)], fake_root=fake_root).returncode == 0
    shim_dir = tmp_path / "shim"
    _write_install_shim(shim_dir, "fail_save", tmp_path / "count")
    res = _run_with_shim([str(tb2)], fake_root=fake_root, shim_dir=shim_dir)
    assert res.returncode != 0
    _assert_v1_intact(fake_root, v1_out, ["usr/local/share/applications/my.taos.new.desktop"])


def test_shim_sighup_during_install_rolls_back(tmp_path: Path) -> None:
    fake_root = tmp_path / "root"
    tb1, tb2, v1_out, _ = _make_three_outside_versions(tmp_path)
    assert _run_with_shim([str(tb1)], fake_root=fake_root).returncode == 0
    shim_dir = tmp_path / "shim"
    _write_install_shim(shim_dir, "hup_new_2", tmp_path / "count")
    res = _run_with_shim([str(tb2)], fake_root=fake_root, shim_dir=shim_dir)
    assert res.returncode != 0
    _assert_v1_intact(fake_root, v1_out, ["usr/local/share/applications/my.taos.new.desktop"])


def test_low_free_space_refuses_cleanly(tmp_path: Path) -> None:
    fake_root = tmp_path / "root"
    tb1, _, _, _ = _make_three_outside_versions(tmp_path)
    shim_dir = tmp_path / "dfshim"
    shim_dir.mkdir()
    df_shim = shim_dir / "df"
    df_shim.write_text("#!/bin/sh\necho 'Filesystem 1024-blocks Used Available Capacity Mounted on'\necho '/dev/fake 100000 90000 10000 90% /'\n")
    df_shim.chmod(0o755)
    res = _run_with_shim([str(tb1)], fake_root=fake_root, shim_dir=shim_dir)
    assert res.returncode != 0
    assert "free space" in res.stderr.lower() or "space" in res.stderr.lower(), res.stderr
    assert not (fake_root / "opt/taos/phone").exists()


def test_failed_first_install_cleans_up_everything(tmp_path: Path) -> None:
    fake_root = tmp_path / "root"
    tb1, _, v1_out, _ = _make_three_outside_versions(tmp_path)
    shim_dir = tmp_path / "shim"
    _write_install_shim(shim_dir, "fail_first_2", tmp_path / "count")
    res = _run_with_shim([str(tb1)], fake_root=fake_root, shim_dir=shim_dir)
    assert res.returncode != 0
    assert not (fake_root / "opt/taos/phone").exists()
    assert not (fake_root / "opt/taos/phone.new").exists()
    assert not (fake_root / "usr/local/bin/taos-agents").exists()
    for rel in v1_out:
        assert not (fake_root / rel).exists(), f"first-install leftover: {rel}"
