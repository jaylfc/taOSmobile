#!/bin/sh
# run-apps-headless.sh <bundle.tar.gz> <shots dir>: CI only, in an aarch64 Alpine container WITHOUT Qt.
# Verifies the .sha256 checksum, unpacks the bundle into its real path, starts all nine native apps
# headlessly for 10s each through their wrappers, checks for missing library / QML errors, and
# captures 393x873 phone-size screenshots of Messages, Agents, and Decisions.
set -eu
tarball=${1:?usage: run-apps-headless.sh <bundle.tar.gz> <shots dir>}
shots=${2:?usage: run-apps-headless.sh <bundle.tar.gz> <shots dir>}
mkdir -p "$shots"

[ -z "$(find /usr/lib -maxdepth 1 \( -name 'libQt6*' -o -name qt6 \))" ] || {
    echo "this container has Qt: the test would prove nothing" >&2
    exit 1
}

checksum="${tarball}.sha256"
[ -r "$checksum" ] || { echo "missing checksum file: $checksum" >&2; exit 1; }
( cd "$(dirname "$tarball")" && sha256sum -c "$(basename "$checksum")" )

stage=/tmp/stage
rm -rf "$stage"
mkdir -p "$stage"
tar -xzf "$tarball" -C "$stage"
if [ -d "$stage/stage/opt/taos/phone" ]; then
    root="$stage/stage"
else
    root="$stage"
fi

[ -r "$root/opt/taos/phone/VERSION" ] || { echo "missing VERSION in bundle" >&2; exit 1; }
echo "=== Bundle VERSION ==="
cat "$root/opt/taos/phone/VERSION"

mkdir -p /opt/taos /usr/local/bin
rm -rf /opt/taos/phone
cp -a "$root/opt/taos/phone" /opt/taos/phone
for w in "$root"/usr/local/bin/taos-*; do
    install -m755 "$w" "/usr/local/bin/$(basename "$w")"
done

export XDG_RUNTIME_DIR=/tmp/rt HOME=/tmp/home TAOS_SHELL_ENV_FILE=/dev/null
mkdir -p "$XDG_RUNTIME_DIR" "$HOME"
chmod 700 "$XDG_RUNTIME_DIR"

apps="taos-messages taos-decisions taos-projects taos-agents taos-notifications taos-dashboard taos-settings taos-store taos-task"
bad_pat='not found|Error loading|QQmlApplicationEngine failed|module .* is not installed|Cannot mix incompatible Qt|symbol not found'

echo "=== Smoke-testing all 9 apps (QT_QPA_PLATFORM=offscreen, 10s each) ==="
rc=0
for a in $apps; do
    log="/tmp/${a}.log"
    QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software "/usr/local/bin/$a" >"$log" 2>&1 &
    pid=$!
    sleep 10
    if ! kill -0 "$pid" 2>/dev/null; then
        echo "FAIL: $a exited before 10s" >&2
        cat "$log" >&2 || true
        rc=1
    else
        kill "$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
        if grep -E "$bad_pat" "$log" >/dev/null 2>&1; then
            echo "FAIL: $a logged fatal Qt/library error:" >&2
            grep -E "$bad_pat" "$log" >&2
            rc=1
        else
            echo "OK: $a lived 10s cleanly"
        fi
    fi
done
[ "$rc" -eq 0 ] || exit 1

echo "=== Capturing 393x873 phone-size shots (sway + grim) ==="
printf 'output HEADLESS-1 mode 393x873 scale 1\noutput HEADLESS-1 bg #14181f solid_color\ndefault_border none\n' >/tmp/sway.conf
cp /usr/bin/sway /tmp/sway
WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 dbus-run-session -- /tmp/sway -c /tmp/sway.conf >/tmp/sway.log 2>&1 &
sway_pid=$!
n=0
until [ -S "$XDG_RUNTIME_DIR/wayland-1" ]; do
    n=$((n + 1))
    [ "$n" -lt 40 ] || { cat /tmp/sway.log >&2; exit 1; }
    sleep 0.5
done
export WAYLAND_DISPLAY=wayland-1
sleep 1

for a in taos-messages taos-agents taos-decisions; do
    log="/tmp/${a}-shot.log"
    QT_QPA_PLATFORM=wayland QT_QUICK_BACKEND=software "/usr/local/bin/$a" >"$log" 2>&1 &
    pid=$!
    sleep 4
    if ! kill -0 "$pid" 2>/dev/null; then
        echo "FAIL: $a exited before screenshot" >&2
        cat "$log" >&2 || true
        exit 1
    fi
    grim "$shots/${a#taos-}-393x873.png"
    kill "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
    sleep 1
    echo "SHOT: $shots/${a#taos-}-393x873.png ($(wc -c < "$shots/${a#taos-}-393x873.png") bytes)"
done

kill "$sway_pid" 2>/dev/null || true
wait "$sway_pid" 2>/dev/null || true
