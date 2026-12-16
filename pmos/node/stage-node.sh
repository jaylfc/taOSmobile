#!/bin/sh
# stage-node.sh: stage the taOS node agent on the phone, everything short of pairing.
#
#   stage-node.sh <taos-src.tgz> <controller-url> [worker-name]      (as root on the handset)
#   stage-node.sh --uninstall
#
# The phone's local controller is retired (Jay 12-16): the phone is a paired NODE of the cluster.
# Two units, both installed DISABLED, because neither can do anything until the phone is paired:
#   tinyagentos-worker.service  the worker (headless), same shape as scripts/install-worker.sh's unit
#   taos-node-signin.service    pair once, signed in everywhere: serves the native apps' sign-in socket
#                               (/run/taos-sso) from the hub, so no password is ever typed on the phone
# Layout: /opt/taos/node/src (the tinyagentos package), /opt/taos/node/venv (system python, reusing the
# distro's cryptography/psutil/websockets; httpx, pydantic, pyyaml, zeroconf, packaging from pip),
# /opt/taos/node/state (the pairing key, written by the pair step at the sitting).
# Pair at the sitting (Jay approves): see README.md; the command reads /etc/taos/node-signin.env,
# then: systemctl enable --now tinyagentos-worker taos-node-signin
set -eu
N=/opt/taos/node
UNITS="/etc/systemd/system/tinyagentos-worker.service /etc/systemd/system/taos-node-signin.service"

if [ "${1:-}" = "--uninstall" ]; then
    systemctl disable --now tinyagentos-worker taos-node-signin 2>/dev/null || true
    rm -f $UNITS /etc/taos/node-signin.env    # $UNITS: two fixed paths, split on purpose
    rmdir /etc/taos 2>/dev/null || true
    systemctl daemon-reload
    rm -rf "$N"
    echo "removed $N, its units and /etc/taos/node-signin.env"
    exit 0
fi

src=${1:?usage: stage-node.sh <taos-src.tgz> <controller-url> [worker-name] | --uninstall}
url=${2:?controller url}
name=${3-}
[ -n "$name" ] || name=$(hostname 2>/dev/null || true)

# Both values land unquoted in the unit's ExecStart and in an EnvironmentFile, so refuse anything
# that systemd would split or reinterpret, before the first write.
case $name in
    ''|-*|*[!A-Za-z0-9._-]*) echo "refusing: worker name '$name' (letters, digits, . _ - only)" >&2; exit 1 ;;
esac
case $url in
    https://*) ;;
    *) echo "refusing: the controller url must be https" >&2; exit 1 ;;
esac
case ${url#https://} in
    ''|*[!A-Za-z0-9.:/_~%+-]*) echo "refusing: controller url '$url' (host, port and path only)" >&2; exit 1 ;;
esac
[ -f "$src" ] || { echo "no such tarball: $src" >&2; exit 1; }

# Unpack beside the live tree and check it before anything is replaced or written.
mkdir -p "$N/state"
chmod 700 "$N/state"
rm -rf "$N/src.new"
mkdir -p "$N/src.new"
tar -xzf "$src" -C "$N/src.new"
[ -f "$N/src.new/tinyagentos/worker/node_signin.py" ] || { echo "no node_signin.py in $src (needs taOS #4857)" >&2; exit 1; }
[ -f "$N/src.new/systemd/taos-node-signin.service" ] || { echo "no systemd/taos-node-signin.service in $src" >&2; exit 1; }

[ -x "$N/venv/bin/python" ] || python3 -m venv --system-site-packages "$N/venv"
"$N/venv/bin/pip" install --quiet --disable-pip-version-check httpx pydantic pyyaml zeroconf packaging
# The modules the units actually run must import from the NEW tree before it goes live.
PYTHONPATH="$N/src.new" "$N/venv/bin/python" -c 'import tinyagentos.worker.__main__, tinyagentos.worker.pair, tinyagentos.worker.node_signin'

rm -rf "$N/src"
mv "$N/src.new" "$N/src"
# the package itself, from the source tree (no build step, no network)
site=$("$N/venv/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
echo "$N/src" > "$site/taos-node-src.pth"

cat > /etc/systemd/system/tinyagentos-worker.service <<EOF
[Unit]
Description=TinyAgentOS Worker (phone node)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$N/src
ExecStart=$N/venv/bin/python -m tinyagentos.worker $url --name $name --headless
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1
Environment=TAOS_WORKER_STATE_DIR=$N/state

[Install]
WantedBy=multi-user.target
EOF

mkdir -p /etc/taos
cat > /etc/taos/node-signin.env <<EOF
TAOS_WORKER_PYTHON=$N/venv/bin/python
TAOS_CONTROLLER_URL=$url
TAOS_WORKER_NAME=$name
TAOS_WORKER_STATE_DIR=$N/state
EOF
install -m 0644 "$N/src/systemd/taos-node-signin.service" /etc/systemd/system/taos-node-signin.service
systemctl daemon-reload
echo "staged $N for $name -> $url; units installed DISABLED (pair first). Undo: $0 --uninstall"
