#!/bin/sh
# Starts the phone session's real units on a real systemd, with stand-ins for KWin, the kiosk and Plasma Mobile.
# It installs units and an account, so it runs only on a throwaway machine (the CI runner, a VM): as root, with
# TAOS_THROWAWAY=1. Exit 1 when any check fails.
#   1. STARTS starts in a row (20): each time the SESSION holds the login on tty1, and the ready check holds none.
#   2. a session that never gets ready, and one that ends while it starts, at once or two seconds into the ready check,
#      "cleanly" or with an error: the kiosk comes back.
#   3. switching to Plasma Mobile, or stopping the session, while the ready check still waits: no kiosk on top.
#   4. the screen fallback (tsk-7hzida): with setting `kiosk` a failing session brings the kiosk stand-in; with
#      setting `native` and no status unit neither the kiosk nor any other screen unit is active, and the log line
#      is in the journal; with `native` and a status stand-in that one is active and neither the kiosk nor the
#      session is. Every mode of part 2 is repeated with setting `native`, and the session's child (setsid sleep
#      98765, off the terminal so only KillUserProcesses can end it) is gone within 10 s of the stop.
#   5. the counter proof: with the drop-in set to KillUserProcesses=no the child MUST be left behind, so the
#      child_gone checks above are not vacuous. This runs in every run, not only on request; CI shows both
#      directions and the output goes in the PR text.
set -u
STARTS=${STARTS:-20}
KWIN=$(cd "$(dirname "$0")/.." && pwd)
[ "${TAOS_THROWAWAY:-}" = 1 ] && [ "$(id -u)" = 0 ] || { echo "refused: needs root and TAOS_THROWAWAY=1 (a throwaway machine)" >&2; exit 2; }
[ ! -e /etc/systemd/system/taos-kiosk.service ] && [ ! -e /opt/taos ] || { echo "refused: this machine has taOS on it" >&2; exit 2; }
LOG=/run/taos-start-test
READY=/usr/local/bin/taos-mobile-ready
SCREEN=/var/lib/taos/screen
CHILD_CMD="sleep 98765"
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
# child_alive: exact match on the whole command line, so sleep 987654 does not count.
# A process that exits between the glob and the read makes the shell print
# "cannot open /proc/N/cmdline": the whole read is wrapped in 2>/dev/null so the
# check stays quiet (item 11).
child_alive() {
    for d in /proc/[0-9]*/cmdline; do
        cl=$( { tr '\0' ' ' <"$d"; } 2>/dev/null) || continue
        [ "${cl% }" = "$CHILD_CMD" ] && return 0
    done
    return 1
}
# child_up SECONDS: the child appears within that long (the control that it ran
# before the stop, so child_gone is not vacuous).
child_up() {
    n=$(($1 * 5))
    while [ "$n" -gt 0 ]; do
        child_alive && return 0
        sleep 0.2; n=$((n - 1))
    done
    return 1
}
# child_gone: no process with exactly that command line within 10 s of now.
child_gone() {
    n=50
    while [ "$n" -gt 0 ]; do
        child_alive || return 0
        sleep 0.2; n=$((n - 1))
    done
    return 1
}
mode() { echo "$1" >"$LOG.mode"; }
setting() { echo "$1" >"$SCREEN"; }
reset() {
    systemctl stop taos-mobile.service taos-kiosk.service plasma-mobile.service taos-screen-fallback.service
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
# tsk-7hzida: one child in the session's scope, before the mode begins. After the
# stop it must be gone within 10 s (the logind drop-in's KillUserProcesses=yes;
# RED without it). This proves the session's scope only, NOT the user manager's
# units (taos-screen-guard, taos-power-key): those run under the person's user
# manager and go on for as long as any login of the account exists.
# setsid (item 8): the unit has TTYVHangup=yes, so a child on that terminal is
# ended by the hang-up when the session stops, and the check would pass without
# the drop-in proving nothing. setsid moves the child off the terminal, so only
# KillUserProcesses=yes can end it.
setsid sleep 98765 &
# The CHILD line goes to a file of its own (item 10): the old checks in part 2
# want exactly "MAIN MAIN READY" in $LOG, and this line would break them.
echo "CHILD started $!" >/run/taos-start-test.child
case $(cat /run/taos-start-test.mode) in
ends) exit 0 ;;
ends-later) sleep 2; echo "MAIN ends" >>/run/taos-start-test; exit 0 ;;
fails-later) sleep 2; echo "MAIN ends" >>/run/taos-start-test; exit 1 ;;
esac
for s in HUP TERM; do trap "echo 'MAIN got SIG$s' >>/run/taos-start-test; exit 0" $s; done
while :; do sleep 1 & wait $!; done
S
printf '#!/bin/sh\nexit 0\n' >/usr/local/bin/taos-mobile-pin-check
cp "$KWIN"/bin/taos-mobile-ready "$READY.real"
cat >"$READY" <<'S'
#!/bin/sh
echo "READY session=${XDG_SESSION_ID:-none} vt=${XDG_VTNR:-none}" >>/run/taos-start-test
[ "$(cat /run/taos-start-test.mode)" != ready ] || exit 0
TAOS_MOBILE_READY_SECS=6 exec /usr/local/bin/taos-mobile-ready.real
S
cp "$KWIN"/bin/taos-screen-fallback /usr/local/bin/taos-screen-fallback
cp "$KWIN"/systemd/taos-screen-fallback.service /etc/systemd/system/
# The fallback logs with `logger`; this stand-in writes the line where the test can
# read it ($LOG) and, when systemd-cat is there, into the journal too.
cat >/usr/local/bin/logger <<'S'
#!/bin/sh
echo "FALLBACK $*" >>/run/taos-start-test
command -v systemd-cat >/dev/null 2>&1 && printf 'FALLBACK %s\n' "$*" | systemd-cat -t taos-screen 2>/dev/null
exit 0
S
chmod 755 /opt/taos/kwin/bin/taos-kwin-session /usr/local/bin/taos-mobile-pin-check "$READY" "$READY.real" /usr/local/bin/logger /usr/local/bin/taos-screen-fallback
# The screen setting, with the default `kiosk` (what taos-screen-start reads).
mkdir -p /var/lib/taos
printf 'kiosk\n' >/var/lib/taos/screen
cp "$KWIN"/systemd/taos-mobile*.service /etc/systemd/system/
for u in taos-kiosk plasma-mobile; do
    [ "$u" = taos-kiosk ] && other=plasma-mobile || other=taos-kiosk
    printf '[Unit]\nConflicts=%s.service getty@tty1.service\n[Service]\nExecStart=/bin/sleep infinity\n' "$other" >"/etc/systemd/system/$u.service"
done
# The status page stand-in: it has NO Conflicts= with the session, or the stop in
# part 4 would prove nothing about it.
printf '[Unit]\nDescription=taos-status stand-in (test)\n[Service]\nExecStart=/bin/sleep infinity\n' >/etc/systemd/system/taos-status.service
# Many starts in a row are the test, not a fault.
mkdir -p /etc/systemd/system/taos-mobile.service.d
printf '[Unit]\nStartLimitIntervalSec=0\n' >/etc/systemd/system/taos-mobile.service.d/test.conf
# tsk-7hzida: install the logind drop-in and reload logind (throwaway machine, so that is allowed).
# KillUserProcesses=yes makes logind end what the stopped session left behind; the
# sleep 98765 child in the stand-in session proves it. RED without the drop-in.
# The folder may not exist on the runner (item 7): mkdir -p first, and stop when
# the copy fails, or the rest of the run proves nothing.
mkdir -p /etc/systemd/logind.conf.d || { echo "refused: cannot make /etc/systemd/logind.conf.d" >&2; exit 2; }
cp "$KWIN"/etc/logind-taos-phone.conf /etc/systemd/logind.conf.d/50-taos-phone.conf || { echo "refused: cannot copy the logind drop-in" >&2; exit 2; }
systemctl daemon-reload
systemctl reload-or-restart systemd-logind.service 2>/dev/null || systemctl restart systemd-logind.service
sleep 1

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
    mode "$m"; reset; setting kiosk
    systemctl start --no-block taos-mobile.service
    # Control: the session's child was running before the stop, so the child_gone
    # check below is not vacuous. Only the hangs mode keeps the session up long
    # enough for it; the ends modes exit at once and logind takes the child.
    [ "$m" != hangs ] || child_up 5 || fail "$m: the session's child never started (control)"
    wait_for 25 taos-kiosk active || fail "$m: the kiosk did not come back (session $(state taos-mobile))"
    sleep 1
    [ "$(state taos-mobile)" != active ] || fail "$m: the session still runs under the kiosk"
    # Both of them really were in the ready check when the session ended.
    case $m in *-later) [ "$(sed 's/ .*//' "$LOG" | sort | tr '\n' ' ')" = "MAIN MAIN READY " ] && tail -n 1 "$LOG" | grep -qx 'MAIN ends' ||
        fail "$m: the session did not end during the ready check: $(tr '\n' ';' <"$LOG")" ;; esac
    # An error brings the kiosk back by the session's own OnFailure, at once. The ready check would do it too, seconds later,
    # and hide a broken OnFailure: then it is "failed". Stopped by the kiosk's start it is "inactive".
    [ "$m" != fails-later ] || [ "$(state taos-mobile-ready)" = inactive ] || fail "$m: only the ready check brought the kiosk back"
    # tsk-7hzida: the session's child (sleep 98765) is gone within 10 s of the stop
    # (the logind drop-in's KillUserProcesses=yes). This proves the session's scope
    # only, NOT the user manager's units (taos-screen-guard, taos-power-key): those
    # run under the person's user manager and go on for as long as any login exists.
    child_gone || fail "$m: the session's child (sleep 98765) is still running after the stop"
    echo "$m: kiosk=$(state taos-kiosk) session=$(state taos-mobile) check=$(state taos-mobile-ready)"
done

# ---- 3: leaving on purpose ------------------------------------------------------------------------------------
mode hangs; reset; setting kiosk
systemctl start --no-block taos-mobile.service; sleep 2
child_up 5 || fail "to plasma: the session's child never started (control)"
systemctl start plasma-mobile.service; sleep 9
echo "to plasma: plasma=$(state plasma-mobile) kiosk=$(state taos-kiosk) session=$(state taos-mobile)"
[ "$(state plasma-mobile)" = active ] || fail "to plasma: Plasma Mobile is $(state plasma-mobile)"
[ "$(state taos-kiosk)" != active ] || fail "to plasma: the kiosk came back on top"
# tsk-7hzida: the stopped session's child is gone within 10 s (KillUserProcesses=yes).
child_gone || fail "to plasma: the session's child (sleep 98765) is still running after the stop"
mode hangs; reset; setting kiosk
systemctl start --no-block taos-mobile.service; sleep 2
child_up 5 || fail "stopped: the session's child never started (control)"
systemctl stop taos-mobile.service; sleep 9
echo "stopped: kiosk=$(state taos-kiosk) session=$(state taos-mobile)"
[ "$(state taos-mobile)" != active ] && [ "$(state taos-kiosk)" != active ] || fail "stopped: something came back"
child_gone || fail "stopped: the session's child (sleep 98765) is still running after the stop"

# ---- 4: the screen fallback (tsk-7hzida) ----------------------------------------------------------------------
# Control first: the kiosk stand-in CAN start (it did in part 2). Then the three
# rows of the fallback's table, for every mode of part 2, with the session's child
# checked after each. The fallback reads /var/lib/taos/screen and logs via the
# stand-in logger into /run/taos-start-test (FALLBACK lines).
mode hangs; reset; setting kiosk
systemctl start --no-block taos-mobile.service
child_up 5 || fail "control: the session's child never started"
wait_for 25 taos-kiosk active || fail "control: the kiosk stand-in did not come back with setting kiosk"
echo "control: kiosk=$(state taos-kiosk) (the kiosk stand-in can start)"
systemctl stop taos-kiosk.service

for m in hangs ends ends-later fails-later; do
    # 4a: setting native, no status unit: neither the kiosk nor any other screen
    # unit is active after 10 s, and the log line is there. "No status unit" means
    # the FILE is gone: LoadState says loaded as long as the unit file exists, even
    # when the unit is stopped. The panel writes go to the real sysfs paths (the
    # card allows the overrides only when not root): on a runner with no panel the
    # writes fail and are logged, which is fine; the row is proven by the log line
    # and the unit states.
    mode "$m"; reset; setting native
    systemctl stop taos-status.service 2>/dev/null
    rm -f /etc/systemd/system/taos-status.service
    systemctl daemon-reload
    systemctl start --no-block taos-mobile.service
    # The control that the child ran before the stop: only the hangs mode keeps the
    # session up long enough for it. (In the ends modes the stand-in exits at once
    # and logind takes the child with it, so there is nothing to control.)
    [ "$m" != hangs ] || child_up 5 || fail "native/no-status $m: the session's child never started (control)"
    # The fallback runs from OnFailure= when the session fails. Wait for its log:
    # the session's own stop limit is 20 s, so give the wait room for that.
    n=200
    while [ "$n" -gt 0 ] && ! grep -q 'no status page is installed' "$LOG"; do
        sleep 0.2; n=$((n - 1))
    done
    grep -q 'no status page is installed' "$LOG" || fail "native/no-status $m: the fallback did not log the dark row"
    sleep 10
    [ "$(state taos-kiosk)" != active ] || fail "native/no-status $m: the kiosk came back (it must not)"
    [ "$(state taos-mobile)" != active ] || fail "native/no-status $m: the session is still active"
    [ "$(state plasma-mobile)" != active ] || fail "native/no-status $m: Plasma Mobile is active"
    [ "$(state taos-status)" != active ] || fail "native/no-status $m: the status page is active (it must not be installed)"
    child_gone || fail "native/no-status $m: the session's child is still running"
    echo "native/no-status $m: kiosk=$(state taos-kiosk) session=$(state taos-mobile) status=$(state taos-status)"
    # 4b: setting native, a status stand-in installed: that one is active, and
    # neither the kiosk nor the session is, also in mode hangs (the stand-in has
    # no Conflicts= with the session, so this proves the stop in the status row).
    mode "$m"; reset; setting native
    printf '[Unit]\nDescription=taos-status stand-in (test)\n[Service]\nExecStart=/bin/sleep infinity\n' >/etc/systemd/system/taos-status.service
    systemctl daemon-reload
    systemctl start --no-block taos-mobile.service
    [ "$m" != hangs ] || child_up 5 || fail "native/status $m: the session's child never started (control)"
    wait_for 25 taos-status active || fail "native/status $m: the status stand-in did not come back (session $(state taos-mobile))"
    sleep 1
    [ "$(state taos-kiosk)" != active ] || fail "native/status $m: the kiosk came back (it must not)"
    [ "$(state taos-mobile)" != active ] || fail "native/status $m: the session is still active"
    child_gone || fail "native/status $m: the session's child is still running"
    echo "native/status $m: status=$(state taos-status) kiosk=$(state taos-kiosk) session=$(state taos-mobile)"
done
# The last status run leaves the stand-in running; stop it so the machine is clean.
systemctl stop taos-status.service
systemctl reset-failed

# ---- 5: the counter proof (item 9, part of every run) ------------------------------------------
# With KillUserProcesses=no the session's child must be left behind: that proves
# the child_gone checks above are not vacuous, they really prove the drop-in.
# Write the drop-in with KillUserProcesses=no, restart logind, run once, the child
# MUST still be there (else fail), kill it by its pid, put the real drop-in back,
# restart logind, then the normal parts above have already run. CI shows both
# directions and the output goes in the PR text.
echo "counter: writing KillUserProcesses=no"
printf '[Login]\nKillUserProcesses=no\n' >/etc/systemd/logind.conf.d/50-taos-phone.conf || { echo "refused: cannot write the counter drop-in" >&2; exit 2; }
systemctl daemon-reload
systemctl reload-or-restart systemd-logind.service 2>/dev/null || systemctl restart systemd-logind.service
sleep 1
mode hangs; reset; setting kiosk
systemctl start --no-block taos-mobile.service
child_up 5 || { echo "FAIL: counter: the session's child never started"; bad=1; }
# The session fails and the kiosk comes back (setting kiosk); the child must be
# left behind, because KillUserProcesses=no. If the kiosk does NOT come back the
# session was never stopped, so the child is alive for the wrong reason and the
# proof says nothing: that is a fail, not a line that is "not fatal" (tsk-lnhst2
# point 6).
wait_for 25 taos-kiosk active || fail "counter: the kiosk did not come back; the session was never stopped, the child is alive for the wrong reason"
sleep 10
if child_alive; then
    echo "counter: the child (sleep 98765) is still running with KillUserProcesses=no, as it must be"
    # Kill it by its pid so the machine is clean.
    for d in /proc/[0-9]*/cmdline; do
        cl=$( { tr '\0' ' ' <"$d"; } 2>/dev/null) || continue
        if [ "${cl% }" = "$CHILD_CMD" ]; then
            pid=${d#/proc/}; pid=${pid%/cmdline}
            kill "$pid" 2>/dev/null
        fi
    done
else
    fail "counter: the child is gone even with KillUserProcesses=no; the child_gone checks prove nothing"
fi
# Put the real drop-in back and restart logind, so the machine is clean.
cp "$KWIN"/etc/logind-taos-phone.conf /etc/systemd/logind.conf.d/50-taos-phone.conf || { echo "refused: cannot restore the logind drop-in" >&2; exit 2; }
systemctl daemon-reload
systemctl reload-or-restart systemd-logind.service 2>/dev/null || systemctl restart systemd-logind.service
sleep 1
reset

[ "$bad" = 0 ] || { journalctl -b --no-pager -u 'taos-*' -u plasma-mobile | tail -60; exit 1; }
echo "session start: ok"
