"""Tests for the single setuid PIN grace helper, parser, and PAM files (tsk-mxpykp)."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
PIN_GRACE_DIR = REPO / "pmos" / "kwin" / "pin-grace"
PAM_DIR = REPO / "pmos" / "kwin" / "etc" / "pam.d"


def test_pin_grace_c_build_and_unit_suite(tmp_path):
    """Build production binary + test binary with -Werror and run all C tests."""
    if shutil.which("cc") is None and shutil.which("gcc") is None:
        pytest.skip("no C compiler available")
    work = tmp_path / "pin-grace"
    shutil.copytree(PIN_GRACE_DIR, work)
    res = subprocess.run(
        ["make", "test"],
        cwd=work,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert "PASS:" in res.stdout
    assert (work / "taos-pin-grace").is_file()


def test_pam_files_match_full_kde_and_base_password_stacks():
    """Verify full /etc/pam.d/kde, /etc/pam.d/base-password, and taos-pin-grace."""
    svc_lines = [
        line.strip()
        for line in (PAM_DIR / "taos-pin-grace").read_text().splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert svc_lines == [
        "auth required pam_unix.so nodelay",
        "account required pam_unix.so",
    ]

    kde_lines = [
        " ".join(line.split())
        for line in (PAM_DIR / "kde").read_text().splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert kde_lines == [
        "auth required pam_nologin.so",
        "auth required pam_env.so",
        "auth [success=2 default=ignore] pam_unix.so",
        "auth optional pam_exec.so quiet /usr/libexec/taos-pin-grace clear",
        "auth requisite pam_deny.so",
        "auth optional pam_exec.so quiet expose_authtok /usr/libexec/taos-pin-grace record",
        "-auth optional pam_gnome_keyring.so",
        "-auth optional pam_kwallet5.so",
        "auth required pam_permit.so",
        "account include base-account",
        "password include base-password",
        "session include base-session",
    ]

    pw_lines = [
        " ".join(line.split())
        for line in (PAM_DIR / "base-password").read_text().splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert "password optional pam_exec.so quiet /usr/libexec/taos-pin-grace clear" in pw_lines
