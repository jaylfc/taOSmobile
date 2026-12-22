#!/bin/sh
# Starts the phone session's real units on a real systemd, with stand-ins for KWin, the kiosk and Plasma Mobile.
# It installs units and an account, so it runs only on a throwaway machine (the CI runner, a VM): as root, with
# TAOS_THROWAWAY=1. Exit 1 when any check fails.
#   1. STARTS starts in a row (20): each time the SESSION holds the login on tty1, and the ready check holds none.
#   2. a session that never gets ready, and one that ends while it starts, at once or two seconds into the ready check,
#      "cleanly" or with an error: the kiosk comes back.
#   3. switching to Plasma Mobile, or stopping the session, while the ready check still waits: no kiosk on top.
set -u
STARTS=${STARTS:-20}
KWIN=$(cd "$(dirname "$0")/.." && pwd)
[ "${TAOS_THROWAWAY:-}" = 1 ] && [ "$(id -u)" = 0 ] || { echo "refused: needs root and TAOS_THROWAWAY=1 (a throwaway machine)" >&2; exit 2; }
[ ! -e /etc/systemd/system/taos-kiosk.service ] && [ ! -e /opt/taos ] || { echo "refused: this machine has taOS on it" >&2; exit 2; }
LOG=/run/taos-start-test
READY=/usr/local/bin/taos-mobile-ready
bad=0
fail() { echo "FAIL: $*"; bad=1; }
state() { systemctl is-active "$1.service"; }
# wait_for SECONDS UNIT STATE
wait_for() {
    n=$(($1 * 5))
    while [ "$n" -gt 0 ]; do
        [ "$(state "$2")" = "$3" ] && return 0
        sleep 0.2; n=$((n - 1))
    done
    return 1
}
mode() { echo "$1" >"$LOG.mode"; }
reset() {
    systemctl stop taos-mobile.service taos-kiosk.service plasma-mobile.service
    [ ! -e /etc/systemd/system/taos-mobile-ready.service ] || systemctl stop taos-mobile-ready.service
    systemctl reset-failed
    : >"$LOG"
}

# ---- stand-ins ------------------------------------------------------------------------------------------------
[ -e /dev/tty0 ] || { echo "refused: no virtual terminals here" >&2; exit 2; }
useradd --uid 10000 --user-group --create-home taosphone || exit 2
: >"$LOG"; chmod 666 "$LOG"
mkdir -p /opt/taos/kwin/bin
cat >/opt/taos/kwin/bin/taos-kwin-session <<'S'
#!/bin/sh
echo "MAIN session=${XDG_SESSION_ID:-none} vt=${XDG_VTNR:-none} rt=${XDG_RUNTIME_DIR:-none}" >>/run/taos-start-test
case $(cat /run/taos-start-test.mode) in
ends) exit 0 ;;
ends-later) sleep 2; echo "MAIN ends" >>/run/taos-start-test; exit 0 ;;
fails-later) sleep 2; echo "MAIN ends" >>/run/taos-start-test; exit 1 ;;
esac
for s in HUP TERM; do trap "echo 'MAIN got SIG$s' >>/run/taos-start-test; exit 0" $s; done
while :; do sleep 1 & wait $!; done
S
printf '#!/bin/sh\nexit 0\n' >/usr/local/bin/taos-mobile-pin-check
cp "$KWIN/bin/taos-mobile-ready" "$READY.real"
cat >"$READY" <<'S'
#!/bin/sh
echo "READY session=${XDG_SESSION_ID:-none} vt=${XDG_VTNR:-none}" >>/run/taos-start-test
[ "$(cat /run/taos-start-test.mode)" != ready ] || exit 0
TAOS_MOBILE_READY_SECS=6 exec /usr/local/bin/taos-mobile-ready.real
S
chmod 755 /opt/taos/kwin/bin/taos-kwin-session /usr/local/bin/taos-mobile-pin-check "$READY" "$READY.real"
cp "$KWIN"/systemd/taos-mobile*.service /etc/systemd/system/
for u in taos-kiosk plasma-mobile; do
    [ "$u" = taos-kiosk ] && other=plasma-mobile || other=taos-kiosk
    printf '[Unit]\nConflicts=%s.service getty@tty1.service\n[Service]\nExecStart=/bin/sleep infinity\n' "$other" >"/etc/systemd/system/$u.service"
done
# Many starts in a row are the test, not a fault.
mkdir -p /etc/systemd/system/taos-mobile.service.d
printf '[Unit]\nStartLimitIntervalSec=0\n' >/etc/systemd/system/taos-mobile.service.d/test.conf
systemctl daemon-reload

# ---- 1: who gets the login ------------------------------------------------------------------------------------
i=0
while [ "$i" -lt "$STARTS" ]; do
    i=$((i + 1))
    mode ready; reset
    systemctl start taos-mobile.service || fail "start $i: systemctl start failed"
    sleep 1.5
    echo "start $i: state=$(state taos-mobile), $(tr '\n' ';' <"$LOG")"
    [ "$(state taos-mobile)" = active ] || fail "start $i: the session is $(state taos-mobile)"
    grep -Eq '^MAIN session=[^ ]+ vt=1 rt=/run/user/10000$' "$LOG" && ! grep -q '^MAIN session=none' "$LOG" || fail "start $i: the session has no login on tty1"
    grep -q '^READY session=none' "$LOG" || fail "start $i: the ready check did not run, or took a login"
    ! grep -q 'MAIN got SIG' "$LOG" || fail "start $i: the session was signalled"
done

# ---- 2: the way back ------------------------------------------------------------------------------------------
for m in hangs ends ends-later fails-later; do
    mode "$m"; reset
    systemctl start --no-block taos-mobile.service
    wait_for 25 taos-kiosk active || fail "$m: the kiosk did not come back (session $(state taos-mobile))"
    sleep 1
    [ "$(state taos-mobile)" != active ] || fail "$m: the session still runs under the kiosk"
    # Both of them really were in the ready check when the session ended.
    case $m in *-later) [ "$(sed 's/ .*//' "$LOG" | sort | tr '\n' ' ')" = "MAIN MAIN READY " ] && tail -n 1 "$LOG" | grep -qx 'MAIN ends' ||
        fail "$m: the session did not end during the ready check: $(tr '\n' ';' <"$LOG")" ;; esac
    # An error brings the kiosk back by the session's own OnFailure, at once. The ready check would do it too, seconds later,
    # and hide a broken OnFailure: then it is "failed". Stopped by the kiosk's start it is "inactive".
    [ "$m" != fails-later ] || [ "$(state taos-mobile-ready)" = inactive ] || fail "$m: only the ready check brought the kiosk back"
    echo "$m: kiosk=$(state taos-kiosk) session=$(state taos-mobile) check=$(state taos-mobile-ready)"
done

# ---- 3: leaving on purpose ------------------------------------------------------------------------------------
mode hangs; reset
systemctl start --no-block taos-mobile.service; sleep 2
systemctl start plasma-mobile.service; sleep 9
echo "to plasma: plasma=$(state plasma-mobile) kiosk=$(state taos-kiosk) session=$(state taos-mobile)"
[ "$(state plasma-mobile)" = active ] || fail "to plasma: Plasma Mobile is $(state plasma-mobile)"
[ "$(state taos-kiosk)" != active ] || fail "to plasma: the kiosk came back on top"
mode hangs; reset
systemctl start --no-block taos-mobile.service; sleep 2
systemctl stop taos-mobile.service; sleep 9
echo "stopped: kiosk=$(state taos-kiosk) session=$(state taos-mobile)"
[ "$(state taos-mobile)" != active ] && [ "$(state taos-kiosk)" != active ] || fail "stopped: something came back"

[ "$bad" = 0 ] || { journalctl -b --no-pager -u 'taos-*' -u plasma-mobile | tail -60; exit 1; }
echo "session start: ok"
