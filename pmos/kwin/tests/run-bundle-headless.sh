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
grep -E '^[0-9a-f]{64} [ *](\./)?(bin|lib|plugins|qml|wallpapers)/' "$bundle/MANIFEST" >/tmp/shell.sums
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
# The shared sign-in (tsk-4rdqny): the real program, no controller. 1 = signed out, 2 = controller not reachable; a missing
# library is 127, one that hangs is ended by timeout with another number.
rt=/tmp/rt-signin; mkdir -m700 $rt
sso_rc=0
XDG_RUNTIME_DIR=$rt timeout 20 taos-session status >$rt/out 2>&1 || sso_rc=$?
case $sso_rc in 1|2) echo "taos-session status: exit $sso_rc" ;; *) echo "taos-session status: exit $sso_rc, not 1 or 2" >&2; cat $rt/out >&2; exit 1 ;; esac
# As the phone starts it, it waits for the sign-in service and does not end.
XDG_RUNTIME_DIR=$rt taos-session sso --wait >$rt/wait 2>&1 & w=$!
sleep 3
kill -0 $w 2>/dev/null || { echo "taos-session sso --wait ended by itself" >&2; cat $rt/wait >&2; exit 1; }
kill $w; wait $w 2>/dev/null || true
# The bundle's own session script with the bundle's own phone profile: it must start the taos-session of its own folder, as
# `sso --wait`. The programs beside it are stand-ins that note how they were called; another taos-session is first on PATH.
s=/tmp/signin; mkdir -p $s/own $s/other
for n in taos-kwin-bridge taos-bar taos-launcher taos-session; do
    for d in own other; do
        printf '#!/bin/sh\necho "%s %s $*" >>%s/calls\nexec sleep 60\n' $d $n $s >$s/$d/$n
        chmod +x $s/$d/$n
    done
done
cp /opt/taos/shell/bin/taos-shell-session $s/own/
signin() { env PATH=$s/other:$PATH XDG_RUNTIME_DIR=$rt TAOS_SHELL_ENV_FILE="$bundle/kwin/profiles/mobile/shell.env" $s/own/taos-shell-session "$@"; }
signin start >$s/log 2>&1
n=0
until grep -q ' taos-session ' $s/calls 2>/dev/null; do n=$((n + 1)); [ $n -lt 40 ] || break; sleep 0.25; done
signin stop >>$s/log 2>&1
[ "$(grep ' taos-session ' $s/calls)" = "own taos-session sso --wait" ] || { echo "the phone's session does not start taos-session as sso --wait from its own folder:" >&2; cat $s/calls $s/log >&2; exit 1; }
echo "sign-in: ok"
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

# The look, for the person who decides: the phone's own profile, its bar over its home page over the wallpaper, at the
# size it has now (scale 2) and the larger one. Made-up entries for apps that are on the phone.
apps=$here/../../taos/native/shell/launcher/tests/fixtures/phone-apps
[ -d "$apps" ] || { echo "no $apps" >&2; exit 1; }
mkdir -p /usr/local/share/applications /usr/local/share/icons
for f in "$apps"/*.desktop; do
    case ${f##*/} in
        my.taos.agents.*|my.taos.dashboard.*|my.taos.decisions.*|my.taos.messages.*|my.taos.notifications.*) ;;
        my.taos.projects.*|my.taos.settings.*|my.taos.store.*|my.taos.taostask.*|my.taos.task.*) ;;
        my.taos.*) continue ;;
    esac
    cp "$f" /usr/local/share/applications/
done
cp -r "$here/../../taos/native/apps/icons/hicolor" /usr/local/share/icons/
sock=$(find $XDG_RUNTIME_DIR -name 'sway-ipc*' | head -1)
# taos-kwin-session exports the profile for every program; without it the bar takes its desktop form.
export TAOS_KWIN_PROFILE=mobile
set -a; . "$bundle/kwin/profiles/mobile/shell.env"; set +a
export QT_QUICK_BACKEND=software
case $(taos-wallpaper path --size 1080x2400) in
    /opt/taos/shell/wallpapers/*) ;;
    *) echo "the wallpaper does not come from the installed shell" >&2; rc=1 ;;
esac
for sc in 2 2.75; do for v in dark light; do
    swaymsg -s "$sock" output HEADLESS-1 scale $sc >/dev/null; sleep 1
    export TAOS_THEME_VARIANT=$v
    python3 "$bundle/kwin/wallpaper/taos-kwin-wallpaper" >/tmp/w.log 2>&1 & w=$!
    sleep 3; grim "$shots/wallpaper-$sc-$v.png"
    # Without a picture the program paints one colour, which is not the empty screen either: a PNG of one colour is tiny.
    [ "$(wc -c <"$shots/wallpaper-$sc-$v.png")" -gt 200000 ] || { echo "scale $sc $v: no wallpaper" >&2; cat /tmp/w.log >&2; rc=1; }
    taos-launcher daemon $TAOS_SHELL_ARGS_TAOS_LAUNCHER >/tmp/l.log 2>&1 & l=$!
    taos-bar $TAOS_SHELL_ARGS_TAOS_BAR >/tmp/b.log 2>&1 & b=$!
    sleep 8
    for p in $w $l $b; do kill -0 $p 2>/dev/null || { echo "scale $sc $v: a program ended by itself" >&2; tail -5 /tmp/w.log /tmp/l.log /tmp/b.log >&2; rc=1; }; done
    grim "$shots/look-$sc-$v.png"
    kill $w $l $b 2>/dev/null || true; wait $w $l $b 2>/dev/null || true
done; done
exit $rc
