"""Screen units independent of kiosk: no forbidden Wants/Requires references."""

from __future__ import annotations

import configparser
import tempfile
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
            units[str(f)] = c
    return units


def _has_forbidden_unit(c: configparser.ConfigParser, forbidden: set | None = None) -> bool:
    """Return True if this unit's [Unit] has a forbidden key with a forbidden value.

    Matches whole unit names: e.g. "taos-kiosk.service" matches "taos-kiosk",
    but "taos-mobile-ready.service" does NOT match "taos-mobile".
    If `forbidden` is None, uses the global FORBIDDEN set.
    """
    unit = dict(c["Unit"]) if c.has_section("Unit") else {}
    if not isinstance(unit, dict):
        return False
    keys = FORBIDDEN_KEYS
    vals = forbidden if forbidden is not None else FORBIDDEN
    for key in keys:
        val = unit.get(key, "")
        if isinstance(val, str):
            for f in vals:
                for token in val.split():
                    if token == f or token == f + ".service":
                        return True
                    token_base = token.removesuffix(".service")
                    if token_base == f:
                        return True
    return False


def _has_forbidden_conflicts_partof(c: configparser.ConfigParser, forbidden: set | None = None) -> bool:
    """Return True if this unit has a forbidden value in Conflicts or PartOf.

    Matches whole unit names: e.g. "taos-kiosk.service" matches "taos-kiosk",
    but "taos-mobile-ready.service" does NOT match "taos-mobile".
    If `forbidden` is None, uses the global FORBIDDEN set.
    """
    unit = dict(c["Unit"]) if c.has_section("Unit") else {}
    if not isinstance(unit, dict):
        return False
    vals = forbidden if forbidden is not None else FORBIDDEN
    for key in ("Conflicts", "PartOf"):
        val = unit.get(key, "")
        if isinstance(val, str):
            for f in vals:
                for token in val.split():
                    if token == f or token == f + ".service":
                        return True
                    token_base = token.removesuffix(".service")
                    if token_base == f:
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
            # Display units (WantedBy=graphical.target) are exempt from the check
            is_display_unit = False
            if c.has_section("Install"):
                wanted_by = c.get("Install", "WantedBy", fallback="")
                if wanted_by == "graphical.target":
                    is_display_unit = True
            if is_display_unit:
                continue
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
        for name, c in units.items():
            # Check all six keys against tinyagentos.service
            if _has_forbidden_unit(c, {"tinyagentos"}):
                pytest.fail(
                    f"{name} has tinyagentos.service in Wants/Requires/BindsTo/Requisite/Upholds"
                )
            if _has_forbidden_conflicts_partof(c, {"tinyagentos"}):
                pytest.fail(
                    f"{name} has tinyagentos.service in Conflicts/PartOf"
                )

    def test_feed_bad_unit_refused(self, tmp_path):
        """Feed the checker a made-up bad unit for each key and see it refused."""
        # Test each forbidden key with a bad unit
        for key in FORBIDDEN_KEYS:
            bad_unit_content = f"[Unit]\nDescription=Bad unit for {key}\n{key}=taos-kiosk.service\n"
            bad_file = tmp_path / f"bad-{key}.service"
            bad_file.write_text(bad_unit_content)

            c = configparser.ConfigParser(strict=False, interpolation=None)
            c.optionxform = str
            c.read(str(bad_file))

            assert _has_forbidden_unit(c), (
                f"Bad unit with taos-kiosk in {key} should be refused"
            )

        # Test Conflicts with a bad unit
        bad_conflicts_content = "[Unit]\nDescription=Bad unit with Conflicts\nConflicts=taos-kiosk.service\n"
        bad_conflicts_file = tmp_path / "bad-conflicts.service"
        bad_conflicts_file.write_text(bad_conflicts_content)

        c = configparser.ConfigParser(strict=False, interpolation=None)
        c.optionxform = str
        c.read(str(bad_conflicts_file))

        assert _has_forbidden_conflicts_partof(c), (
            "Bad unit with taos-kiosk in Conflicts should be refused"
        )

        # Test PartOf with a bad unit
        bad_po_content = "[Unit]\nDescription=Bad unit with PartOf\nPartOf=taos-kiosk.service\n"
        bad_po_file = tmp_path / "bad-partof.service"
        bad_po_file.write_text(bad_po_content)

        c = configparser.ConfigParser(strict=False, interpolation=None)
        c.optionxform = str
        c.read(str(bad_po_file))

        assert _has_forbidden_conflicts_partof(c), (
            "Bad unit with taos-kiosk in PartOf should be refused"
        )

        # Assert a clean unit returns False
        clean_content = "[Unit]\nDescription=Clean unit\nWants=graphical.target\n"
        clean_file = tmp_path / "clean-unit.service"
        clean_file.write_text(clean_content)

        c = configparser.ConfigParser(strict=False, interpolation=None)
        c.optionxform = str
        c.read(str(clean_file))

        assert not _has_forbidden_unit(c), (
            "Clean unit should not be flagged as having forbidden references"
        )
        assert not _has_forbidden_conflicts_partof(c), (
            "Clean unit should not be flagged as having forbidden Conflicts/PartOf"
        )
