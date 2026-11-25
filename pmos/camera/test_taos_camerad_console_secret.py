"""camerad asks the controller whether the phone is locked AS THE CONSOLE.

That answer is only given to a caller holding the per-boot console secret, read
from a file that changes every boot. So: the header carries the file's current
content, the file is read on every question, and with no usable file the
question is not asked at all (camerad then treats the phone as locked).
"""
import importlib.machinery
import importlib.util
import json
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("taos-camerad.py")
SECRET = "feedface-0123456789abcdef-CAFE"


class Controller:
    def __init__(self):
        self.seen = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.seen.append(self.headers.get("X-taOS-Console"))
                body = json.dumps({"locked": False, "session": 7}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d/auth/lock-state" % self.srv.server_address[1]


@pytest.fixture
def rig(tmp_path, monkeypatch, capsys):
    lc = types.ModuleType("libcamera")
    lc.CameraManager = types.SimpleNamespace(singleton=lambda: types.SimpleNamespace(cameras=[]))
    monkeypatch.setitem(sys.modules, "libcamera", lc)
    ctl = Controller()
    secret = tmp_path / "console-secret"
    monkeypatch.setenv("TAOS_CAMERAD_DIR", str(tmp_path))
    monkeypatch.setenv("TAOS_LOCK_STATE_URL", ctl.url)
    monkeypatch.setenv("TAOS_CONSOLE_SECRET_FILE", str(secret))
    loader = importlib.machinery.SourceFileLoader("camerad_console_secret_under_test", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    m.ctl, m.secret_file = ctl, secret
    yield m
    ctl.srv.shutdown()
    ctl.srv.server_close()


def test_the_header_is_the_files_secret(rig):
    rig.secret_file.write_text(SECRET + "\n1234-boot\n")
    assert rig.lock_state() == (False, 7)
    assert rig.ctl.seen == [SECRET]


def test_the_file_is_read_on_every_question(rig):
    rig.secret_file.write_text("first-boot-secret\n")
    rig.lock_state()
    rig.secret_file.write_text("second-boot-secret\n")
    rig.lock_state()
    assert rig.ctl.seen == ["first-boot-secret", "second-boot-secret"]


@pytest.mark.parametrize("content", [None, "", "  \n", "has space\n", 'q"uote\n'])
def test_no_usable_secret_means_locked_and_no_request(rig, content, capsys):
    if content is not None:
        rig.secret_file.write_text(content)
    assert rig.lock_state() == (True, None)
    assert rig.ctl.seen == [], "asked the controller without a secret"
    first = capsys.readouterr().err
    assert first.count("console secret") == 1
    rig.lock_state()
    assert "console secret" not in capsys.readouterr().err   # said once


def test_the_constant_header_is_gone(rig):
    rig.secret_file.write_text(SECRET + "\n")
    rig.lock_state()
    assert "1" not in rig.ctl.seen
