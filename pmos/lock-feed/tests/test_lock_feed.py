#!/usr/bin/env python3
import os
import sys
import json
import time
import tempfile
import shutil
import subprocess
import threading
import http.server
import socketserver
import socket
from pathlib import Path
from urllib.parse import urlparse
import pytest


def find_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class StubHandler(http.server.BaseHTTPRequestHandler):
    def __init__(self, *args, responses=None, **kwargs):
        self.responses = responses or {}
        self.request_count = 0
        super().__init__(*args, **kwargs)

    def do_GET(self):
        self.request_count += 1
        parsed = urlparse(self.path)
        path = parsed.path

        if path in self.responses:
            resp = self.responses[path]
            if callable(resp):
                resp = resp()
            status, headers, body = resp
        else:
            status, headers, body = 404, {}, b'{}'

        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    pass


class TestLockFeed:
    @pytest.fixture(autouse=True)
    def setup(self):
        self.tmpdir = Path(tempfile.mkdtemp(prefix="taos-lock-test-"))
        self.xdg_runtime = self.tmpdir / "runtime"
        self.xdg_runtime.mkdir(mode=0o700)
        self.sysfs = self.tmpdir / "sysfs"
        self.sysfs.mkdir()
        self.port = find_free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.server = None
        self.server_thread = None
        self.responses = {}
        yield
        if self.server:
            self.server.shutdown()
        if self.server_thread:
            self.server_thread.join(timeout=1)
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def start_server(self, responses=None):
        self.responses = responses or {}
        handler = lambda *args, **kwargs: StubHandler(*args, responses=self.responses, **kwargs)
        self.server = ThreadingHTTPServer(('127.0.0.1', self.port), handler)
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        time.sleep(0.1)

    def run_feed(self, env=None, args=None):
        cmd = [sys.executable, "pmos/lock-feed/bin/taos-lock-feed"]
        if args:
            cmd.extend(args)
        test_env = os.environ.copy()
        test_env.update({
            "TAOS_LOCK_FEED_BASE": self.base_url,
            "TAOS_LOCK_FEED_SYSFS": str(self.sysfs),
            "XDG_RUNTIME_DIR": str(self.xdg_runtime),
        })
        if env:
            test_env.update(env)
        result = subprocess.run(cmd, env=test_env, capture_output=True, text=True, timeout=10)
        return result

    def read_json(self, filename):
        path = self.xdg_runtime / "taos-lock" / filename
        if not path.exists():
            return None
        with path.open() as f:
            return json.load(f)

    def assert_file_mode(self, filename, expected_mode):
        path = self.xdg_runtime / "taos-lock" / filename
        assert path.exists(), f"{filename} does not exist"
        mode = path.stat().st_mode & 0o777
        assert mode == expected_mode, f"{filename} mode {oct(mode)} != {oct(expected_mode)}"

    def assert_dir_mode(self, dirname, expected_mode):
        path = self.xdg_runtime / "taos-lock" / dirname
        assert path.exists(), f"{dirname} does not exist"
        mode = path.stat().st_mode & 0o777
        assert mode == expected_mode, f"{dirname} mode {oct(mode)} != {oct(expected_mode)}"

    def default_responses(self):
        return {
            "/auth/lock-weather": (200, {"Content-Type": "application/json"}, b'{"temp": 20}'),
            "/auth/lock-widgets": (200, {"Content-Type": "application/json"}, b'[]'),
            "/auth/lock-notifications": (200, {"Content-Type": "application/json"}, b'[]'),
            "/auth/lock-stats": (200, {"Content-Type": "application/json"}, b'{}'),
        }

    def test_refused_base_url_host(self):
        result = self.run_feed(env={"TAOS_LOCK_FEED_BASE": "http://10.0.0.1:6969"})
        assert result.returncode == 2
        assert not (self.xdg_runtime / "taos-lock").exists()

    def test_refused_base_url_host_control(self):
        self.start_server({
            "/auth/lock-weather": (200, {"Content-Type": "application/json"}, b'{"temp": 20}'),
            "/auth/lock-widgets": (200, {"Content-Type": "application/json"}, b'[]'),
            "/auth/lock-notifications": (200, {"Content-Type": "application/json"}, b'[]'),
            "/auth/lock-stats": (200, {"Content-Type": "application/json"}, b'{}'),
        })
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        data = self.read_json("weather.json")
        assert data is not None
        assert data["data"]["temp"] == 20

    def test_refused_xdg_unset(self):
        result = self.run_feed(env={"XDG_RUNTIME_DIR": ""})
        assert result.returncode == 2

    def test_refused_xdg_not_absolute(self):
        result = self.run_feed(env={"XDG_RUNTIME_DIR": "relative/path"})
        assert result.returncode == 2

    def test_refused_out_symlink(self):
        out_dir = self.xdg_runtime / "taos-lock"
        target = self.tmpdir / "real-target"
        target.mkdir()
        out_dir.symlink_to(target)
        self.start_server({
            "/auth/lock-weather": (200, {"Content-Type": "application/json"}, b'{"temp": 20}'),
        })
        result = self.run_feed()
        assert result.returncode == 3
        assert target.exists()
        assert not list(target.iterdir())

    def test_refused_out_symlink_control(self):
        self.start_server({
            "/auth/lock-weather": (200, {"Content-Type": "application/json"}, b'{"temp": 20}'),
            "/auth/lock-widgets": (200, {"Content-Type": "application/json"}, b'[]'),
            "/auth/lock-notifications": (200, {"Content-Type": "application/json"}, b'[]'),
            "/auth/lock-stats": (200, {"Content-Type": "application/json"}, b'{}'),
        })
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        data = self.read_json("weather.json")
        assert data is not None

    def test_refused_out_mode(self):
        out_dir = self.xdg_runtime / "taos-lock"
        out_dir.mkdir(mode=0o755)
        self.start_server({
            "/auth/lock-weather": (200, {"Content-Type": "application/json"}, b'{"temp": 20}'),
        })
        result = self.run_feed()
        assert result.returncode == 3

    def test_refused_out_mode_control(self):
        self.start_server({
            "/auth/lock-weather": (200, {"Content-Type": "application/json"}, b'{"temp": 20}'),
            "/auth/lock-widgets": (200, {"Content-Type": "application/json"}, b'[]'),
            "/auth/lock-notifications": (200, {"Content-Type": "application/json"}, b'[]'),
            "/auth/lock-stats": (200, {"Content-Type": "application/json"}, b'{}'),
        })
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0

    def test_avatar_slug_traversal(self):
        responses = self.default_responses()
        responses["/auth/lock-widgets"] = (200, {"Content-Type": "application/json"}, b'[{"avatar": "/auth/lock-avatar/../../x"}]')
        responses["/auth/lock-avatar/../../x"] = (200, {"Content-Type": "image/jpeg"}, b'fake')
        self.start_server(responses)
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        avatars_dir = self.xdg_runtime / "taos-lock" / "avatars"
        assert not list(avatars_dir.iterdir()) if avatars_dir.exists() else True
        assert not (self.tmpdir / "x.jpg").exists()

    def test_avatar_slug_traversal_control(self):
        responses = self.default_responses()
        responses["/auth/lock-widgets"] = (200, {"Content-Type": "application/json"}, b'[{"avatar": "/auth/lock-avatar/valid-slug"}]')
        responses["/auth/lock-avatar/valid-slug"] = (200, {"Content-Type": "image/jpeg"}, b'fake')
        self.start_server(responses)
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        avatar_path = self.xdg_runtime / "taos-lock" / "avatars" / "valid-slug.jpg"
        assert avatar_path.exists()

    def test_failure_keeps_old_file_500(self):
        self.start_server({
            "/auth/lock-widgets": (200, {"Content-Type": "application/json"}, b'[{"id": "1"}]'),
        })
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        original = self.read_json("agents.json")
        assert original is not None
        original_bytes = (self.xdg_runtime / "taos-lock" / "agents.json").read_bytes()

        self.responses["/auth/lock-widgets"] = (500, {}, b'error')
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        new_bytes = (self.xdg_runtime / "taos-lock" / "agents.json").read_bytes()
        assert new_bytes == original_bytes

    def test_failure_keeps_old_file_malformed(self):
        self.start_server({
            "/auth/lock-widgets": (200, {"Content-Type": "application/json"}, b'[{"id": "1"}]'),
        })
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        original_bytes = (self.xdg_runtime / "taos-lock" / "agents.json").read_bytes()

        self.responses["/auth/lock-widgets"] = (200, {"Content-Type": "application/json"}, b'not json')
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        new_bytes = (self.xdg_runtime / "taos-lock" / "agents.json").read_bytes()
        assert new_bytes == original_bytes

    def test_failure_keeps_old_file_timeout(self):
        def slow_response():
            time.sleep(5.5)
            return (200, {"Content-Type": "application/json"}, b'[{"id": "1"}]')

        self.start_server({
            "/auth/lock-widgets": (200, {"Content-Type": "application/json"}, b'[{"id": "1"}]'),
        })
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        original_bytes = (self.xdg_runtime / "taos-lock" / "agents.json").read_bytes()

        self.responses["/auth/lock-widgets"] = slow_response
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        new_bytes = (self.xdg_runtime / "taos-lock" / "agents.json").read_bytes()
        assert new_bytes == original_bytes

    def test_happy_path_all_files(self):
        self.start_server({
            "/auth/lock-weather": (200, {"Content-Type": "application/json"}, b'{"temp": 22}'),
            "/auth/lock-widgets": (200, {"Content-Type": "application/json"}, b'[{"id": "a1", "avatar": "/auth/lock-avatar/test-slug"}]'),
            "/auth/lock-notifications": (200, {"Content-Type": "application/json"}, b'[{"title": "Test"}]'),
            "/auth/lock-stats": (200, {"Content-Type": "application/json"}, b'{"cpu": 10}'),
            "/auth/lock-avatar/test-slug": (200, {"Content-Type": "image/jpeg"}, b'fake-jpg-data'),
        })
        (self.sysfs / "class" / "power_supply" / "BAT0").mkdir(parents=True)
        (self.sysfs / "class" / "power_supply" / "BAT0" / "type").write_text("Battery")
        (self.sysfs / "class" / "power_supply" / "BAT0" / "capacity").write_text("57")
        (self.sysfs / "class" / "power_supply" / "BAT0" / "status").write_text("Charging")
        (self.sysfs / "class" / "leds" / "torch0").mkdir(parents=True)
        (self.sysfs / "class" / "leds" / "torch0" / "brightness").write_text("255")
        (self.sysfs / "class" / "leds" / "torch0" / "max_brightness").write_text("255")

        result = self.run_feed(args=["--once"])
        assert result.returncode == 0

        for fname in ["weather.json", "agents.json", "alerts.json", "stats.json", "battery.json", "torch.json"]:
            data = self.read_json(fname)
            assert data is not None, f"{fname} missing"
            assert "written_at" in data
            assert isinstance(data["written_at"], int)
            assert abs(data["written_at"] - int(time.time())) <= 5
            assert "data" in data
            self.assert_file_mode(fname, 0o600)

        self.assert_dir_mode("", 0o700)
        self.assert_dir_mode("avatars", 0o700)

        avatar_path = self.xdg_runtime / "taos-lock" / "avatars" / "test-slug.jpg"
        assert avatar_path.exists()
        assert avatar_path.read_bytes() == b'fake-jpg-data'
        self.assert_file_mode("avatars/test-slug.jpg", 0o600)

        battery = self.read_json("battery.json")
        assert battery["data"]["percent"] == 57
        assert battery["data"]["charging"] is True

        torch = self.read_json("torch.json")
        assert torch["data"]["on"] is True

    def test_atomicity_no_temp_files(self):
        self.start_server({
            "/auth/lock-weather": (200, {"Content-Type": "application/json"}, b'{"temp": 22}'),
        })
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        out_dir = self.xdg_runtime / "taos-lock"
        temp_files = list(out_dir.glob("*.tmp"))
        assert len(temp_files) == 0
        avatar_temp = list((out_dir / "avatars").glob("*.tmp")) if (out_dir / "avatars").exists() else []
        assert len(avatar_temp) == 0

    def test_battery_from_sysfs(self):
        self.start_server({})
        (self.sysfs / "class" / "power_supply" / "BAT0").mkdir(parents=True)
        (self.sysfs / "class" / "power_supply" / "BAT0" / "type").write_text("Battery")
        (self.sysfs / "class" / "power_supply" / "BAT0" / "capacity").write_text("57")
        (self.sysfs / "class" / "power_supply" / "BAT0" / "status").write_text("Charging")

        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        battery = self.read_json("battery.json")
        assert battery is not None
        assert battery["data"]["percent"] == 57
        assert battery["data"]["charging"] is True

    def test_no_battery_supply(self):
        self.start_server({})
        (self.sysfs / "class" / "power_supply" / "AC0").mkdir(parents=True)
        (self.sysfs / "class" / "power_supply" / "AC0" / "type").write_text("Mains")
        (self.sysfs / "class" / "power_supply" / "AC0" / "capacity").write_text("100")
        (self.sysfs / "class" / "power_supply" / "AC0" / "status").write_text("Full")

        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        battery_path = self.xdg_runtime / "taos-lock" / "battery.json"
        assert not battery_path.exists()

    def test_response_too_large(self):
        large_body = b'x' * (256 * 1024 + 1)
        self.start_server({
            "/auth/lock-weather": (200, {"Content-Type": "application/json"}, large_body),
        })
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        assert not (self.xdg_runtime / "taos-lock" / "weather.json").exists()

    def test_avatar_too_large(self):
        large_avatar = b'x' * (1024 * 1024 + 1)
        self.start_server({
            "/auth/lock-widgets": (200, {"Content-Type": "application/json"}, b'[{"avatar": "/auth/lock-avatar/big"}]'),
            "/auth/lock-avatar/big": (200, {"Content-Type": "image/jpeg"}, large_avatar),
        })
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        avatar_path = self.xdg_runtime / "taos-lock" / "avatars" / "big.jpg"
        assert not avatar_path.exists()

    def test_non_object_json_refused(self):
        self.start_server({
            "/auth/lock-weather": (200, {"Content-Type": "application/json"}, b'"just a string"'),
        })
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        assert not (self.xdg_runtime / "taos-lock" / "weather.json").exists()

    def test_avatar_invalid_slug(self):
        self.start_server({
            "/auth/lock-widgets": (200, {"Content-Type": "application/json"}, b'[{"avatar": "/auth/lock-avatar/INVALID"}]'),
            "/auth/lock-avatar/INVALID": (200, {"Content-Type": "image/jpeg"}, b'fake'),
        })
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        avatars_dir = self.xdg_runtime / "taos-lock" / "avatars"
        assert not list(avatars_dir.iterdir()) if avatars_dir.exists() else True

    def test_once_all_routes_fail_keeps_old_files(self):
        self.start_server({
            "/auth/lock-weather": (404, {}, b'{}'),
            "/auth/lock-widgets": (404, {}, b'{}'),
            "/auth/lock-notifications": (404, {}, b'{}'),
            "/auth/lock-stats": (404, {}, b'{}'),
        })
        out_dir = self.xdg_runtime / "taos-lock"
        out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        old_payloads = {}
        for fname in ["weather.json", "agents.json", "alerts.json", "stats.json"]:
            data = [] if fname == "agents.json" else {}
            payload = json.dumps({"written_at": 1, "data": data}, separators=(",", ":")).encode()
            (out_dir / fname).write_bytes(payload)
            old_payloads[fname] = payload

        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        for fname, payload in old_payloads.items():
            assert (out_dir / fname).read_bytes() == payload

    def test_redirect_not_followed(self):
        target_hits = []

        class TargetHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                target_hits.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{}')

            def log_message(self, format, *args):
                pass

        target_port = find_free_port()
        target = ThreadingHTTPServer(('127.0.0.1', target_port), TargetHandler)
        target_thread = threading.Thread(target=target.serve_forever, daemon=True)
        target_thread.start()
        try:
            self.responses = self.default_responses()
            self.responses["/auth/lock-widgets"] = (
                302,
                {"Location": f"http://127.0.0.1:{target_port}/auth/lock-widgets"},
                b'',
            )
            self.server = ThreadingHTTPServer(
                ('127.0.0.1', self.port),
                lambda *args, **kwargs: StubHandler(*args, responses=self.responses, **kwargs),
            )
            self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
            self.server_thread.start()
            time.sleep(0.1)

            out_dir = self.xdg_runtime / "taos-lock"
            out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            old_payload = json.dumps({"written_at": 1, "data": [{"id": "old"}]}).encode()
            (out_dir / "agents.json").write_bytes(old_payload)

            result = self.run_feed(args=["--once"])
            assert result.returncode == 0
            assert target_hits == []
            assert (out_dir / "agents.json").read_bytes() == old_payload
        finally:
            target.shutdown()
            target_thread.join(timeout=1)

    def test_base_url_file_scheme_refused(self):
        result = self.run_feed(env={"TAOS_LOCK_FEED_BASE": "file://localhost/x"}, args=["--once"])
        assert result.returncode == 2

    def test_base_url_user_info_refused(self):
        result = self.run_feed(env={"TAOS_LOCK_FEED_BASE": "http://user@127.0.0.1"}, args=["--once"])
        assert result.returncode == 2

    def test_base_url_host_suffix_refused(self):
        result = self.run_feed(env={"TAOS_LOCK_FEED_BASE": "https://127.0.0.1.evil.example"}, args=["--once"])
        assert result.returncode == 2

    def test_base_url_valid_control(self):
        self.start_server(self.default_responses())
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0

    def test_stale_tmp_does_not_wedge_write(self):
        out_dir = self.xdg_runtime / "taos-lock"
        out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        stale = out_dir / "agents.json.tmp"
        stale.write_text("stale")
        old = time.time() - 120
        os.utime(stale, (old, old))

        self.start_server(self.default_responses())
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        agents = self.read_json("agents.json")
        assert agents is not None
        assert agents["data"] == []
        assert not stale.exists()

    def test_slug_trailing_newline_refused(self):
        responses = self.default_responses()
        responses["/auth/lock-widgets"] = (
            200,
            {"Content-Type": "application/json"},
            b'[{"avatar": "/auth/lock-avatar/abc\\n"}]',
        )
        responses["/auth/lock-avatar/abc"] = (200, {"Content-Type": "image/jpeg"}, b'fake')
        self.start_server(responses)
        result = self.run_feed(args=["--once"])
        assert result.returncode == 0
        avatars_dir = self.xdg_runtime / "taos-lock" / "avatars"
        assert not avatars_dir.exists() or not list(avatars_dir.iterdir())


if __name__ == "__main__":
    pytest.main([__file__, "-v"])