"""demod rings the lock screen's scripted call AS THE CONSOLE.

The controller only accepts /auth/lock-call/* from a caller holding the
per-boot console secret, read here from a file on every request because it
changes every boot. No usable file: the request is not made, the caller is told
why, and it is logged once.
"""
import importlib.machinery
import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("taos-demod.py")
SECRET = "d3m0d-0123456789abcdef-BEEF"


class Controller:
    def __init__(self):
        self.seen = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                outer.seen.append((self.path, self.headers.get("X-taOS-Console"),
                                   self.headers.get("Content-Type")))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *a):
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    ctl = Controller()
    secret = tmp_path / "console-secret"
    monkeypatch.setenv("TAOS_DEMOD_CONTROLLER", ctl.url)
    monkeypatch.setenv("TAOS_CONSOLE_SECRET_FILE", str(secret))
    loader = importlib.machinery.SourceFileLoader("demod_console_secret_under_test", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    m.ctl, m.secret_file = ctl, secret
    yield m
    ctl.srv.shutdown()
    ctl.srv.server_close()


def test_the_header_is_the_files_secret(rig):
    rig.secret_file.write_text(SECRET + "\n1234-boot\n")
    assert rig._controller_post("/auth/lock-call/ring") == {"ok": True}
    assert rig.ctl.seen == [("/auth/lock-call/ring", SECRET, "application/json")]


def test_the_file_is_read_on_every_request(rig):
    rig.secret_file.write_text("first-boot\n")
    rig._controller_post("/auth/lock-call/ring")
    rig.secret_file.write_text("second-boot\n")
    rig._controller_post("/auth/lock-call/reset")
    assert [s[1] for s in rig.ctl.seen] == ["first-boot", "second-boot"]


@pytest.mark.parametrize("content", [None, "", "  \n", "has space\n", 'q"uote\n'])
def test_no_usable_secret_means_no_request_and_says_why(rig, content, capsys):
    if content is not None:
        rig.secret_file.write_text(content)
    out = rig._controller_post("/auth/lock-call/ring")
    assert out["ok"] is False and "console secret" in out["error"], out
    assert rig.ctl.seen == [], "called the controller without a secret"
    assert capsys.readouterr().err.count("console secret") == 1
    rig._controller_post("/auth/lock-call/ring")
    assert "console secret" not in capsys.readouterr().err   # logged once


def test_the_constant_header_is_gone(rig):
    rig.secret_file.write_text(SECRET + "\n")
    rig._controller_post("/auth/lock-call/ring")
    assert rig.ctl.seen[0][1] != "1"
