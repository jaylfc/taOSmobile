"""Static checks for the r9 crash-trace kernel config fragment."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
FRAGMENT = HERE / "config-r9-crash-trace.fragment"
OLD_DIFF = HERE / "config-r9-crash-trace.diff"
DTS_PATCH = HERE / "0004-arm64-dts-qcom-sm7325-nothing-spacewar-ramoops.patch"
README = HERE / "README.md"
FIXTURES = HERE / "fixtures"
CONFIG_FIXTURE = FIXTURES / "config-postmarketos-qcom-sc7280.fragment"
DTS_FIXTURE = FIXTURES / "spacewar-reserved-memory.dts"
REGIONS_FIXTURE = FIXTURES / "spacewar-reserved-memory-regions.json"

OPTIONS = [
    "CONFIG_NETCONSOLE",
    "CONFIG_NETCONSOLE_DYNAMIC",
    "CONFIG_PSTORE",
    "CONFIG_PSTORE_RAM",
    "CONFIG_PSTORE_CONSOLE",
    "CONFIG_PSTORE_PMSG",
]

KCONFIG_LINE = re.compile(r"^(CONFIG_[A-Z0-9_]+)=(y|m|n|\"[^\"]*\"|[0-9]+)\s*$")
KCONFIG_NOT_SET = re.compile(r"^# (CONFIG_[A-Z0-9_]+) is not set\s*$")


def parse_fragment(text):
    """Parse a kconfig fragment into an ordered list of (kind, name, value).

    kind is 'set' for CONFIG_X=value lines, 'unset' for '# CONFIG_X is not set'.
    Comment/blank lines are ignored. Malformed lines raise ValueError.
    """
    entries = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line or line.startswith("#"):
            m = KCONFIG_NOT_SET.match(line)
            if m:
                entries.append(("unset", m.group(1), None))
            # other comments are allowed
            continue
        m = KCONFIG_LINE.match(line)
        if m:
            entries.append(("set", m.group(1), m.group(2)))
            continue
        raise ValueError(f"malformed fragment line {lineno}: {line!r}")
    return entries


def merge_fragment(base_text, fragment_text):
    """Merge a kconfig fragment over a base config.

    Returns the merged config text. Refuses duplicates with conflicting values,
    malformed fragment lines, and option names not present in the base config.
    """
    entries = parse_fragment(fragment_text)
    seen = {}
    for kind, name, value in entries:
        if name in seen and seen[name] != (kind, value):
            raise ValueError(f"conflicting values for {name}")
        seen[name] = (kind, value)

    base_names = set()
    for line in base_text.splitlines():
        m = KCONFIG_LINE.match(line) or KCONFIG_NOT_SET.match(line)
        if m:
            base_names.add(m.group(1))

    for kind, name, value in entries:
        if name not in base_names:
            raise ValueError(f"unknown option name not present in base config: {name}")

    names = {name for _, name, _ in entries}
    out = []
    for line in base_text.splitlines():
        m = KCONFIG_LINE.match(line)
        if m and m.group(1) in names:
            kind, value = seen[m.group(1)]
            if kind == "set":
                out.append(f"{m.group(1)}={value}")
            # unset: drop the enabled line (the 'is not set' form is added below)
            continue
        m = KCONFIG_NOT_SET.match(line)
        if m and m.group(1) in names:
            kind, value = seen[m.group(1)]
            if kind == "set":
                out.append(f"{m.group(1)}={value}")
            else:
                out.append(f"# {m.group(1)} is not set")
            continue
        out.append(line)
    return "\n".join(out) + "\n"


def test_malformed_fragment_typo_option_name_refused():
    bad = "CONFIG_NETCONSOLE=y\nCONFIG_PSTOER_RAM=y\n"
    with pytest.raises(ValueError, match="unknown option name"):
        merge_fragment(CONFIG_FIXTURE.read_text(), bad)
    # the real fragment must also merge cleanly (no unknown option names)
    merged = merge_fragment(CONFIG_FIXTURE.read_text(), FRAGMENT.read_text())
    assert "CONFIG_PSTOER_RAM" not in merged


def test_malformed_fragment_duplicate_conflicting_value_refused():
    bad = "CONFIG_NETCONSOLE=y\nCONFIG_NETCONSOLE=m\n"
    with pytest.raises(ValueError, match="conflicting values"):
        merge_fragment("CONFIG_NETCONSOLE=y\n", bad)
    # the real fragment must not contain conflicting duplicate assignments
    entries = parse_fragment(FRAGMENT.read_text())
    seen = {}
    for kind, name, value in entries:
        assert seen.get(name, (kind, value)) == (kind, value), f"conflicting values for {name}"
        seen[name] = (kind, value)


def test_fragment_file_is_plain_kconfig_not_diff():
    assert FRAGMENT.is_file(), "config-r9-crash-trace.fragment must exist"
    assert not OLD_DIFF.exists(), "old malformed .diff must be removed"
    text = FRAGMENT.read_text()
    assert not text.startswith("---"), "fragment must be a plain kconfig fragment, not a diff"
    assert not re.search(r"^@@", text, re.M), "fragment must not contain diff hunks"


def test_fragment_parses_as_kconfig():
    entries = parse_fragment(FRAGMENT.read_text())
    names = [name for _, name, _ in entries]
    for opt in OPTIONS:
        assert opt in names, f"{opt} missing from fragment"


def test_fragment_merges_over_fixture():
    assert CONFIG_FIXTURE.is_file(), "config fixture must exist"
    merged = merge_fragment(CONFIG_FIXTURE.read_text(), FRAGMENT.read_text())
    for opt in OPTIONS:
        assert re.search(r"^" + re.escape(opt) + r"=y\s*$", merged, re.M), (
            f"{opt}=y missing after merge"
        )
        assert not re.search(r"^# " + re.escape(opt) + r" is not set\s*$", merged, re.M), (
            f"{opt} still marked not set after merge"
        )


def test_dts_patch_applies_cleanly_to_fixture(tmp_path):
    git = shutil.which("git")
    if git is None:
        pytest.skip("git not available")
    assert DTS_FIXTURE.is_file(), "reserved-memory DTS fixture must exist"
    assert DTS_PATCH.is_file(), "DTS patch must exist"

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run([git, "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run([git, "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run([git, "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)

    target = repo / "arch" / "arm64" / "boot" / "dts" / "qcom"
    target.mkdir(parents=True)
    dest = target / "sm7325-nothing-spacewar.dts"
    dest.write_text(DTS_FIXTURE.read_text())
    subprocess.run([git, "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run([git, "commit", "-m", "base"], cwd=repo, check=True, capture_output=True)

    result = subprocess.run(
        [git, "apply", "--check", str(DTS_PATCH)],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (
        f"git apply --check failed:\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )


def test_ramoops_region_no_overlap_with_committed_fixture():
    assert REGIONS_FIXTURE.is_file(), "reserved-memory regions fixture must exist"
    regions = json.loads(REGIONS_FIXTURE.read_text())
    assert regions, "fixture must list reserved-memory regions"
    # ramoops region declared by the DTS patch
    ram_start = 0x9C000000
    ram_size = 0x200000
    ram_end = ram_start + ram_size
    for r in regions:
        s = int(r["start"])
        e = s + int(r["size"])
        assert not (ram_start < e and s < ram_end), (
            f"ramoops {ram_start:#x}-{ram_end:#x} overlaps {r['name']} {s:#x}-{e:#x}"
        )


def test_readme_documents_fragment_and_iomem_check():
    text = README.read_text()
    assert "config-r9-crash-trace.fragment" in text, "fragment not mentioned in README.md"
    assert "config-r9-crash-trace.diff" not in text, "stale .diff name still in README.md"
    lower = text.lower()
    assert "/proc/iomem" in text, "README must require /proc/iomem check before flash"
    assert "system ram" in lower or "system ram" in text.lower(), "README must name System RAM"
