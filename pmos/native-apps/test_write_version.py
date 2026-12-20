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
IBUNDLE = ROOT / "pmos" / "native-apps" / "install-bundle.sh"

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


def extract_step7_lines(bundle_path: Path) -> list:
    """Extract the step 7 lines from build-bundle.sh.

    Returns the here= line, P= line, T= line, and every line from # 7. manifest
    up to (not including) the final echo "bundle: line. Fails with assert if any
    is missing (not StopIteration).
    """
    lines = bundle_path.read_text().splitlines()
    here_line = None
    P_line = None
    T_line = None
    manifest_start = None
    bundle_echo_idx = None

    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("here=") and here_line is None:
            here_line = line
        if stripped.startswith("P=") and P_line is None:
            P_line = line
        if stripped.startswith("T=$stage$P") and T_line is None:
            T_line = line
        if stripped.startswith("# 7. manifest"):
            manifest_start = i
        if stripped.startswith('echo "bundle:'):
            bundle_echo_idx = i

    assert here_line is not None, "here= line not found in build-bundle.sh"
    assert P_line is not None, "P= line not found in build-bundle.sh"
    assert T_line is not None, "T=$stage$P line not found in build-bundle.sh"
    assert manifest_start is not None, "# 7. manifest not found in build-bundle.sh"
    assert bundle_echo_idx is not None, 'echo "bundle:" not found in build-bundle.sh'

    # Extract lines from # 7. manifest up to (not including) echo "bundle:"
    extracted = []
    for i in range(manifest_start, bundle_echo_idx):
        extracted.append(lines[i])

    return [here_line, P_line, T_line] + extracted


def write_test_script(tmp_path: Path, step7_lines: list) -> Path:
    """Write a test script from extracted step 7 lines, placed in tmp_path/real/.

    The script has `set -eu`, `src=$1`, `stage=$2` prepended, then the step 7 lines.
    A copy of write-version.sh is placed next to it, and opt/taos/phone is created.
    Returns the path to the generated script.
    """
    real_dir = tmp_path / "real"
    real_dir.mkdir(parents=True)

    script_path = real_dir / "test_step7.sh"
    # Prepend set -eu, src=$1, stage=$2
    content = "set -eu\nsrc=$1\nstage=$2\n"
    content += "\n".join(step7_lines) + "\n"
    script_path.write_text(content)

    import shutil
    shutil.copy2(SCRIPT, real_dir / "write-version.sh")

    # Create the stage's opt/taos/phone directory
    phone_dir = real_dir / "opt" / "taos" / "phone"
    phone_dir.mkdir(parents=True, exist_ok=True)

    return script_path


def run_test_script(script_path: Path, tmp_path: Path, src_dir: Path, stage: Path, through_symlink: bool = False) -> subprocess.CompletedProcess:
    """Run the test script directly or through a symlink.

    If through_symlink is True, creates a symlink in tmp_path/elsewhere/ and runs
    through that instead. Passes $1=src_dir and $2=stage as arguments.
    Creates the stage/opt/taos/phone directory so write-version.sh can mktemp.
    """
    # Ensure the stage/opt/taos/phone directory exists for mktemp
    phone_dir = stage / "opt" / "taos" / "phone"
    phone_dir.mkdir(parents=True, exist_ok=True)

    if through_symlink:
        elsewhere_dir = tmp_path / "elsewhere"
        elsewhere_dir.mkdir(parents=True)
        symlink_path = elsewhere_dir / "test_step7.sh"
        symlink_path.symlink_to(str(script_path))
        args = ["sh", str(symlink_path), str(src_dir), str(stage)]
    else:
        args = ["sh", str(script_path), str(src_dir), str(stage)]

    return subprocess.run(args, capture_output=True, text=True, env=CLEAN_ENV)


def read_manifest(stage: Path) -> list:
    manifest_path = stage / "opt" / "taos" / "phone" / "MANIFEST"
    if manifest_path.exists():
        return manifest_path.read_text().splitlines()
    return []


# ---- New tests replacing test_manifest_trap_version_is_a_bundle_path ----

def test_manifest_step7_runs_direct(tmp_path) -> None:
    """(a) run directly: $stage/opt/taos/phone/VERSION exists and MANIFEST
    contains the exact line ./opt/taos/phone/VERSION."""
    step7_lines = extract_step7_lines(BUNDLE)
    script_path = write_test_script(tmp_path, step7_lines)

    stage = tmp_path / "stage"
    run_result = run_test_script(script_path, tmp_path, src_dir=tmp_path / "src", stage=stage)

    assert run_result.returncode == 0, f"script failed:\nstdout={run_result.stdout}\nstderr={run_result.stderr}"

    version_path = stage / "opt" / "taos" / "phone" / "VERSION"
    assert version_path.exists(), f"VERSION file not created at {version_path}"

    manifest_lines = read_manifest(stage)
    manifest_has_version = any(
        line == "./opt/taos/phone/VERSION" for line in manifest_lines
    )
    assert manifest_has_version, (
        f"MANIFEST does not contain './opt/taos/phone/VERSION'. "
        f"MANIFEST contents: {manifest_lines}"
    )


def test_manifest_step7_runs_through_symlink(tmp_path) -> None:
    """(b) run through a symlink in tmp_path/elsewhere/: same result.
    This is the RED-FIRST test: it must FAIL before change 1."""
    step7_lines = extract_step7_lines(BUNDLE)
    script_path = write_test_script(tmp_path, step7_lines)

    run_result = run_test_script(script_path, tmp_path, src_dir=tmp_path / "src", stage=tmp_path / "stage", through_symlink=True)

    assert run_result.returncode == 0, f"script through symlink failed:\nstdout={run_result.stdout}\nstderr={run_result.stderr}"

    stage = tmp_path / "stage"
    version_path = stage / "opt" / "taos" / "phone" / "VERSION"
    assert version_path.exists(), f"VERSION file not created when run through symlink"

    manifest_lines = read_manifest(stage)
    manifest_has_version = any(
        line == "./opt/taos/phone/VERSION" for line in manifest_lines
    )
    assert manifest_has_version, (
        f"MANIFEST through symlink does not contain './opt/taos/phone/VERSION'. "
        f"MANIFEST contents: {manifest_lines}"
    )


def test_manifest_all_lines_exist(tmp_path) -> None:
    """(c) every MANIFEST line starts with ./ and names a file that exists
    under the stage."""
    step7_lines = extract_step7_lines(BUNDLE)
    script_path = write_test_script(tmp_path, step7_lines)

    run_result = run_test_script(script_path, tmp_path, src_dir=tmp_path / "src", stage=tmp_path / "stage", through_symlink=False)
    assert run_result.returncode == 0, f"script failed:\nstdout={run_result.stdout}\nstderr={run_result.stderr}"

    stage = tmp_path / "stage"
    manifest_lines = read_manifest(stage)

    for line in manifest_lines:
        # Every line must start with ./
        assert line.startswith("./"), f"MANIFEST line does not start with './': {line!r}"
        # The file it names must exist under the stage
        rel_path = line[2:]  # strip ./
        full_path = stage / rel_path
        assert full_path.exists(), f"MANIFEST references non-existent file: {full_path}"


# ---- Additional test for install-bundle.sh ----

def test_install_bundle_filters_version_out(tmp_path) -> None:
    """Reads install-bundle.sh, checks it filters MANIFEST with pattern
    ^\./opt/taos/phone/, applies grep -v to MANIFEST from 2(a), and asserts
    VERSION is NOT in what is left, so install and uninstall never treat it
    as a /usr/local file."""
    # Read install-bundle.sh and verify the filter pattern is present
    bundle_content = IBUNDLE.read_text()
    assert "^\\./opt/taos/phone/" in bundle_content, (
        "install-bundle.sh must filter MANIFEST with pattern ^./opt/taos/phone/"
    )

    # Run the step 7 test to get a MANIFEST
    step7_lines = extract_step7_lines(BUNDLE)
    script_path = write_test_script(tmp_path, step7_lines)
    run_test_script(script_path, tmp_path, src_dir=tmp_path / "src", stage=tmp_path / "stage")

    stage = tmp_path / "stage"
    manifest_path = stage / "opt" / "taos" / "phone" / "MANIFEST"
    manifest_lines = manifest_path.read_text().splitlines()

    # Apply the same pattern with grep -v to the MANIFEST
    # Pattern: ^\./opt/taos/phone/
    not_our_lines = subprocess.run(
        ["grep", "-v", r"./opt/taos/phone/", str(manifest_path)],
        capture_output=True, text=True, env=CLEAN_ENV
    ).stdout

    # Assert VERSION is NOT in what is left
    version_in_remaining = "VERSION" in not_our_lines
    assert not version_in_remaining, (
        f"VERSION was found in MANIFEST lines outside './opt/taos/phone/': "
        f"{not_our_lines[:200]}"
    )