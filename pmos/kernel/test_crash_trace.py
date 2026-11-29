"""Static checks for the r9 crash-trace kernel config fragment."""

import re
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
CONFIG = HERE / "config-r9-crash-trace.diff"
DTS_PATCH = HERE / "0004-arm64-dts-qcom-sm7325-nothing-spacewar-ramoops.patch"
DTB = REPO / "droidian" / "kernel-debian" / "debian" / "prebuilt" / "nothing-spacewar.dtb"
README = HERE / "README.md"

OPTIONS = [
    "CONFIG_NETCONSOLE",
    "CONFIG_NETCONSOLE_DYNAMIC",
    "CONFIG_PSTORE",
    "CONFIG_PSTORE_RAM",
    "CONFIG_PSTORE_CONSOLE",
    "CONFIG_PSTORE_PMSG",
]


def _diff_text():
    return CONFIG.read_text()


def test_config_fragment_exists():
    assert CONFIG.is_file(), "config-r9-crash-trace.diff must exist"


def test_config_fragment_sets_each_option():
    text = _diff_text()
    for opt in OPTIONS:
        assert re.search(r"^\+" + opt + r"=y\s*$", text, re.M), f"{opt}=y not enabled in fragment"


def test_fragment_listed_in_readme():
    text = README.read_text()
    assert "config-r9-crash-trace.diff" in text, "fragment not mentioned in README.md"


def _decompile_dtb():
    out = Path("/tmp/scratchpad/_spacewar.dts")
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["dtc", "-I", "dtb", "-O", "dts", str(DTB), "-o", str(out)],
        check=True,
        capture_output=True,
    )
    return out.read_text()


def _parse_reserved_regions(dts_text):
    regions = []
    m = re.search(r"reserved-memory\s*\{", dts_text)
    assert m
    start = m.start()
    # find matching brace
    depth = 0
    i = dts_text.index("{", start)
    end = None
    for j in range(i, len(dts_text)):
        if dts_text[j] == "{":
            depth += 1
        elif dts_text[j] == "}":
            depth -= 1
            if depth == 0:
                end = j
                break
    block = dts_text[i + 1:end]
    for node in re.finditer(r"\w[\w@-]*\s*\{([^}]*)\}", block, re.S):
        body = node.group(1)
        rm = re.search(r"reg\s*=\s*<([^>]+)>", body)
        if not rm:
            continue
        nums = [int(x, 16) for x in rm.group(1).split()]
        # address/size pairs (each 2 cells -> 64-bit)
        for k in range(0, len(nums) - 3, 4):
            addr = (nums[k] << 32) | nums[k + 1]
            size = (nums[k + 2] << 32) | nums[k + 3]
            if size:
                regions.append((addr, addr + size))
    return regions


def _ramoops_region_from_patch():
    text = DTS_PATCH.read_text()
    m = re.search(r"reg\s*=\s*<\s*(0x[0-9a-fA-F]+)\s+(0x[0-9a-fA-F]+)\s+(0x[0-9a-fA-F]+)\s+(0x[0-9a-fA-F]+)\s*>", text)
    assert m, "ramoops reg not found in DTS patch"
    a = (int(m.group(1), 16) << 32) | int(m.group(2), 16)
    s = (int(m.group(3), 16) << 32) | int(m.group(4), 16)
    return a, a + s


def test_dts_patch_exists():
    assert DTS_PATCH.is_file()


def test_ramoops_region_no_overlap():
    dts_text = _decompile_dtb()
    reserved = _parse_reserved_regions(dts_text)
    ram_start, ram_end = _ramoops_region_from_patch()
    assert ram_start < ram_end
    for (s, e) in reserved:
        assert not (ram_start < e and s < ram_end), (
            f"ramoops {ram_start:#x}-{ram_end:#x} overlaps reserved {s:#x}-{e:#x}"
        )
