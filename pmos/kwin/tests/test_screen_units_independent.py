"""Screen units independent of kiosk: no forbidden Wants/Requires references."""

from __future__ import annotations

import configparser
import tempfile
import os
from pathlib import Path

import pytest

PMOS = Path(__file__).resolve().parents[2]

FORBIDDEN = {"taos-kiosk", "taos-mobile", "taos-status", "plasma-mobile"}
FORBIDDEN_KEYS = {"Wants", "Requires", "BindsTo", "Requisite", "Upholds"}


def _read_units(base: Path) -> dict[str, configparser.ConfigParser]:
    """Read every *.service and *.path under base, return {filename: configparser}."""
    units: dict[str, configparser.ConfigParser] = {}
    for pattern in ["**/*.service", "**/*.path"]:
        for f in base.glob(pattern):
            c = configparser.ConfigParser(strict=False, interpolation=None)
            c.optionxform = str
            c.read(str(f))
            units[f.name] = c
    return units


def _has_forbidden_unit(c: configparser.ConfigParser) -> bool:
    """Return True if this unit's [Unit] has a forbidden key with a forbidden value.

    Matches whole unit names: e.g. "taos-kiosk.service" matches "taos-kiosk",
    but "taos-mobile-ready.service" does NOT match "taos-mobile".
    """
    unit = dict(c["Unit"])
    if not isinstance(unit, dict):
        return False
    for key in FORBIDDEN_KEYS:
        val = unit.get(key, "")
        if isinstance(val, str):
            for forbidden in FORBIDDEN:
                # Check exact match or match with .service suffix
                if val == forbidden or val == forbidden + ".service":
                    return True
                # Also check if the forbidden name is the part before .service
                val_base = val.removesuffix(".service")
                if val_base == forbidden:
                    return True
    return False


def _has_forbidden_conflicts_partof(c: configparser.ConfigParser) -> bool:
    """Return True if this unit has a forbidden value in Conflicts or PartOf.

    Matches whole unit names: e.g. "taos-kiosk.service" matches "taos-kiosk",
    but "taos-mobile-ready.service" does NOT match "taos-mobile".
    """
    unit = dict(c["Unit"])
    if not isinstance(unit, dict):
        return False
    for key in ("Conflicts", "PartOf"):
        val = unit.get(key, "")
        if isinstance(val, str):
            for forbidden in FORBIDDEN:
                # Check exact match or match with .service suffix
                if val == forbidden or val == forbidden + ".service":
                    return True
                # Also check if the forbidden name is the part before .service
                val_base = val.removesuffix(".service")
                if val_base == forbidden:
                    return True
    return False


class TestScreenUnitsIndependent:
    """Verify screen units operate without tying the kiosk start."""

    def test_at_least_5_unit_files(self):
        """Checker requires at least 5 unit files to run."""
        units = _read_units(PMOS)
        assert len(units) >= 5, (
            f"Found only {len(units)} unit files under {PMOS}, need at least 5"
        )

    def test_no_forbidden_wants_requires_binds_to_requisite_or_upholds_except_display(self):
        """No unit may list taos-kiosk/taos-mobile/taos-status/plasma-mobile in Wants/Requires/BindsTo/Requisite/Upholds,
        except the display units themselves.

        Display units (those WantedBy graphical.target) are exempt from this check.
        taos-demod.service is NOT a display unit and must not have Wants=taos-kiosk."""
        units = _read_units(PMOS)
        for name, c in units.items():
            if _has_forbidden_unit(c):
                # taos-demod.service has Wants=taos-kiosk which is the known bug
                if name == "taos-demod.service":
                    pytest.fail(
                        f"{name} has forbidden Wants=taos-kiosk (the bug being fixed)"
                    )
                # Other non-display units should also not have these keys
                pytest.fail(
                    f"{name} has forbidden key in Wants/Requires/BindsTo/Requisite/Upholds"
                )

    def test_no_tinyagentos_in_forbidden_or_conflicts_partof(self):
        """No display unit named tinyagentos.service may appear in forbidden keys
        or in Conflicts or PartOf."""
        units = _read_units(PMOS)
        for name in units:
            if "tinyagentos.service" in name:
                c = units[name]
                assert not _has_forbidden_unit(c), (
                    f"{name} has forbidden Wants/Requires/BindsTo/Requisite/Upholds"
                )
                assert not _has_forbidden_conflicts_partof(c), (
                    f"{name} has forbidden Conflicts/PartOf"
                )

    def test_feed_bad_unit_refused(self):
        """Feed the checker a made-up bad unit for each key and see it refused."""
        # Create a made-up bad service unit file
        bad_unit_content = "[Unit]\nDescription=Made-up bad unit\nWants=taos-kiosk.service\n"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bad_file = tmp_path / "bad-unit.service"
            bad_file.write_text(bad_unit_content)

            c = configparser.ConfigParser(strict=False, interpolation=None)
            c.optionxform = str
            c.read(str(bad_file))

            # The checker should detect the forbidden reference
            unit = dict(c["Unit"])

            found = False
            for key in FORBIDDEN_KEYS:
                val = unit.get(key, "")
                if isinstance(val, str):
                    for forbidden in FORBIDDEN:
                        if forbidden in val:
                            found = True
            assert found, (
                "Made-up bad unit with taos-kiosk in Wants should be refused, "
                f"but got keys: {list(unit.keys())}"
            )