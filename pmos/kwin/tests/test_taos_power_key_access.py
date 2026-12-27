"""tsk-uubqb5: the native session may read the phone's power key, that one device only, and the key program runs with it."""
from __future__ import annotations

import fnmatch
import re
from pathlib import Path

import pytest

from test_install_native_session import Rig, manifest

KWIN = Path(__file__).resolve().parents[1]
RULE = KWIN / "etc" / "70-taos-power-key.rules"
RULE_AT = "etc/udev/rules.d/70-taos-power-key.rules"
UNIT_AT = "etc/systemd/user/taos-power-key.service"
NODE = "dev/input/by-path/platform-c440000.spmi-platform-c440000.spmi:pmic@0:pon@1300:pwrkey-event"
# Read on the phone (Nothing Phone 1) on 2026-12-27.
PON = "/devices/platform/soc@0/c440000.spmi/spmi-0/0-00/c440000.spmi:pmic@0:pon@1300/c440000.spmi:pmic@0:pon@1300:"


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    r.access = tmp_path / "access.log"
    for name in ("udevadm", "setfacl"):
        r.stub(name, 'echo "%s $*" >>"%s"' % (name, r.access))
    return r


def lines(rig):
    return rig.access.read_text().splitlines() if rig.access.exists() else []


def rule():
    text = [x for x in RULE.read_text().splitlines() if x and not x.startswith("#")]
    assert len(text) == 1, "one rule, for one device"
    return text[0]


def gives_access(devpath, name, action="add"):
    """The rule's own match keys against one device: every key the rule has must be known here."""
    has = {"ACTION": action, "SUBSYSTEM": "input", "KERNEL": devpath.rsplit("/", 1)[1], "DEVPATH": devpath, "ATTRS{name}": name}
    keys = re.findall(r'([A-Z]+(?:\{\w+\})?)(==|!=)"([^"]*)"', rule())
    assert {k for k, _, _ in keys} >= {"ACTION", "DEVPATH", "ATTRS{name}"}
    return all(any(fnmatch.fnmatchcase(has[k], p) for p in v.split("|")) == (op == "==") for k, op, v in keys)


def test_the_rule_is_for_the_power_key_only():
    assert gives_access(PON + "pwrkey/input/input0/event0", "pmic_pwrkey")
    assert gives_access(PON + "pwrkey/input/input7/event7", "pmic_pwrkey"), "never a fixed event number"
    assert not gives_access(PON + "resin/input/input1/event1", "pmic_resin")
    assert not gives_access("/devices/platform/gpio-keys/input/input2/event2", "gpio-keys")
    assert not gives_access("/devices/platform/soc@0/a94000.spi/spi_master/spi0/spi0.0/input/input3/event3", "fts_ts")
    # a Bluetooth keyboard chooses its own name
    assert not gives_access("/devices/virtual/misc/uhid/0005:05AC:0220.0001/input/input9/event9", "pmic_pwrkey")
    assert not gives_access(PON + "pwrkey/input/input0/event0", "pmic_pwrkey", "remove")


def test_the_rule_gives_the_sessions_account_read_only():
    uid = re.search(r"^User=(\d+)$", (KWIN / "systemd" / "taos-mobile.service").read_text(), re.M).group(1)
    assert rule().endswith('RUN+="/usr/bin/setfacl -m u:%s:r $devnode"' % uid)
    assert not re.search(r"MODE|GROUP|OWNER|TAG", rule())


def test_the_key_program_comes_and_goes_with_the_screen_guard():
    guard = (KWIN / "systemd" / "taos-screen-guard.service").read_text()
    unit = (KWIN / "systemd" / "taos-power-key.service").read_text()
    assert "Wants=taos-power-key.service\n" in guard
    assert "PartOf=taos-screen-guard.service\n" in unit
    assert "ExecStart=/usr/local/bin/taos-power-key\n" in unit
    assert "Restart=always\n" in unit and "StartLimitIntervalSec=0\n" in unit.split("[Service]")[0]
    assert "[Install]" not in unit and "User=" not in unit


def test_install_puts_the_files_and_applies_the_rule_at_once(rig):
    (rig.root / NODE).parent.mkdir(parents=True)
    (rig.root / NODE).write_text("")
    r = rig.install()
    assert r.returncode == 0, r.stderr
    assert rig.read(RULE_AT) == RULE.read_text()
    assert (rig.root / UNIT_AT).is_file()
    assert (rig.root / "usr/local/bin/taos-power-key").stat().st_mode & 0o777 == 0o755
    node = str(rig.root / NODE)
    assert lines(rig) == ["udevadm control --reload", "udevadm trigger --action=change --name-match=" + node]

    rig.access.unlink()
    r = rig.run("--uninstall")
    assert r.returncode == 0, r.stderr
    assert not (rig.root / RULE_AT).exists() and not (rig.root / UNIT_AT).exists()
    assert lines(rig) == ["udevadm control --reload", "setfacl -x u:10000 " + node]


def test_a_failed_install_never_applies_the_rule(rig):
    (rig.root / NODE).parent.mkdir(parents=True)
    (rig.root / NODE).write_text("")
    rig.systemctl(reload="exit 1")
    assert rig.install().returncode != 0
    assert not (rig.root / RULE_AT).exists()
    assert lines(rig) == []


def test_a_phone_that_cannot_apply_it_now_is_told_so(rig):
    r = rig.install()  # no such device node
    assert r.returncode == 0, r.stderr
    assert "power key" in r.stderr and "next boot" in r.stderr


def test_a_phone_without_setfacl_is_told_so(rig):
    r = rig.install()
    assert r.returncode == 0 and "setfacl" not in r.stderr, r.stderr
    (rig.root / "usr/bin/setfacl").unlink()
    r = rig.install()
    assert r.returncode == 0, r.stderr
    assert "/usr/bin/setfacl is missing" in r.stderr


def test_a_bundle_without_the_power_menu_is_refused(rig):
    (rig.bundle / "bin/taos-power-menu").unlink()
    manifest(rig.bundle)
    r = rig.install()
    assert r.returncode != 0
    assert "taos-power-menu" in r.stderr
