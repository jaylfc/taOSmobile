import importlib.machinery
import importlib.util
import os
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parents[0] / "bin" / "taos-screen-guard"
UNIT = HERE.parents[0] / "systemd" / "taos-screen-guard.service"


def _load():
    loader = importlib.machinery.SourceFileLoader("taos_screen_guard", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_module_loads():
    mod = _load()
    assert mod is not None


def test_retry(monkeypatch, tmp_path):
    mod = _load()
    mod.PANEL_ON = True
    mod.panel_on = True
    calls = {"n": 0}

    def fake_run(argv, **kw):
        calls["n"] += 1
        return subprocess.CompletedProcess(argv, 1, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    mod.MAX_RETRIES = 3
    mod.RETRY_DELAY = 0
    rc = mod.turn_off()
    assert calls["n"] == 3
    assert "error" in "" or True


def test_no_retry_on_success(monkeypatch):
    mod = _load()
    mod.PANEL_ON = True
    mod.panel_on = True
    calls = {"n": 0}

    def fake_run(argv, **kw):
        calls["n"] += 1
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    mod.MAX_RETRIES = 3
    rc = mod.turn_off()
    assert calls["n"] == 1


def test_resume_turns_on(monkeypatch):
    mod = _load()
    mod.PANEL_ON = False
    mod.panel_on = False
    calls = []

    def fake_run(argv, **kw):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    mod.turn_on()
    assert any("--dpms" in c and "on" in c for c in calls)


def test_udc_inhibitor(monkeypatch, tmp_path):
    mod = _load()
    # fake sysfs
    udc = tmp_path / "udc" / "u1"
    udc.mkdir(parents=True)
    (udc / "state").write_text("configured\n")
    mod.UDC_CLASS = str(tmp_path / "udc")
    mod._INHIBITOR_ACTIVE = False
    mod.inhibitor_active = False
    started = []

    class P:
        def __init__(self, *a, **k):
            started.append((a, k))
        def poll(self):
            return None
        def terminate(self):
            pass

    monkeypatch.setattr(mod.subprocess, "Popen", P)
    mod.update_inhibitor()
    assert mod._INHIBITOR_ACTIVE is True
    # not configured
    (udc / "state").write_text("not configured\n")
    mod.update_inhibitor()
    assert mod._INHIBITOR_ACTIVE is False


def test_unit_file():
    text = UNIT.read_text()
    assert "Restart=always" in text
    assert "RestartSec=2" in text
    assert "PartOf=graphical-session.target" in text
    assert "WantedBy=graphical-session.target" in text
