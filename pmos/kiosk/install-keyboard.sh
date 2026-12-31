#!/bin/sh
# Install the system on-screen keyboard on the handset. Run as root ON the
# device, with the kiosk session running.
#
# The keyboard itself (wrapper, `taos-kiosk-settings`, theme packages) lives
# in taOS's shared session/ layer and is taken from the taOS checkout on the
# device, never copied into this repo. The handset still installs its OWN
# sway-kiosk.conf and launcher from here (the power key, volume keys and
# sensor blocks are not in the generic config), so taOS's install-session.sh
# must not be run on it: that would replace the config and drop those
# bindings. That duplication is the debt taOSmobile #20 removes.
#
# tsk-2wzrkw: S1 renamed the theme/keyboard tool in taOS's session/ from
# `taos-session` to `taos-kiosk-settings`. This installer takes the NEW name.
# A checkout that still has only the old name is refused before anything is
# changed. An old /usr/local/bin/taos-session left over from a previous
# install is removed, but ONLY when it is a regular file (not a link) whose
# second line is the old tool's marker; the sign-in client or a link under
# that name is never touched.
#
# TAOS_ROOT prefixes every absolute path, so the installer can be exercised
# under a temp dir (the tests) without touching the real /usr/local. Empty by
# default: a real install runs against the real root.
set -eu
HERE="$(dirname "$0")"
SRC="${TAOS_SESSION_SRC:-/root/tinyagentos/session}"
ROOT="${TAOS_ROOT:-}"
[ "$(id -u)" = 0 ] || { echo "FAIL: must run as root"; exit 1; }
# Require the NEW tool before anything is changed. A checkout with only the old
# name is an old checkout: stop, and say why.
[ -r "$SRC/bin/taos-kiosk-settings" ] || {
    echo "FAIL: $SRC/bin/taos-kiosk-settings is missing. This taOS checkout is older than the renamed settings tool (S1 renamed session/taos-session to taos-kiosk-settings); update it first."; exit 1; }
for f in bin/taos-kiosk-keyboard themes/taos-default/theme.json; do
    [ -r "$SRC/$f" ] || { echo "FAIL: $SRC/$f missing (taOS checkout too old for the system keyboard?)"; exit 1; }
done
# Control for the grep below: an unreadable config would also "lack" the line.
[ -r "$HERE/etc/sway-kiosk.conf" ] || { echo "FAIL: $HERE/etc/sway-kiosk.conf not readable"; exit 1; }
grep -q '^include /etc/taos/sway.d/\*\.conf$' "$HERE/etc/sway-kiosk.conf" || {
    echo "FAIL: this checkout's sway-kiosk.conf has no sway.d include, the keyboard drop-in would never load"; exit 1; }

apk info -e squeekboard >/dev/null 2>&1 || apk add squeekboard
[ -x "$ROOT/usr/bin/squeekboard" ] || { echo "FAIL: squeekboard missing after install"; exit 1; }

# The new tool and the new wrapper first, so the wrapper is never without its
# tool at any step (the wrapper finds taos-kiosk-settings as a sibling).
install -m 755 "$SRC/bin/taos-kiosk-settings" "$ROOT/usr/local/bin/taos-kiosk-settings"
install -m 755 "$SRC/bin/taos-kiosk-keyboard" "$ROOT/usr/local/bin/taos-kiosk-keyboard"
for s in taos-kiosk-settings taos-kiosk-keyboard; do
    sh -n "$ROOT/usr/local/bin/$s" || { echo "FAIL: installed $s is not valid sh"; exit 1; }
done
install -d -m 755 "$ROOT/usr/share/taos/themes" "$ROOT/etc/taos/sway.d"
cp -R "$SRC/themes/." "$ROOT/usr/share/taos/themes/"
chmod -R a+rX "$ROOT/usr/share/taos/themes"
[ -d "$ROOT/var/lib/taos" ] || install -d -m 755 "$ROOT/var/lib/taos"
# The session dir belongs to the taos user on a real device. Under TAOS_ROOT (a temp root for
# tests) there is no taos user, so the chown is skipped; a real install (ROOT empty) still chowns.
if [ -n "$ROOT" ]; then
    install -d -m 755 "$ROOT/var/lib/taos/session"
else
    install -d -m 755 -o taos "$ROOT/var/lib/taos/session"
fi

# The handset's own launcher (IME flags) and config (sway.d include).
install -m 755 "$HERE/bin/taos-kiosk-launch" "$ROOT/usr/local/bin/taos-kiosk-launch"
grep -q -- '--enable-wayland-ime' "$ROOT/usr/local/bin/taos-kiosk-launch" || {
    echo "FAIL: installed launcher has no IME flags, the keyboard would never auto-show"; exit 1; }
install -m 644 "$HERE/etc/sway-kiosk.conf" "$ROOT/etc/taos/sway-kiosk.conf"

# Now, and only now, remove an old /usr/local/bin/taos-session left over from a
# previous install. ONLY a regular file (not a link) whose second line starts
# with the old tool's marker. The sign-in client or a link under that name is
# never touched.
old="$ROOT/usr/local/bin/taos-session"
if [ -f "$old" ] && [ ! -L "$old" ]; then
    if [ "$(sed -n '2p' "$old")" = "# taos-session -- per-device session settings: the theme and the system keyboard." ]; then
        rm -f "$old"
    fi
fi

# Writes the drop-in and the screen-keyboard-enabled gsetting, reads it back.
"$ROOT/usr/local/bin/taos-kiosk-settings" keyboard on || { echo "FAIL: taos-kiosk-settings keyboard on failed"; exit 1; }
[ -s "$ROOT/etc/taos/sway.d/50-keyboard.conf" ] || { echo "FAIL: keyboard drop-in missing"; exit 1; }
"$ROOT/usr/local/bin/taos-kiosk-settings" resolve-theme >/dev/null || { echo "FAIL: no usable keyboard theme installed"; exit 1; }
echo "install-keyboard: ok. Restart the kiosk to load it: systemctl restart taos-kiosk"
echo "NOT PROVEN by this script: that the keyboard shows on the glass. Focus a text field and look."
