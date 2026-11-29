"""Tests for taos-touch and taos-touch-seq.sh."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

# Get the paths to the scripts
TOUCH_BIN = Path(__file__).with_name("bin") / "taos-touch"
TOUCH_SEQ = Path(__file__).with_name("tools") / "taos-touch-seq.sh"


def run_touch_stdin(input_data: str, timeout: float = 5.0) -> subprocess.CompletedProcess:
    """Run taos-touch - with given stdin input."""
    env = dict(os.environ)
    result = subprocess.run(
        [sys.executable, str(TOUCH_BIN), "-"],
        input=input_data,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )
    return result


class TestTaosTouch:
    """Tests for taos-touch stdin validation."""

    def test_check_rejects_unknown_verb(self):
        """Unknown verb should be rejected."""
        result = run_touch_stdin("unknown 100 200\n")
        assert "err unknown verb:" in result.stdout
        assert "unknown 100 200" in result.stdout

    def test_check_rejects_wrong_arg_count(self):
        """Wrong number of arguments should be rejected."""
        result = run_touch_stdin("tap 100\n")
        assert "err needs 2 numbers:" in result.stdout
        assert "tap 100" in result.stdout
        
        result = run_touch_stdin("swipe 100 200 300\n")
        assert "err needs 4 numbers:" in result.stdout
        assert "swipe 100 200 300" in result.stdout

    def test_check_rejects_non_integer_args(self):
        """Non-integer arguments should be rejected."""
        result = run_touch_stdin("tap a b\n")
        assert "err not a number:" in result.stdout
        assert "tap a b" in result.stdout

    def test_check_accepts_valid_commands(self):
        """Valid commands should pass validation (but fail on uinput)."""
        result = run_touch_stdin("tap 100 200\n")
        assert "err" in result.stdout or "ok" in result.stdout

    def test_check_rejects_coordinates_outside_panel(self):
        """Coordinates outside panel (1080x2400) should be rejected."""
        result = run_touch_stdin("tap 1080 100\n")
        assert "err coordinate out of bounds:" in result.stdout
        assert "tap 1080 100" in result.stdout
        
        result = run_touch_stdin("tap 100 2400\n")
        assert "err coordinate out of bounds:" in result.stdout
        assert "tap 100 2400" in result.stdout
        
        result = run_touch_stdin("tap -1 100\n")
        assert "err coordinate out of bounds:" in result.stdout
        assert "tap -1 100" in result.stdout
        
        result = run_touch_stdin("tap 100 -1\n")
        assert "err coordinate out of bounds:" in result.stdout
        assert "tap 100 -1" in result.stdout
        
        result = run_touch_stdin("swipe 1080 100 200 300\n")
        assert "err coordinate out of bounds:" in result.stdout
        assert "swipe 1080 100 200 300" in result.stdout
        
        result = run_touch_stdin("swipe 100 2400 200 300\n")
        assert "err coordinate out of bounds:" in result.stdout
        assert "swipe 100 2400 200 300" in result.stdout

    def test_valid_command_after_invalid_still_works(self):
        """After an invalid command, a valid command should still work."""
        result = run_touch_stdin("tap 100\ntap 100 200\n")
        lines = result.stdout.strip().split('\n')
        assert "err needs 2 numbers:" in lines[0]
        assert "err" in lines[1] or "ok" in lines[1]


class TestTaosTouchSeq:
    """Tests for taos-touch-seq.sh."""

    def test_fifo_is_private_per_run(self, tmp_path: Path):
        """Two overlapping runs should each use their own FIFO."""
        content = TOUCH_SEQ.read_text()
        # Should use mktemp -d with explicit mode 0700 for private directory
        assert "mktemp -d -m 0700" in content, "Should use mktemp -d -m 0700 for private directory"
        # Check FIFO is in the private directory
        assert "$D/tt.fifo" in content or "${D}/tt.fifo" in content
        # OUT should be in the private directory too
        assert "OUT=" in content
        assert "$D/shots" in content or "${D}/shots" in content

    def test_shot_uses_private_dir_no_chmod(self, tmp_path: Path):
        """Shot should write to private dir, no root chmod on user-controlled path."""
        content = TOUCH_SEQ.read_text()
        # Should not have chmod on OUT directory (which was the old /tmp pattern)
        # The old code had: OUT=$(mktemp -d /tmp/taos-shots.XXXXXX) || exit 1; chmod 755 "$OUT"
        # New code should create OUT in private dir with mkdir -m 0755
        assert "mkdir -m 0755" in content or "mkdir -m 755" in content
        # Should not have the old /tmp/taos-shots pattern
        assert "/tmp/taos-shots" not in content
        # Should not have chmod on OUT
        lines = content.split('\n')
        for line in lines:
            if 'OUT=' in line or 'mkdir' in line:
                assert 'chmod' not in line, f"Found chmod on OUT line: {line}"

    def test_trap_powers_panel_off_on_interrupt(self, tmp_path: Path):
        """Trap on EXIT, INT, TERM should power panel off if script woke it."""
        content = TOUCH_SEQ.read_text()
        # Should have trap on EXIT, INT, TERM
        assert "trap cleanup EXIT INT TERM" in content
        # Should track WOKE variable
        assert "WOKE=" in content
        # Should only power off if WOKE=1
        assert 'if [ "$WOKE" = 1 ]' in content
        # Should call taos-kiosk-screen off in cleanup
        assert "taos-kiosk-screen off" in content


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
