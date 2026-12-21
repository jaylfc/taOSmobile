#!/usr/bin/env python3
"""Tests for pmos/native-apps/write-shell-env.sh (RED-FIRST: written before the script).

Run: python3 -m pytest -q -p no:cacheprovider pmos/native-apps
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPT = ROOT / "pmos" / "native-apps" / "write-shell-env.sh"
INSTALL = ROOT / "pmos" / "native-apps" / "install-bundle.sh"

HEADER = (
    "# /etc/taos/shell.env: written by taOSmobile pmos/native-apps/install-bundle.sh.\n"
    "# Sourced by the /usr/local/bin/taos-* app wrappers, and by taos-shell-session when the taOS desktop shell is installed.\n"
    "# Reinstalling keeps every KEY=value line below; change values, not this header.\n"
)

URL_GOOD = "https://controller.example:6969"


def run_env(file: Path, *extra: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    args = [str(SCRIPT), str(file), *extra]
    return subprocess.run(args, capture_output=True, text=True, env=env)


def test_missing_file_no_flag_warns_and_writes_phone_chrome(tmp_path: Path) -> None:
    file = tmp_path / "shell.env"
    res = run_env(file)
    assert res.returncode == 0, res.stderr
    assert file.read_text() == HEADER + "TAOS_PHONE_CHROME=1\n"
    assert (
        "write-shell-env: no TAOS_URL yet: the apps have no controller until pairing sets it (or rerun with --controller-url)"
        in res.stderr
    )


def test_missing_parent_directory_is_created(tmp_path: Path) -> None:
    file = tmp_path / "does-not-exist" / "shell.env"
    res = run_env(file, "--controller-url", URL_GOOD)
    assert res.returncode == 0, res.stderr
    assert file.read_text() == HEADER + "TAOS_PHONE_CHROME=1\n" + f"TAOS_URL={URL_GOOD}\n"


def test_handset_12_16_fixture_keeps_the_two_keys_drops_comments(tmp_path: Path) -> None:
    file = tmp_path / "shell.env"
    file.write_text(
        "# taOS native apps on this phone (N2, 12-16). Sourced by /usr/local/bin/taos-* app wrappers only.\n"
        "# Jay 12-16: all apps follow the ACTIVE controller; on this phone that is the Pi.\n"
        "TAOS_URL=https://controller.example\n"
        "TAOS_PHONE_CHROME=1\n"
    )
    res = run_env(file)
    assert res.returncode == 0, res.stderr
    assert file.read_text() == (
        HEADER + "TAOS_URL=https://controller.example\nTAOS_PHONE_CHROME=1\n"
    )
    assert "wrappers only" not in file.read_text()


def test_unknown_key_kept_byte_for_byte_blank_and_comment_dropped(tmp_path: Path) -> None:
    file = tmp_path / "shell.env"
    file.write_text('FOO="a b"\n\n# stray comment in the middle\nTAOS_PHONE_CHROME=1\nTAOS_URL=https://controller.example\n')
    res = run_env(file)
    assert res.returncode == 0, res.stderr
    assert file.read_text() == (
        HEADER + 'FOO="a b"\nTAOS_PHONE_CHROME=1\nTAOS_URL=https://controller.example\n'
    )


def test_phone_chrome_normalized_in_place_and_deduped(tmp_path: Path) -> None:
    file = tmp_path / "shell.env"
    file.write_text("BAR=2\nTAOS_PHONE_CHROME=0\nTAOS_URL=https://controller.example\n")
    res = run_env(file)
    assert res.returncode == 0, res.stderr
    assert file.read_text() == (
        HEADER + "BAR=2\nTAOS_PHONE_CHROME=1\nTAOS_URL=https://controller.example\n"
    )

    file.write_text("TAOS_PHONE_CHROME=0\nTAOS_PHONE_CHROME=1\nTAOS_URL=https://controller.example\n")
    res = run_env(file)
    assert res.returncode == 0, res.stderr
    assert file.read_text() == (
        HEADER + "TAOS_PHONE_CHROME=1\nTAOS_URL=https://controller.example\n"
    )
    assert file.read_text().count("TAOS_PHONE_CHROME=") == 1


def test_controller_url_replaces_in_place_appends_when_absent_kept_without_flag(tmp_path: Path) -> None:
    file = tmp_path / "shell.env"
    file.write_text("TAOS_URL=https://old.example\nTAOS_PHONE_CHROME=1\n")
    res = run_env(file, "--controller-url", URL_GOOD)
    assert res.returncode == 0, res.stderr
    assert file.read_text() == (
        HEADER + f"TAOS_URL={URL_GOOD}\nTAOS_PHONE_CHROME=1\n"
    )

    file.write_text("TAOS_PHONE_CHROME=1\n")
    res = run_env(file, "--controller-url", URL_GOOD)
    assert res.returncode == 0, res.stderr
    assert file.read_text() == (
        HEADER + f"TAOS_PHONE_CHROME=1\nTAOS_URL={URL_GOOD}\n"
    )

    file.write_text("TAOS_URL=https://keeper.example\nTAOS_PHONE_CHROME=1\n")
    res = run_env(file)
    assert res.returncode == 0, res.stderr
    assert file.read_text() == (
        HEADER + "TAOS_URL=https://keeper.example\nTAOS_PHONE_CHROME=1\n"
    )


def test_bad_urls_exit_two_and_leave_file_byte_identical(tmp_path: Path) -> None:
    file = tmp_path / "shell.env"
    file.write_text("TAOS_URL=https://keeper.example\nTAOS_PHONE_CHROME=1\n")
    before = file.read_bytes()
    bad = [
        "https://bad example",
        'https://bad"quote',
        "$(id)",
        "https://bad`tick",
        "https://bad\nurl",
        "ftp://x",
        "",
    ]
    for url in bad:
        res = run_env(file, "--controller-url", url)
        assert res.returncode == 2, (url, res.returncode, res.stderr)
        assert res.stderr, url
        assert file.read_bytes() == before, url


def test_idempotent_mode_0644_no_temp_left(tmp_path: Path) -> None:
    file = tmp_path / "shell.env"
    file.write_text("TAOS_URL=https://controller.example\nTAOS_PHONE_CHROME=1\n")
    res1 = run_env(file, "--controller-url", URL_GOOD)
    assert res1.returncode == 0, res1.stderr
    first = file.read_bytes()
    res2 = run_env(file, "--controller-url", URL_GOOD)
    assert res2.returncode == 0, res2.stderr
    assert file.read_bytes() == first
    assert file.stat().st_mode & 0o777 == 0o644
    leftovers = [p for p in tmp_path.iterdir() if p.name.startswith(".write-shell-env.")]
    assert not leftovers, leftovers


def test_write_shell_env_failed_mv_leaves_no_temp(tmp_path: Path) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = bindir / "mv"
    stub.write_text(
        "#!/bin/sh\n"
        "for a in \"$@\"; do\n"
        "    printf '%s\\0' \"$a\" >> '" + str(tmp_path / "mv.log") + "'\n"
        "done\n"
        "exit 1\n"
    )
    stub.chmod(0o755)
    file = tmp_path / "shell.env"
    file.write_text("TAOS_URL=https://keeper.example\n")
    before = file.read_bytes()
    env = dict(os.environ)
    env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
    res = run_env(file, "--controller-url", "https://controller.example", env=env)
    assert res.returncode != 0, res
    leftovers = [p for p in tmp_path.iterdir() if p.name.startswith(".write-shell-env.")]
    assert not leftovers, leftovers
    assert file.read_bytes() == before
    mvlog = tmp_path / "mv.log"
    assert mvlog.exists(), "mv.log missing: the failing mv was never reached"
    raw = mvlog.read_bytes()
    assert raw.endswith(b"\0"), raw
    argv_lines = raw.split(b"\0")[:-1]
    # log each argv element NUL-separated so a path with a space cannot split
    assert len(argv_lines) == 2, raw
    src, dst = (part.decode() for part in argv_lines)
    assert src.startswith(str(tmp_path / ".write-shell-env.")), raw
    assert dst == str(file), raw


def run_install(stage: Path, *extra: str) -> subprocess.CompletedProcess:
    args = [str(INSTALL), str(stage), *extra]
    return subprocess.run(args, capture_output=True, text=True)


def test_install_bundle_uninstall_branch_touches_no_shell_env(tmp_path: Path) -> None:
    text = INSTALL.read_text()
    start_marker = 'if [ "${1:-}" = "--uninstall" ]; then'
    assert start_marker in text, start_marker
    start = text.index(start_marker)
    m = re.search(r"\n[ \t]*fi\b", text[start:])
    assert m, "uninstall branch is not closed by a fi line"
    fi = start + m.start() + 1  # index of the closing fi
    assert "exit 0" in text[start:fi], "uninstall branch has no exit 0 before fi"
    end = text.rindex("exit 0", start, fi)
    assert end > start
    branch = text[start:end]
    for line in branch.splitlines():
        stripped = line.lstrip()
        if stripped and not stripped.startswith("#"):
            assert "shell.env" not in line, line


def test_install_bundle_bad_args_exit_two_before_bundle_check(tmp_path: Path) -> None:
    stage = tmp_path / "stage"
    stage.mkdir()  # no bundle: [ -r "$stage$P/MANIFEST" ] would exit 1
    cases = [
        ("--controller-url", ""),
        ("--controller-url=https://controller.example",),
        ("--bogus",),
    ]
    for extra in cases:
        res = run_install(stage, *extra)
        assert res.returncode == 2, (extra, res.returncode, res.stderr)
        assert res.stderr, extra


def test_install_bundle_write_env_before_copy(tmp_path: Path) -> None:
    text = INSTALL.read_text()
    assert "write-shell-env.sh" in text
    assert 'rm -rf "$P.new"' in text
    write_idx = text.index('$here/write-shell-env.sh')
    copy_idx = text.index('rm -rf "$P.new"')
    assert write_idx < copy_idx, ("write-shell-env.sh", 'rm -rf "$P.new"')


def test_write_shell_env_two_taos_urls_with_flag_leave_one(tmp_path: Path) -> None:
    file = tmp_path / "shell.env"
    file.write_text(
        "TAOS_URL=https://first.example\nTAOS_URL=https://second.example\nTAOS_PHONE_CHROME=1\n"
    )
    res = run_env(file, "--controller-url", URL_GOOD)
    assert res.returncode == 0, res.stderr
    text = file.read_text()
    assert text.count("TAOS_URL=") == 1, text
    assert text.startswith(HEADER + f"TAOS_URL={URL_GOOD}\n"), text


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores 0555")
def test_write_shell_env_readonly_directory_no_temp_left(tmp_path: Path) -> None:
    directory = tmp_path / "ro"
    directory.mkdir()
    file = directory / "shell.env"
    file.write_text("TAOS_URL=https://keeper.example\nTAOS_PHONE_CHROME=1\n")
    directory.chmod(0o555)
    try:
        res = run_env(file, "--controller-url", URL_GOOD)
        assert res.returncode != 0, res
        leftovers = [p for p in directory.iterdir() if p.name.startswith(".write-shell-env.")]
        assert not leftovers, leftovers
    finally:
        directory.chmod(0o755)
