#!/bin/sh
# run-apps-headless.sh <bundle.tar.gz> <shots dir>: CI only, in an aarch64 Alpine container WITHOUT Qt.
# Exercises install-bundle.sh (bad sha256, first install, upgrade, --rollback, halfway-broken install,
# clean install), starts all nine native apps headlessly for 10s each through their wrappers, checks
# for missing library / QML runtime errors, and captures 393x873 phone-size screenshots of Messages,
# Agents, and Decisions.
set -eu
tarball=${1:?usage: run-apps-headless.sh <bundle.tar.gz> <shots dir>}
shots=${2:?usage: run-apps-headless.sh <bundle.tar.gz> <shots dir>}
here=$(cd "$(dirname "$0")/.." && pwd)
installer="$here/install-bundle.sh"
mkdir -p "$shots"

[ -z "$(find /usr/lib -maxdepth 1 \( -name 'libQt6*' -o -name qt6 \))" ] || {
    echo "this container has Qt: the test would prove nothing" >&2
    exit 1
}

echo "=== Exercising install-bundle.sh (bad sha256, install, upgrade, rollback, halfway failure) ==="
tdir=/tmp/install-check
rm -rf "$tdir"
mkdir -p "$tdir/bad" "$tdir/broken"

cp "$tarball" "$tdir/bad/bundle.tar.gz"
printf '%064d  bundle.tar.gz\n' 0 > "$tdir/bad/bundle.tar.gz.sha256"
if timeout 60 sh "$installer" "$tdir/bad/bundle.tar.gz" </dev/null >/tmp/inst-bad.log 2>&1; then
    echo "FAIL: install-bundle.sh accepted a wrong sha256" >&2
    exit 1
fi
[ ! -e /opt/taos/phone ] || { echo "FAIL: wrong sha256 changed /opt/taos/phone" >&2; exit 1; }
echo "OK: wrong sha256 refused without changes"

timeout 60 sh "$installer" "$tarball" </dev/null
[ -r /opt/taos/phone/VERSION ] || { echo "missing VERSION after first install" >&2; exit 1; }
echo "=== Bundle VERSION ==="
cat /opt/taos/phone/VERSION

# Second install over it keeps /opt/taos/phone.prev.
timeout 60 sh "$installer" "$tarball" </dev/null
[ -r /opt/taos/phone.prev/MANIFEST ] || { echo "FAIL: missing /opt/taos/phone.prev after upgrade" >&2; exit 1; }
echo "OK: upgrade kept /opt/taos/phone.prev"

# Rollback restores previous version cleanly.
timeout 60 sh "$installer" --rollback </dev/null
[ -r /opt/taos/phone/MANIFEST ] || { echo "FAIL: rollback lost /opt/taos/phone" >&2; exit 1; }
echo "OK: --rollback succeeded"

# Halfway-broken install (MANIFEST lists a file missing from the stage) must fail and leave previous version intact.
tar -xzf "$tarball" -C "$tdir/broken"
echo "./usr/local/bin/taos-missing-file" >> "$tdir/broken/opt/taos/phone/MANIFEST"
if timeout 60 sh "$installer" "$tdir/broken" </dev/null >/tmp/inst-broken.log 2>&1; then
    echo "FAIL: halfway-broken install succeeded" >&2
    exit 1
fi
cmp -s /opt/taos/phone/MANIFEST "$tdir/broken/opt/taos/phone/MANIFEST" && {
    echo "FAIL: halfway-broken install replaced /opt/taos/phone/MANIFEST" >&2
    exit 1
}
echo "OK: halfway-broken install failed and left previous version intact"

# Real install-shim failure under busybox sh: fail on the 2nd outside file during upgrade.
mkdir -p "$tdir/shim" "$tdir/v1check"
cp /opt/taos/phone/VERSION "$tdir/v1check/VERSION"
cp /usr/local/bin/taos-messages "$tdir/v1check/taos-messages"
cp /usr/local/bin/taos-agents "$tdir/v1check/taos-agents"
real_install=$(command -v install)
cat >"$tdir/shim/install" <<EOF
#!/bin/sh
state="$tdir/shim/count"
dst=""
for arg in "\$@"; do dst="\$arg"; done
count=0
[ -f "\$state" ] && count=\$(cat "\$state")
case "\$dst" in
    /usr/local/*)
        count=\$((count + 1)); echo "\$count" >"\$state"
        if [ "\$count" -eq 2 ]; then echo "shim: fail on 2nd outside file" >&2; exit 1; fi
        ;;
esac
exec "$real_install" "\$@"
EOF
chmod 755 "$tdir/shim/install"
if PATH="$tdir/shim:$PATH" timeout 60 sh "$installer" "$tarball" </dev/null >/tmp/inst-shim.log 2>&1; then
    echo "FAIL: install-shim failure succeeded" >&2
    exit 1
fi
cmp -s "$tdir/v1check/VERSION" /opt/taos/phone/VERSION || { echo "FAIL: shim failure corrupted VERSION" >&2; exit 1; }
cmp -s "$tdir/v1check/taos-messages" /usr/local/bin/taos-messages || { echo "FAIL: shim failure corrupted taos-messages wrapper" >&2; exit 1; }
cmp -s "$tdir/v1check/taos-agents" /usr/local/bin/taos-agents || { echo "FAIL: shim failure corrupted taos-agents wrapper" >&2; exit 1; }
[ ! -e /opt/taos/phone.new ] || { echo "FAIL: shim failure left /opt/taos/phone.new" >&2; exit 1; }
echo "OK: install-shim failure rolled back cleanly under busybox sh"

# Final clean install before launching apps.
timeout 60 sh "$installer" "$tarball" </dev/null
rm -rf "$tdir"

export XDG_RUNTIME_DIR=/tmp/rt HOME=/tmp/home TAOS_SHELL_ENV_FILE=/dev/null
mkdir -p "$XDG_RUNTIME_DIR" "$HOME"
chmod 700 "$XDG_RUNTIME_DIR"

apps="taos-messages taos-decisions taos-projects taos-agents taos-notifications taos-dashboard taos-settings taos-store taos-task"
bad_pat='not found|Error loading|QQmlApplicationEngine failed|module .* is not installed|Cannot mix incompatible Qt|symbol not found|\.qml:[0-9]+|ReferenceError|TypeError|Binding loop'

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
            echo "FAIL: $a logged fatal Qt/QML/library error:" >&2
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
