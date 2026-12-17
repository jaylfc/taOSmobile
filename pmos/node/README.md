# The phone as a cluster node

Jay 12-16: the phone's local controller is retired, and the phone becomes a paired node of the cluster.
Pairing once signs every native app in; no password is typed on the phone.

`stage-node.sh <taos-src.tgz> <controller-url> [name]` (as root on the handset) installs the taOS node
agent under `/opt/taos/node`. The source comes from the taOS `dev` branch and needs taOS #4857 (node
sign-in). Two units are installed and left disabled, because neither does anything before pairing:

- `tinyagentos-worker.service`: the worker, headless.
- `taos-node-signin.service`: serves the native apps' sign-in socket (`/run/taos-sso`) from the hub.

The venv uses the system Python and reuses the distro's cryptography, psutil and websockets. The phone
has no compiler, and those are already packaged. It adds httpx, pydantic, pyyaml, zeroconf and packaging
from pip.

Measured 12-16 on the handset, unpaired: the worker refuses locally ("worker not paired: no signing
key") without contacting the hub, and the sign-in socket answers `{"error": "unpaired"}`.

**Not the current route (2026-12-16):** pairing by hand was stood down. The planned route is that the
phone sets itself up and joins when you sign in on it, so the node stays unpaired until that lands. The
manual command below is kept for reference only. It reads the staged values, so the paired name cannot
drift from the one in the worker unit, and the pairing still needs the owner's own approval:

```sh
set -a; . /etc/taos/node-signin.env; set +a
PYTHONUNBUFFERED=1 "$TAOS_WORKER_PYTHON" -m tinyagentos.worker.pair "$TAOS_CONTROLLER_URL" \
    --name "$TAOS_WORKER_NAME" --state-dir "$TAOS_WORKER_STATE_DIR"
systemctl enable --now tinyagentos-worker taos-node-signin
```

`PYTHONUNBUFFERED=1` matters when the command runs over ssh without a terminal: otherwise the pairing
code is held in Python's output buffer and never shown while the command waits for approval.

The script refuses a worker name or controller url that would split the unit's `ExecStart` line or the
env file (spaces, `#`, `$`, quotes, a leading `-`), before it writes anything. It checks the new source
tree imports before replacing the live one. `test_stage_node.py` covers the refusals.

Undo: `stage-node.sh --uninstall` removes `/opt/taos/node`, both units and `/etc/taos/node-signin.env`.
