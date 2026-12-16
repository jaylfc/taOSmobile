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

At the sitting, Jay approves the pairing:

```sh
/opt/taos/node/venv/bin/python -m tinyagentos.worker.pair <controller-url> --name <name> --state-dir /opt/taos/node/state
systemctl enable --now tinyagentos-worker taos-node-signin
```

Undo: `stage-node.sh --uninstall` removes `/opt/taos/node`, both units and `/etc/taos/node-signin.env`.
