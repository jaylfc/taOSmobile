#!/bin/sh
# run-bundle-headless.sh <bundle> <shots dir>: CI only, in an aarch64 Alpine container WITHOUT Qt, like a phone whose own
# Qt does not fit. Installs the bundle with the real installer into a fake root, moves the shell to its real place and
# starts the bar, the home screen and the power menu on a headless phone-size screen.
set -eu
bundle=${1:?} shots=${2:?}
here=$(cd "$(dirname "$0")/.." && pwd)
mkdir -p "$shots"
[ -z "$(find /usr/lib -maxdepth 1 \( -name 'libQt6*' -o -name qt6 \))" ] || { echo "this container has Qt: the test would prove nothing" >&2; exit 1; }

R=/tmp/root S=/tmp/stubs
# Stand-ins, only as much as the installer and its PIN check look at: a password that is set (no real hash) and a login rule.
mkdir -p $R/etc/pam.d $R/etc/polkit-1/rules.d $R/etc/systemd/system $R/etc/systemd/user $R/usr/local/bin $R/var/lib $R/home/jay $S
echo 'ID="postmarketos"' >$R/etc/os-release
echo 'jay:x:10000:10000::/home/jay:/bin/sh' >$R/etc/passwd
echo 'jay:$6$salt$hash:19000:0:::::' >$R/etc/shadow
echo 'auth include base-auth' >$R/etc/pam.d/kde
cat >$S/systemctl <<'EOF'
#!/bin/sh
case "$*" in
"is-enabled taos-kiosk.service") echo enabled ;;
"is-enabled taos-screen.service") echo disabled ;;
"is-enabled taos-mobile.service") echo static ;;
"is-active taos-mobile.service") echo inactive ;;
daemon-reload) ;;
*) echo "systemctl $*: not expected" >&2; exit 1 ;;
esac
EOF
chmod +x $S/systemctl
find $R | sort >/tmp/before
PATH=$S:$PATH sh "$here/install-native-session.sh" --bundle "$bundle" --root $R
[ -x $R/opt/taos/kwin/bin/taos-kwin-session ]
# What is installed is what was built, file by file.
grep -E '^[0-9a-f]{64} [ *](\./)?(bin|lib|plugins|qml)/' "$bundle/MANIFEST" >/tmp/shell.sums
(cd $R/opt/taos/shell && sha256sum -c /tmp/shell.sums >/tmp/shell.check 2>&1) || { grep -v ': OK$' /tmp/shell.check >&2; exit 1; }
[ "$(find $R/opt/taos/shell -type f ! -name MANIFEST | wc -l)" = "$(wc -l </tmp/shell.sums)" ] || { echo "files installed that the MANIFEST does not list" >&2; exit 1; }
mkdir -p /opt/taos
cp -a $R/opt/taos/shell /opt/taos/shell
PATH=$S:$PATH sh "$here/install-native-session.sh" --uninstall --root $R
find $R | sort | diff /tmp/before -

export PATH=/opt/taos/shell/bin:$PATH XDG_RUNTIME_DIR=/tmp/rt HOME=/tmp/home
mkdir -p $XDG_RUNTIME_DIR $HOME
chmod 700 $XDG_RUNTIME_DIR
taos-bar --version
taos-launcher --version
# taos-session is in the bundle (tsk-4rdqny). With a fresh XDG_RUNTIME_DIR and no controller it must answer
# within 20 s with exit 1 or 2 (signed out / controller unreachable) and no missing library. A missing library
# is exit 127 from the loader, and "not found" in the output; both fail here. The 20 s bound is the timeout's.
rt2=$(mktemp -d); chmod 700 "$rt2"
rc=0
XDG_RUNTIME_DIR=$rt2 timeout 20 taos-session status >"$rt2/out" 2>&1 || rc=$?
case $rc in
    1|2) ;;  # signed out, or controller unreachable: both are a real answer, not a crash
    127) echo "taos-session status: a library is missing (exit 127)" >&2; rc=1 ;;
    *) echo "taos-session status: exit $rc, not 1 or 2" >&2; rc=1 ;;
esac
grep -qi "not found\|error while loading\|cannot open shared" "$rt2/out" && { echo "taos-session status: a library is missing" >&2; rc=1; }
rm -rf "$rt2"
[ "$rc" = 0 ] || exit 1
# The real taos-shell-session must start taos-session as `sso --wait` (tsk-4rdqny). A stand-in that records its
# argv takes the place of the real taos-session in a private bin dir; the supervisor execs it with the args the
# session gives it. Asserting the recorded argv proves the session passes `sso --wait`, not something else.
sso=$(mktemp -d); sbin=$(mktemp -d)
printf '#!/bin/sh\nprintf "%%s\\n" "$@" >"$SSO_ARGS"\nwhile :; do sleep 1; done\n' >"$sbin/taos-session"
chmod +x "$sbin/taos-session"
export SSO_ARGS=$sso/args
rm -f "$SSO_ARGS"
TAOS_SHELL_BIN_DIR=$sbin TAOS_SHELL_COMPONENTS=taos-session TAOS_SHELL_ARGS_TAOS_SESSION="sso --wait" \
    PATH=/opt/taos/shell/bin:$PATH taos-shell-session start >/tmp/sso-start.log 2>&1
n=0
until [ -f "$SSO_ARGS" ]; do n=$((n + 1)); [ $n -lt 40 ] || break; sleep 0.25; done
got=$(cat "$SSO_ARGS" 2>/dev/null | tr '\n' ' ' | sed 's/ *$//')
[ "$got" = "sso --wait" ] || { echo "taos-shell-session started taos-session with [$got], not [sso --wait]" >&2; cat /tmp/sso-start.log >&2; rc=1; }
taos-shell-session stop taos-session >/dev/null 2>&1 || true
rm -rf "$sso" "$sbin"
[ "$rc" = 0 ] || exit 1
printf 'output HEADLESS-1 mode 1080x2400 scale 2.5\noutput HEADLESS-1 bg #203040 solid_color\n' >/tmp/sway.conf
# A copy: the packaged file has a capability (sys_nice) that a container may not grant, and then it cannot start.
cp /usr/bin/sway /tmp/sway
WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 dbus-run-session -- /tmp/sway -c /tmp/sway.conf >/tmp/sway.log 2>&1 &
n=0
until [ -S $XDG_RUNTIME_DIR/wayland-1 ]; do n=$((n + 1)); [ $n -lt 40 ] || { cat /tmp/sway.log; exit 1; }; sleep 0.5; done
export WAYLAND_DISPLAY=wayland-1
sleep 1
grim "$shots/empty.png"
rc=0
for gl in software egl; do
    [ $gl = egl ] || export QT_QUICK_BACKEND=software
    taos-launcher daemon --home >/tmp/launcher-$gl.log 2>&1 & l=$!
    taos-bar >/tmp/bar-$gl.log 2>&1 & b=$!
    sleep 8
    for p in $l $b; do kill -0 $p 2>/dev/null || { echo "$gl: a program ended by itself" >&2; rc=1; }; done
    grim "$shots/shell-$gl.png" || rc=1
    dbus-run-session -- sh "$here/tests/power-menu-headless.sh" "$shots/power-menu-$gl.png" || rc=1
    cmp -s "$shots/shell-$gl.png" "$shots/power-menu-$gl.png" && { echo "$gl: the power menu drew nothing" >&2; rc=1; }
    cmp -s "$shots/empty.png" "$shots/shell-$gl.png" && { echo "$gl: nothing was drawn" >&2; rc=1; }
    kill $l $b 2>/dev/null || true
    wait $l $b 2>/dev/null || true
    unset QT_QUICK_BACKEND
    echo "== $gl"; tail -n 20 /tmp/launcher-$gl.log /tmp/bar-$gl.log
done
exit $rc
