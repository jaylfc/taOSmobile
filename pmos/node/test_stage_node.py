"""stage-node.sh must refuse a name or url that would split or corrupt the systemd unit and the env
file, BEFORE it writes anything (review of taOSmobile #75). Runs unprivileged: a refused input never
reaches the first write, and the control's tarball does not exist, so nothing under /opt or /etc is
touched."""
import os
import subprocess
import pytest

SCRIPT = os.path.join(os.path.dirname(__file__), "stage-node.sh")
URL = "https://hub.example"


def run(*args):
    p = subprocess.run(["sh", SCRIPT, *args], capture_output=True, text=True, timeout=30)
    return p.returncode, p.stderr


@pytest.mark.parametrize("name", ["jay phone", "a\tb", "a\nb", "x#y", "a$b", 'q"q', "-lead"])
def test_bad_name_is_refused_before_any_write(name):
    rc, err = run("/nonexistent.tgz", URL, name)
    assert rc == 1, err
    assert "refusing: worker name" in err, err


@pytest.mark.parametrize("url", ["https://hub.example/a b", "https://hub.example/#x", "https://h/$x",
                                 'https://h/"x', "http://hub.example", "https://"])
def test_bad_url_is_refused_before_any_write(url):
    rc, err = run("/nonexistent.tgz", url, "taosmobile")
    assert rc == 1, err
    assert "refusing:" in err and "url" in err, err


def test_good_input_passes_validation_and_stops_at_the_missing_tarball():
    # the control: valid values are NOT refused; the run stops at the tarball check instead
    rc, err = run("/nonexistent.tgz", URL, "taosmobile")
    assert rc == 1, err
    assert "refusing" not in err, err
    assert "no such tarball" in err, err
