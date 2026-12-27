#!/bin/sh
# power-menu-headless.sh <picture>: part of run-bundle-headless.sh, inside its own session bus. The bundle's power menu
# opens and closes on an unlocked stand-in lock, and does not open when it is locked or when no lock answers.
set -eu
shot=${1:?}
here=$(cd "$(dirname "$0")" && pwd)
t=$(mktemp -d)
# The second tap runs this instead of systemctl. Nothing taps here, so it must never run.
printf '#!/bin/sh\necho "$*" >>%s/ran\n' "$t" >"$t/power"
chmod +x "$t/power"
export TAOS_POWER_MENU_CMD="$t/power"
lock= menu=
trap 'kill $lock $menu 2>/dev/null || true' EXIT
fail() { echo "power menu: $*" >&2; [ ! -f "$t/log" ] || tail -n 20 "$t/log" >&2; exit 1; }
want() { # <exit code> <words>: what show must say when it may not open
    rc=0
    timeout 10 taos-power-menu show >"$t/log" 2>&1 || rc=$?
    [ "$rc" = "$1" ] || fail "show with $2: exit $rc, not $1"
}
stand_in() {
    python3 "$here/stand_in_lock.py" "$1" >"$t/lock" 2>&1 & lock=$!
    n=0
    until grep -q ready "$t/lock"; do n=$((n + 1)); [ $n -lt 40 ] || { cat "$t/lock" >&2; fail "no stand-in lock"; }; sleep 0.25; done
}

want 3 "no lock service"
stand_in locked
want 3 "a locked screen"
kill "$lock"; wait "$lock" 2>/dev/null || true

stand_in unlocked
taos-power-menu show >"$t/log" 2>&1 & menu=$!
n=0
until [ "$(taos-power-menu status)" = '{"open":true}' ]; do
    n=$((n + 1)); [ $n -lt 40 ] || fail "did not open in 10 s"
    kill -0 "$menu" 2>/dev/null || fail "ended by itself"
    sleep 0.25
done
sleep 1
grim "$shot"
taos-power-menu hide
rc=0; wait "$menu" || rc=$?
[ "$rc" = 0 ] || fail "hide: show ended with $rc"
[ "$(taos-power-menu status)" = '{"open":false}' ] || fail "still open after hide"
[ ! -e "$t/ran" ] || fail "the command ran without a tap: $(cat "$t/ran")"
