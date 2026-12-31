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
#   6. the real polkitd (tsk-f3kbea): with the phone session up, pkcheck for a process of that session is
#      refused for reboot, power-off and suspend while the session's LockedHint is yes, and is not refused
#      when it is no; a control takes the lock rule away and the answer is then not the refusal; the status
#      rule refuses reboot and manage-units for a process of taos-status (the part makes that system account
#      and starts a sleep as it). pkcheck only asks, it never runs a power action. There is no silent skip:
#      polkitd or pkcheck missing means install, and still missing means FAIL (parts 1 to 5 need a real
#      systemd already, so this part adds no skip of its own). What part 6 puts here (the two rule files,
#      the taos-status account) is removed at the end and on failure. The exit codes (0 authorized,
#      1 refused, 2/3 needs authentication) are printed; 126 and 127 are errors and fail the run.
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
m=$(cat /run/taos-start-test.mode)
# ready-fail (tsk-gzy3xj part 8): the ready check fails at once, so a version
# brought back does not come up and the fallback goes on with the tsk-7hzida rows.
[ "$m" = ready-fail ] && exit 1
# part8 (tsk-gzy3xj): wait for the version's HEALTHY line. It goes into the log and
# not into a file of its own: the session runs as the phone's user, who can write
# the log but cannot make a file in /run. A healthy stand-in
# session writes it as it starts; a version that hangs never does, so the check
# fails and the fallback brings the way back. This is what lets part 8 tell a
# version that comes up from one that does not, on a runner with no KWin.
if [ "$m" = part8 ]; then
    n=75
    while [ "$n" -gt 0 ]; do
        grep -q '^HEALTHY' /run/taos-start-test && exit 0
        sleep 0.2; n=$((n - 1))
    done
    exit 1
fi
[ "$m" != ready ] || exit 0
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
# tsk-gzy3xj: the boot step and the two new programs. The real installer is NOT
# run here (the runner is not postmarketOS/aarch64 and the stand-in kiosk has no
# install section): a stand-in installer written into the staged folders below
# proves the WIRING of the units only. The real apply, start, fallback and
# trial-ok programs run.
cp "$KWIN"/bin/taos-screen-start /usr/local/bin/taos-screen-start
cp "$KWIN"/bin/taos-native-apply /usr/local/bin/taos-native-apply
cp "$KWIN"/bin/taos-native-trial-ok /usr/local/bin/taos-native-trial-ok
cp "$KWIN"/systemd/taos-screen.service /etc/systemd/system/
chmod 755 /usr/local/bin/taos-screen-start /usr/local/bin/taos-native-apply /usr/local/bin/taos-native-trial-ok
mkdir -p /var/lib/taos-native-session
# make_version DIR MARKER [HANG]: a staged version folder (a copy with kwin/,
# kiosk/, bundle/ and a SUMS whose sha256 is the folder's id), the way
# install-native-session.sh --stage makes one. The kwin/ folder holds this
# version's OWN stand-in installer: it copies the version's stand-in
# taos-kwin-session to /opt/taos/kwin/bin, writes installed.id, moves the
# folders as rotate does, and knows --recover. HANG=1 makes that kwin session
# hang (a version that never comes up); HANG=fail makes its ExecStartPre fail.
make_version() {
    d="$1"; marker="$2"; hang="${3:-}"
    rm -rf "$d"
    mkdir -p "$d/kwin" "$d/kiosk/bin" "$d/bundle"
    cat >"$d/kwin/install-native-session.sh" <<'I'
#!/bin/sh
# The version's own stand-in installer (CI part 8). It proves the wiring only.
STATE=/var/lib/taos-native-session
HOLD=$STATE/txn
set -u
RECOVER=0
for a in "$@"; do [ "$a" = --recover ] && RECOVER=1; done
if [ "$RECOVER" = 1 ]; then
    if [ -d "$HOLD" ]; then
        if [ -f "$HOLD/done" ]; then
            rm -rf "$HOLD"
        else
            # undo: the version being installed goes back, the journal is removed.
            if [ -d "$STATE/applying" ] && [ ! -d "$STATE/current" ]; then
                mv "$STATE/applying" "$STATE/current" 2>/dev/null || true
            fi
            rm -rf "$HOLD"
        fi
    fi
    # rotate: promote a committed applying (its id == installed.id) into current.
    id_now=$(cat "$STATE/installed.id" 2>/dev/null || true)
    if [ -d "$STATE/applying" ]; then
        sums=$(sha256sum "$STATE/applying/SUMS" 2>/dev/null | cut -d' ' -f1)
        if [ -n "$sums" ] && [ "$sums" = "$id_now" ]; then
            [ -d "$STATE/current" ] && mv "$STATE/current" "$STATE/previous"
            mv "$STATE/applying" "$STATE/current"
        fi
    fi
    exit 0
fi
if [ ! -d "$STATE/applying" ]; then
    echo "standin installer: nothing to install" >&2
    exit 1
fi
mkdir -p /opt/taos/kwin/bin
cp "$STATE/applying/kiosk/bin/taos-kwin-session" /opt/taos/kwin/bin/taos-kwin-session 2>/dev/null \
    || echo "standin installer: no stand-in kwin to copy" >&2
chmod 755 /opt/taos/kwin/bin/taos-kwin-session 2>/dev/null || true
sums=$(sha256sum "$STATE/applying/SUMS" 2>/dev/null | cut -d' ' -f1)
[ -n "$sums" ] && echo "$sums" >"$STATE/installed.id"
# rotate: previous <- old current, current <- applying.
if [ -d "$STATE/current" ]; then
    rm -rf "$STATE/previous"
    mv "$STATE/current" "$STATE/previous"
fi
mv "$STATE/applying" "$STATE/current"
rm -rf "$HOLD"
exit 0
I
    chmod 755 "$d/kwin/install-native-session.sh"
    # The healthy stand-in session writes HEALTHY as it starts, so the
    # part8 ready check (which waits for that marker, a runner having no KWin)
    # can tell a version that comes up from one that does not. A hanging version
    # never writes it; a version that fails exits at once.
    {
        printf '#!/bin/sh\n'
        [ "$hang" = fail ] && printf 'exit 1\n'
        printf 'echo "MAIN session=${XDG_SESSION_ID:-none} vt=${XDG_VTNR:-none} rt=${XDG_RUNTIME_DIR:-none} version=%s" >>/run/taos-start-test\n' "$marker"
        [ "$hang" = hang ] || printf 'echo HEALTHY >>/run/taos-start-test\n'
        [ "$hang" = hang ] && printf 'while :; do sleep 1; done\n' || printf 'setsid sleep 98765 &\necho "CHILD started $!" >/run/taos-start-test.child\nwhile :; do sleep 1 & wait $!; done\n'
    } >"$d/kiosk/bin/taos-kwin-session"
    chmod 755 "$d/kiosk/bin/taos-kwin-session"
    printf 'marker=%s\n' "$marker" >"$d/bundle/taos-kwin-session"
    ( cd "$d/bundle" && sha256sum taos-kwin-session >MANIFEST )
    ( cd "$d" && find kwin kiosk bundle -type f | LC_ALL=C sort | xargs sha256sum >SUMS )
}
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

# ---- 6: the real polkitd (tsk-f3kbea, part 2) ----------------------------------------------------------------
# The node tests stand in for polkit. This is the real thing: polkitd answering
# pkcheck for the power actions, with the session's LockedHint set on purpose.
# It runs ONLY where there is a real systemd AND a real login session (the CI
# session-start job); the guards at the top of this script (no virtual terminal, or
# taOS is on the machine) already refuse any other machine, so there is no silent
# skip left here (tsk-f3kbea item 9).
# pkcheck never runs a power action: it only asks polkit. Exit codes (pkcheck(1)):
#   0 authorized, 1 refused, 2 no authentication agent available, 3 dismissed,
#   126 a polkit or argument error, 127 an error answering. "Refused" is exactly 1;
#   "not refused" is exactly one of 0, 2 and 3. 126 and 127 are errors and must FAIL,
#   never read as "not refused" (item 7).
#
# Item 11: what this part puts on the machine (the two rule files and the taos-status
# account) is marked as ours and taken away at the end and on any failure, by the trap
# below. The units and stand-ins of the earlier parts are the machine's test bed and
# are left; the machine is a throwaway (TAOS_THROWAWAY=1).
polkit_rules_dir=/etc/polkit-1/rules.d
polkit_status_rule=$polkit_rules_dir/40-taos-status.rules
polkit_lock_rule=$polkit_rules_dir/60-taos-session-lock.rules
P6_OURS=""
P6_DONE=""
# Round 4 point 7: the two extra systemd-run units part 6 starts (the user-scope
# proof, taos-p6-userscope, and the seatless stand-in, taos-p6-ssh) are tracked here
# and stopped by the EXIT trap, so a guard_session exit leaves nothing behind.
P6_SCOPES=""
# Round 5 (msg 17859 point 5): both systemd-run calls write their output here; it
# is printed when the process does not appear, so the next failure says why.
P6_RUNLOG=/run/taos-p6-systemd-run.log
: >"$P6_RUNLOG" 2>/dev/null || true
p6_cleanup() {
    [ -n "${P6_OURS:-}" ] || return 0
    # Round 4 point 7: stop the two extra units FIRST, while the account's user
    # manager and bus are still up. taos-p6-ssh is a SYSTEM unit (systemd-run
    # without --user), taos-p6-userscope.scope is a USER unit; a leftover process
    # is killed by pid below as a backstop.
    for u in $P6_SCOPES; do
        case $u in
            taos-p6-userscope.scope)
                [ -n "${ACCOUNT:-}" ] || continue
                runuser -u "$ACCOUNT" -- env XDG_RUNTIME_DIR=/run/user/10000 \
                    DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/10000/bus \
                    systemctl --user stop "$u" >/dev/null 2>&1 || true
                ;;
            *)
                systemctl stop "$u" >/dev/null 2>&1 || true
                ;;
        esac
    done
    # Round 5 (msg 17859 point 4): the old loop over the 98767 / 98769 command lines
    # is gone. systemd-run puts the ABSOLUTE path into the command (/usr/bin/sleep
    # 98767), so that exact match could never fit; stopping by unit name above is
    # enough, and a leftover process dies with its unit.
    # Stop the status stand-in's sleep first, while its uid still resolves.
    su=$(id -u taos-status 2>/dev/null) || su=""
    if [ -n "$su" ]; then
        for d in /proc/[0-9]*/cmdline; do
            cl=$( { tr '\0' ' ' <"$d"; } 2>/dev/null) || continue
            if [ "${cl% }" = "sleep 98766" ]; then
                u=$(stat -c %u "$d" 2>/dev/null) || u=""
                [ "$u" = "$su" ] || continue
                pid=${d#/proc/}; pid=${pid%/cmdline}
                kill "$pid" 2>/dev/null
            fi
        done
    fi
    for f in $P6_OURS; do
        [ -e "$f" ] && rm -f "$f"
        # A control that was cut short can leave the rule's .off copy behind.
        [ -e "$f.off" ] && rm -f "$f.off"
    done
    userdel taos-status >/dev/null 2>&1 || true
    [ -n "${P6_DONE:-}" ] || echo "polkit: part 6 ended before it finished; what it put here is taken away" >&2
}
trap p6_cleanup EXIT

# proc_triple PID: "pid,start-time,uid" for pkcheck --process (item 10). With the
# bare pid the check is racy (the man page: the pid may be reused). The start time is
# field 22 of /proc/<pid>/stat, read past the comm field with a greedy sed (comm can
# hold a ')'), and the uid is the owner of /proc/<pid>.
proc_triple() {
    st=$( { sed 's/.*)//' "/proc/$1/stat" 2>/dev/null | awk '{print $20}'; } ) || st=""
    ow=$(stat -c %u "/proc/$1" 2>/dev/null) || ow=""
    [ -n "$st" ] && [ -n "$ow" ] && echo "$1,$st,$ow"
}

# proc_start PID: the process start time (field 22 of /proc/<pid>/stat), or "".
proc_start() {
    { sed 's/.*)//' "/proc/$1/stat" 2>/dev/null | awk '{print $20}'; }
}

# BUILD 6c (msg 17842): before each group of questions, check the session is still
# up and the proof process is the SAME process (same start time). A dead session must
# never read as an answer of polkit. On any doubt: one clear FAIL, set P6_DONE so the
# EXIT trap does not warn about an unfinished part, and STOP (no further questions).
session_alive() {
    systemctl is-active --quiet taos-mobile.service || return 1
    [ -d "/proc/$PID" ] || return 1
    [ "$(proc_start "$PID")" = "$SESS_START" ] || return 1
    return 0
}
guard_session() {
    session_alive && return 0
    fail "polkit: the session ended during part 6"
    # Round 4 point 7: do NOT set P6_DONE here. An early end is exactly what the
    # EXIT-trap warning is for; setting P6_DONE would silence a real warning.
    exit 1
}

# Item 9: no silent skip. polkitd or pkcheck missing is an install, not a skip; and if
# it is still missing afterwards, the proof FAILS. The old PKCHECK_INSTALL switch is
# gone: the script already demands TAOS_THROWAWAY=1, so installing is allowed.
if ! command -v polkitd >/dev/null 2>&1 && [ ! -x /usr/lib/polkit-1/polkitd ]; then
    echo "polkit: polkitd missing; installing polkitd on the throwaway runner"
    if command -v apt-get >/dev/null 2>&1; then
        DEBIAN_FRONTEND=noninteractive apt-get update -qq >/dev/null 2>&1
        DEBIAN_FRONTEND=noninteractive apt-get install -y -qq polkitd >/dev/null 2>&1
    fi
fi
prereq_missing=0
command -v polkitd >/dev/null 2>&1 || [ -x /usr/lib/polkit-1/polkitd ] || { echo "FAIL: polkit: polkitd still missing after the install"; prereq_missing=1; }
command -v pkcheck >/dev/null 2>&1 || { echo "FAIL: polkit: pkcheck still missing after the install"; prereq_missing=1; }
command -v busctl >/dev/null 2>&1 || { echo "FAIL: polkit: busctl is missing"; prereq_missing=1; }
if [ "$prereq_missing" = 1 ]; then
    journalctl -b --no-pager -u 'taos-*' -u plasma-mobile | tail -60
    exit 1
fi

# polkitd must be running for pkcheck to get an answer. Item 9: no fixed sleep; poll
# for polkitd to own its bus name, at most 10 s.
if ! systemctl is-active --quiet polkit.service 2>/dev/null; then
    systemctl start polkit.service 2>/dev/null || systemctl start polkitd.service 2>/dev/null || true
fi
n=50
while [ "$n" -gt 0 ]; do
    busctl list 2>/dev/null | grep -q 'org.freedesktop.PolicyKit1' && break
    sleep 0.2; n=$((n - 1))
done
if ! busctl list 2>/dev/null | grep -q 'org.freedesktop.PolicyKit1'; then
    fail "polkit: polkitd never took its bus name org.freedesktop.PolicyKit1"
fi

# Item 4: the account that owns the session. The script made it above with
# `useradd --uid 10000 --user-group --create-home taosphone`, so `id -nu 10000` names
# it. /proc/<pid>/status `Name:` is the PROGRAM's name (it gave "python" for user jay
# when probed), not the account, so it is not used: the rule would be rendered for an
# account that does not exist and never fire.
ACCOUNT=$(id -nu 10000 2>/dev/null) || ACCOUNT=""
if [ -z "$ACCOUNT" ]; then
    fail "polkit: no account for uid 10000 (id -nu 10000 gave nothing); cannot render the lock rule"
fi

# Install the two rules under test, rendered exactly as install-native-session.sh
# does: the lock rule's placeholder becomes the account that owns the session.
mkdir -p "$polkit_rules_dir"
cp "$KWIN/etc/40-taos-status.rules" "$polkit_status_rule"
sed "s/USER_NAME/$ACCOUNT/g" "$KWIN/etc/60-taos-session-lock.rules" >"$polkit_lock_rule"
if grep -q '"USER_NAME"' "$polkit_lock_rule"; then
    fail "polkit: the rendered lock rule still holds the placeholder"
fi
chmod 644 "$polkit_status_rule" "$polkit_lock_rule"
P6_OURS="$polkit_status_rule $polkit_lock_rule"

# Round 4 point 2: the seatless stand-in for the ssh case, opened BEFORE the phone
# session. `login -f` cannot do this (it takes no command and wants a terminal), so a
# systemd-run scope with PAMName=login and no TTYPath registers a pam_systemd session
# for the account with NO seat, which is what an ssh login looks like to logind. Its
# session is found below by GetSessionByPID of the sleep, and it must be the Display
# session for the ssh case to tell the seat0 session apart from a seatless one.
SSHSESS=""
SSHPID=""
# Round 6: set to 1 only when the ssh case's setup check passed (Seat empty,
# LockedHint no, Display is the phone's session: tsk-2t26uj, the phone is wayland
# and outranks the tty stand-in), so the teardown check below knows the
# ssh case was really proven before it re-asks the user-scope process.
SSHCASE_OK=""
echo "polkit: ssh case: starting the seatless stand-in (taos-p6-ssh) before the session"
# Round 5 (msg 17859 points 1, 3 and 5): the unit name is registered BEFORE the
# start, so a stand-in that never appears is still stopped by the EXIT trap. The
# pid comes from the unit's MainPID, NOT a command-line search: systemd-run puts
# the ABSOLUTE path into the command (/usr/bin/sleep 98769), so an exact match on
# "sleep 98769" never fits. The systemd-run output goes to $P6_RUNLOG and is
# printed when the process does not appear.
P6_SCOPES="taos-p6-ssh"
systemd-run --unit=taos-p6-ssh -p "User=$ACCOUNT" -p PAMName=login \
    -E XDG_SESSION_TYPE=tty -E XDG_SESSION_CLASS=user \
    sleep 98769 >>"$P6_RUNLOG" 2>&1
# Round 6 (msg 17865 point 1): MainPID alone is not enough. PAM and the change of
# user come AFTER the unit starts, so the MainPID is root for a moment (CI run
# 52815786084 read the stand-in's MainPID while it was still root). The poll runs
# until MainPID is not 0 AND /proc/<pid> belongs to uid 10000 AND logind has a
# session for it (GetSessionByPID), at most 10 s. Only after that time the FAIL
# carries the pid, the uid, the unit's state and the systemd-run output.
SSHU=""
SSHS=""
n=50
while [ "$n" -gt 0 ]; do
    SSHPID=$(systemctl show taos-p6-ssh.service -p MainPID --value 2>/dev/null) || SSHPID=""
    SSHU=$(stat -c %u "/proc/$SSHPID" 2>/dev/null) || SSHU=""
    SSHS=""
    if [ -n "$SSHPID" ] && [ "$SSHPID" != 0 ] && [ "$SSHU" = 10000 ]; then
        SSHS=$(busctl call org.freedesktop.login1 /org/freedesktop/login1 \
            org.freedesktop.login1.Manager GetSessionByPID u "$SSHPID" 2>/dev/null | tr -d '"' | awk '{print $2}') || SSHS=""
    fi
    case $SSHS in /org/freedesktop/login1/session/*) break ;; esac
    sleep 0.2; n=$((n - 1))
done
case $SSHS in
    /org/freedesktop/login1/session/*) ;;
    *)
        SSHSTATE=$(systemctl show taos-p6-ssh.service -p ActiveState -p SubState --value 2>/dev/null | tr '\n' ' ') || SSHSTATE=""
        fail "polkit: ssh case: the stand-in (taos-p6-ssh) never came up as uid 10000 with a session of its own within 10 s: MainPID '$SSHPID', uid '$SSHU', session '$SSHS', unit state '$SSHSTATE'; the systemd-run output follows"
        cat "$P6_RUNLOG" 2>/dev/null || true
        SSHPID=""
        ;;
esac

# Start the session and find a process in it (the session's own child).
# BUILD 6a (msg 17842): start part 6 in `mode ready`, not `mode hangs`. In hangs the
# ready check gives up after TAOS_MOBILE_READY_SECS=6 and STOPS the session, so its
# process is gone mid-proof and the questions read a dead session as polkit answers.
# In ready the check exits 0 and the session stays up for the whole proof.
mode ready; reset; setting kiosk
systemctl start --no-block taos-mobile.service
child_up 5 || fail "polkit: the session's child never started"
PID=""
for d in /proc/[0-9]*/cmdline; do
    cl=$( { tr '\0' ' ' <"$d"; } 2>/dev/null) || continue
    if [ "${cl% }" = "$CHILD_CMD" ]; then
        PID=${d#/proc/}; PID=${PID%/cmdline}
        break
    fi
done

if [ -z "$PID" ]; then
    fail "polkit: no process of the session found"
else
    # BUILD 6c: remember the proof process's start time so the alive-guard can tell
    # "still the same process" from "a new process reused the pid".
    SESS_START=$(proc_start "$PID")
    # The session id of the session's process. loginctl show-session does not take a
    # pid, so the mapping goes through logind's GetSessionByPID (the same question
    # loginctl answers). Item 5: busctl answers `o "/org/..."`, so after dropping the
    # quotes the PATH is the SECOND field (the first is "o"); the old code took the
    # first, so it was always "o" and never matched. The returned path is used AS IT
    # IS: an id like c1 is not coded "_3c1", so the path is never rebuilt.
    SID=""
    SESSOBJ=$(busctl call org.freedesktop.login1 /org/freedesktop/login1 \
        org.freedesktop.login1.Manager GetSessionByPID u "$PID" 2>/dev/null | tr -d '"' | awk '{print $2}') || SESSOBJ=""
    case $SESSOBJ in
        /org/freedesktop/login1/session/*) ;;
        *) SESSOBJ="" ;;
    esac
    # loginctl show-session takes the session's ID, and logind escapes that id into
    # the object path (id 1 is coded _31), but the escape is logind's own and is not
    # universal: an id like c1 is not coded _3c1 (the owner's note). So the id is read
    # from the session's own Id property, which is the id loginctl wants, and the path
    # is kept AS IT IS for the bus calls. Never the path's last component, never a
    # rebuilt _3<id>.
    if [ -n "$SESSOBJ" ]; then
        SID=$(busctl get-property org.freedesktop.login1 "$SESSOBJ" org.freedesktop.login1.Session Id 2>/dev/null | tr -d '"' | awk '{print $2}') || SID=""
    fi
    if [ -z "$SID" ]; then
        # Fallback: the stand-in's logged MAIN session=<id>, resolved to the session's
        # REAL object path through logind (ListSessions, match on the Id property). The
        # path is read from logind, never built as "_3$SID" (item 5).
        SID=$(grep -m1 '^MAIN session=' "$LOG" 2>/dev/null | sed 's/^MAIN session=//; s/ .*//') || SID=""
        [ "$SID" = none ] && SID=""
        if [ -n "$SID" ]; then
            SESSOBJ=$(busctl call org.freedesktop.login1 /org/freedesktop/login1 \
                org.freedesktop.login1.Manager ListSessions 2>/dev/null | tr -d '"' | tr ' ' '\n' | \
                grep '/org/freedesktop/login1/session/' | while read -r p; do
                    id=$(busctl get-property org.freedesktop.login1 "$p" org.freedesktop.login1.Session Id 2>/dev/null | tr -d '"' | awk '{print $2}')
                    [ "$id" = "$SID" ] && { echo "$p"; break; }
                done) || SESSOBJ=""
        fi
    fi
    # The session must belong to uid 10000, or this is a fail, not a skip. The uid is
    # read from logind's own User property of the session (a (uo) tuple: uid then the
    # user object path; after dropping the quotes the uid is the SECOND field).
    SUID=$(busctl get-property org.freedesktop.login1 "$SESSOBJ" org.freedesktop.login1.Session User 2>/dev/null | tr -d '"' | awk '{print $2}') || SUID=""
    if [ -z "$SID" ] || [ -z "$SESSOBJ" ] || [ "$SUID" != 10000 ]; then
        fail "polkit: the session of pid $PID has id '$SID', path '$SESSOBJ' and uid '$SUID', expected a non-empty id of uid 10000"
    else
        echo "polkit: session id $SID (uid $SUID), process $PID"
        # Item 6: set the hint and READ IT BACK, and fail when the read-back is not the
        # value that was set. The fallback is the SAME busctl call run as the session's
        # own account: loginctl lock-session only sends a signal and sets no hint, so it
        # is not a way to set the hint (the owner's note). runuser -u runs the command
        # directly, so it works for an account whose shell is nologin. The read-back is
        # polled for a moment (the property can lag the call a little); when it never
        # shows the wanted value, that is a fail, not a skip.
        set_hint() {
            want=$1
            # BUILD 4 (msg 17842): loginctl reports LockedHint as yes/no, not true/false,
            # so compare with yes/no or the poll never matches and always waits the full 5 s.
            case "$want" in true) hintval=yes ;; false) hintval=no ;; *) hintval="$want" ;; esac
            busctl call org.freedesktop.login1 "$SESSOBJ" org.freedesktop.login1.Session SetLockedHint b "$want" >/dev/null 2>&1 || {
                runuser -u "$ACCOUNT" -- busctl call org.freedesktop.login1 "$SESSOBJ" \
                    org.freedesktop.login1.Session SetLockedHint b "$want" >/dev/null 2>&1 || true
            }
            n=25
            while [ "$n" -gt 0 ]; do
                got=$(loginctl show-session "$SID" -p LockedHint --value 2>/dev/null) || got=""
                [ "$got" = "$hintval" ] && { echo "$got"; return 0; }
                sleep 0.2; n=$((n - 1))
            done
            echo "$got"
        }
        # pkcheck_refused ACTION: exit 1 means our rule refused it. Poll up to 10 s for
        # polkitd to have read a changed rule (no fixed sleep).
        # BUILD 6d (msg 17842): when the process triple cannot be read (the session died
        # mid-proof), that is its own FAIL, not a "not refused" answer.
        pkcheck_refused() {
            triple=$(proc_triple "$PID")
            [ -n "$triple" ] || { fail "polkit: cannot read the process triple for $PID (the session ended during part 6)"; return 2; }
            n=50
            while [ "$n" -gt 0 ]; do
                pkcheck --process "$triple" --action-id "org.freedesktop.login1.$1" >/dev/null 2>&1
                rc=$?
                [ "$rc" = 1 ] && return 0
                sleep 0.2; n=$((n - 1))
            done
            return 1
        }
        # pkcheck_refused_process TRIPLE ACTION: same as pkcheck_refused but for an
        # explicit triple (the user-scope proof checks a process that is NOT $PID).
        pkcheck_refused_process() {
            n=50
            while [ "$n" -gt 0 ]; do
                pkcheck --process "$1" --action-id "org.freedesktop.login1.$2" >/dev/null 2>&1
                rc=$?
                [ "$rc" = 1 ] && return 0
                sleep 0.2; n=$((n - 1))
            done
            return 1
        }
        # hint yes: reboot, power-off and suspend are refused.
        guard_session
        HINT=$(set_hint true)
        echo "polkit: LockedHint after set-true = '$HINT'"
        [ "$HINT" = yes ] || fail "polkit: the hint read-back after set-true is '$HINT', expected yes"
        for a in reboot power-off suspend; do
            if pkcheck_refused "$a"; then
                echo "polkit: hint yes, $a is refused (exit 1)"
            else
                fail "polkit: hint yes, $a was NOT refused"
            fi
        done
        # CONTROL: with the lock rule taken away and the hint still yes, the answer is
        # not the refusal. Without this the check could pass for another reason. Item 7:
        # "not refused" is exactly 0, 2 or 3; 126 and 127 are errors and fail.
        guard_session
        mv "$polkit_lock_rule" "$polkit_lock_rule.off"
        n=50; control_ok=0; rc=""
        while [ "$n" -gt 0 ]; do
            triple=$(proc_triple "$PID")
            pkcheck --process "$triple" --action-id org.freedesktop.login1.reboot >/dev/null 2>&1
            rc=$?
            case $rc in 0|2|3) control_ok=1; break ;; esac
            sleep 0.2; n=$((n - 1))
        done
        mv "$polkit_lock_rule.off" "$polkit_lock_rule"
        case $rc in
            0|2|3) echo "polkit: control: with the lock rule removed, reboot is not refused (exit $rc)" ;;
            1) fail "polkit: control: the lock rule was removed but reboot was still refused; the check proves nothing" ;;
            *) fail "polkit: control: reboot gave an error code ($rc), expected 0, 2 or 3" ;;
        esac
        # hint no: the answer is NOT the refusal. Item 7: only 0, 2 and 3 count as "not
        # refused"; 126 and 127 are errors and fail.
        guard_session
        HINT=$(set_hint false)
        echo "polkit: LockedHint after set-false = '$HINT'"
        [ "$HINT" = no ] || fail "polkit: the hint read-back after set-false is '$HINT', expected no"
        for a in reboot power-off suspend; do
            triple=$(proc_triple "$PID")
            n=50; ok=0; rc=""
            while [ "$n" -gt 0 ]; do
                pkcheck --process "$triple" --action-id "org.freedesktop.login1.$a" >/dev/null 2>&1
                rc=$?
                case $rc in 0|2|3) ok=1; break ;; esac
                sleep 0.2; n=$((n - 1))
            done
            if [ "$ok" = 1 ]; then
                echo "polkit: hint no, $a is not refused (exit $rc: 0 authorized, 2/3 needs authentication)"
            elif [ "$rc" = 1 ]; then
                fail "polkit: hint no, $a was still refused"
            else
                fail "polkit: hint no, $a gave an error code ($rc), expected 0, 2 or 3"
            fi
        done
        # BUILD 3 (msg 17842): the user-scope case. The launcher starts every command
        # through systemd-run --user --scope, so the process lives under user@UID.service
        # and polkit gives it an EMPTY subject.session (sd_pid_get_session finds no
        # session for it). The rule must then fall back to the account's seat0 session.
        # Start a scope as the session's account, confirm it really is outside the
        # session (GetSessionByPID fails for it), then ask with the hint set.
        guard_session
        echo "polkit: user scope: starting a systemd-run --user --scope process as $ACCOUNT"
        UPID=""
        UPSTART=""
        # The user manager of uid 10000 must be up for systemd-run --user to connect.
        systemctl start "user@10000.service" >/dev/null 2>&1 || true
        n=25
        while [ "$n" -gt 0 ]; do
            [ -d /run/user/10000 ] && break
            sleep 0.2; n=$((n - 1))
        done
        # systemd-run --user --scope needs the user's own bus; run it as the account
        # with XDG_RUNTIME_DIR pointing at the user manager's runtime dir.
        # Round 5 (msg 17859 points 2, 3 and 5): the unit name is registered BEFORE
        # the start, so a scope that is not found is still stopped by the EXIT trap;
        # the pid comes from the scope's OWN cgroup (ControlGroup -> cgroup.procs),
        # NOT a command-line search: systemd-run puts the ABSOLUTE path into the
        # command (/usr/bin/sleep 98767), so an exact match never fits. The
        # systemd-run output goes to $P6_RUNLOG and is printed when no pid appears.
        P6_SCOPES="$P6_SCOPES taos-p6-userscope.scope"
        runuser -u "$ACCOUNT" -- env XDG_RUNTIME_DIR=/run/user/10000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/10000/bus \
            systemd-run --user --scope --quiet --unit=taos-p6-userscope sleep 98767 >>"$P6_RUNLOG" 2>&1 &
        n=50
        while [ "$n" -gt 0 ]; do
            UCG=$(runuser -u "$ACCOUNT" -- env XDG_RUNTIME_DIR=/run/user/10000 \
                DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/10000/bus \
                systemctl --user show taos-p6-userscope.scope -p ControlGroup --value 2>/dev/null) || UCG=""
            if [ -n "$UCG" ]; then
                for UPID in $(cat "/sys/fs/cgroup$UCG/cgroup.procs" 2>/dev/null); do
                    [ "$(stat -c %u "/proc/$UPID" 2>/dev/null)" = 10000 ] && break
                    UPID=""
                done
            fi
            [ -n "$UPID" ] && break
            sleep 0.2; n=$((n - 1))
        done
        if [ -z "$UPID" ]; then
            fail "polkit: user scope: no systemd-run --user --scope process of uid 10000 found in the scope's cgroup; the systemd-run output follows"
            cat "$P6_RUNLOG" 2>/dev/null || true
        else
            # Confirm it really is OUTSIDE the login session: GetSessionByPID must fail.
            usess=$(busctl call org.freedesktop.login1 /org/freedesktop/login1 \
                org.freedesktop.login1.Manager GetSessionByPID u "$UPID" 2>/dev/null | tr -d '"' | awk '{print $2}') || usess=""
            case $usess in
                /org/freedesktop/login1/session/*)
                    fail "polkit: user scope: the scope process is in session '$usess', expected it to be outside the session" ;;
                *)
                    echo "polkit: user scope: pid $UPID is outside the session (GetSessionByPID gave '$usess')"
                    UTRIPLE=$(proc_triple "$UPID")
                    # Round 4 point 1: remember the scope process's start time so
                    # the ssh case can ask about THIS process (UTRIPLE), confirm it is
                    # still the same process before asking, and let the EXIT trap stop
                    # it. It stays alive through the ssh case and is stopped only after
                    # it. (Round 5: the unit name is already registered in P6_SCOPES,
                    # before the scope was started, so it is not added again here.)
                    UPSTART=$(proc_start "$UPID")
                    # hint no: reboot and power-off are NOT refused (0, 2 or 3).
                    HINT=$(set_hint false)
                    [ "$HINT" = no ] || fail "polkit: user scope: the hint read-back after set-false is '$HINT', expected no"
                    for a in reboot power-off; do
                        n=50; ok=0; rc=""
                        while [ "$n" -gt 0 ]; do
                            pkcheck --process "$UTRIPLE" --action-id "org.freedesktop.login1.$a" >/dev/null 2>&1
                            rc=$?
                            case $rc in 0|2|3) ok=1; break ;; esac
                            sleep 0.2; n=$((n - 1))
                        done
                        case $rc in
                            0|2|3) echo "polkit: user scope, hint no, $a is not refused (exit $rc)" ;;
                            1) fail "polkit: user scope, hint no, $a was refused although the seat0 session is unlocked" ;;
                            *) fail "polkit: user scope, hint no, $a gave an error code ($rc), expected 0, 2 or 3" ;;
                        esac
                    done
                    # hint yes: reboot and power-off ARE refused (exit 1).
                    HINT=$(set_hint true)
                    [ "$HINT" = yes ] || fail "polkit: user scope: the hint read-back after set-true is '$HINT', expected yes"
                    for a in reboot power-off; do
                        if pkcheck_refused_process "$UTRIPLE" "$a"; then
                            echo "polkit: user scope, hint yes, $a is refused (exit 1)"
                        else
                            fail "polkit: user scope, hint yes, $a was NOT refused"
                        fi
                    done
                    set_hint false >/dev/null 2>&1 || true
                    ;;
            esac
        fi
        # Round 4 (msg 17850), the ssh case, rebuilt. The old version asked polkit
        # about $PID, a process INSIDE the phone session, so the seat0 lookup was never
        # used and a Display-based rule would have passed too: it proved nothing. The
        # stand-in login (taos-p6-ssh, started before the session) is seatless and is
        # the Display session; the question now goes to the USER-SCOPE process
        # (UTRIPLE), which has an empty session and so forces the seat0 lookup. With
        # the phone's seat0 session locked, reboot must be refused for UTRIPLE even
        # though the Display session says no.
        guard_session
        if [ -z "$SSHPID" ]; then
            fail "polkit: ssh case: the seatless stand-in (taos-p6-ssh) never started"
        else
            # The stand-in's session comes from GetSessionByPID of its sleep, as the
            # owner's recipe says. Its object path is used AS IT IS, never rebuilt.
            SSHOBJ=$(busctl call org.freedesktop.login1 /org/freedesktop/login1 \
                org.freedesktop.login1.Manager GetSessionByPID u "$SSHPID" 2>/dev/null | tr -d '"' | awk '{print $2}') || SSHOBJ=""
            case $SSHOBJ in
                /org/freedesktop/login1/session/*) ;;
                *) SSHOBJ="" ;;
            esac
            SSHSESS=""
            if [ -n "$SSHOBJ" ]; then
                SSHSESS=$(busctl get-property org.freedesktop.login1 "$SSHOBJ" org.freedesktop.login1.Session Id 2>/dev/null | tr -d '"' | awk '{print $2}') || SSHSESS=""
            fi
            if [ -z "$SSHSESS" ]; then
                fail "polkit: ssh case is not set up: the stand-in process $SSHPID has no session of its own"
            else
                # hint no on the seatless session, set explicitly and read back.
                busctl call org.freedesktop.login1 "$SSHOBJ" \
                    org.freedesktop.login1.Session SetLockedHint b false >/dev/null 2>&1 || true
                SSHSEAT=$(loginctl show-session "$SSHSESS" -p Seat --value 2>/dev/null) || SSHSEAT=x
                n=25; SSHHINT=""
                while [ "$n" -gt 0 ]; do
                    SSHHINT=$(loginctl show-session "$SSHSESS" -p LockedHint --value 2>/dev/null) || SSHHINT=""
                    [ "$SSHHINT" = no ] && break
                    sleep 0.2; n=$((n - 1))
                done
                SSHDISP=$(loginctl show-user "$ACCOUNT" -p Display --value 2>/dev/null) || SSHDISP=""
                echo "polkit: ssh case: seatless session $SSHSESS (Seat='$SSHSEAT', LockedHint='$SSHHINT'), Display is '$SSHDISP'"
                # tsk-2t26uj: the phone's session opens as type wayland (taos-mobile.service
                # carries Environment=XDG_SESSION_TYPE=wayland). logind elects the Display
                # session by type and only ever upgrades to a more graphical one, so a
                # graphical session outranks this tty stand-in: the PHONE's session is now the
                # Display session even with the stand-in open. That is the fault this card
                # fixes (before it, a tty ssh login of the same rank kept the older Display
                # slot and reboot/power-off after the PIN answered 2, not 0). The check below
                # therefore expects Display to be the phone's session, not the stand-in's.
                # CI-only: this seat is uid 996 with no logind, so the real-systemd proof
                # runs on the CI runner, not here.
                if [ -n "$SSHSEAT" ] || [ "$SSHHINT" != no ] || [ "$SSHDISP" != "$SID" ]; then
                    # The check cannot tell the two sessions apart unless the phone is the
                    # Display session (Seat empty, hint no on the stand-in): fail, prove nothing.
                    fail "polkit: ssh case is not set up: Seat='$SSHSEAT' (want empty), LockedHint='$SSHHINT' (want no), Display='$SSHDISP' (want the phone's session '$SID')"
                else
                    SSHCASE_OK=1
                    # Round 4 point 1: the question goes to the user-scope process, and
                    # only after confirming it is still the same process.
                    guard_session
                    if [ -z "$UPID" ] || [ -z "$UPSTART" ] || [ "$(proc_start "$UPID")" != "$UPSTART" ]; then
                        fail "polkit: ssh case: the user-scope process is gone or was replaced; the question cannot be asked"
                    else
                        # phone hint yes: the user-scope reboot IS refused (the seat0
                        # session is locked; the Display session's no must not win).
                        HINT=$(set_hint true)
                        [ "$HINT" = yes ] || fail "polkit: ssh case: the seat0 hint read-back after set-true is '$HINT', expected yes"
                        UTRI=$(proc_triple "$UPID")
                        [ -n "$UTRI" ] || fail "polkit: ssh case: cannot read the user-scope process triple for $UPID"
                        n=50; rc=""
                        while [ "$n" -gt 0 ]; do
                            pkcheck --process "$UTRI" --action-id org.freedesktop.login1.reboot >/dev/null 2>&1
                            rc=$?
                            [ "$rc" = 1 ] && break
                            sleep 0.2; n=$((n - 1))
                        done
                        case $rc in
                            1) echo "polkit: ssh case: user-scope reboot is refused although the seatless Display session says no (the seat0 session decides)" ;;
                            0|2|3) fail "polkit: ssh case: user-scope reboot was NOT refused although the seat0 session is locked; the seatless session decided" ;;
                            *) fail "polkit: ssh case: user-scope reboot gave an error code ($rc), expected 0, 2 or 3" ;;
                        esac
                        # Round 6 (msg 17867 point 3): the stand-in's OWN process has a
                        # session id (the seatless one) and no seat, so the lock rule
                        # reads that session's hint (no, set at setup) and lets the
                        # system default stand: auth_admin_keep, which answers 2 (needs
                        # authentication) for a seatless session. Ask once, while the
                        # phone's hint is yes: exactly 2 pins the default we rely on.
                        # 0 would mean an ssh login may reboot without a password.
                        SSHTRI=$(proc_triple "$SSHPID")
                        [ -n "$SSHTRI" ] || fail "polkit: ssh case: cannot read the stand-in's process triple for $SSHPID"
                        pkcheck --process "$SSHTRI" --action-id org.freedesktop.login1.reboot >/dev/null 2>&1
                        SSHRC=$?
                        case $SSHRC in
                            2) echo "polkit: ssh case: the stand-in's own reboot is exactly 2 (the system default asks for the password: an ssh login needs the key AND the password)" ;;
                            0) fail "polkit: ssh case: an ssh login may reboot without a password" ;;
                            *) fail "polkit: ssh case: the stand-in's own reboot gave an unexpected code ($SSHRC), expected exactly 2" ;;
                        esac
                        # phone hint no: the user-scope reboot is NOT refused.
                        guard_session
                        HINT=$(set_hint false)
                        [ "$HINT" = no ] || fail "polkit: ssh case: the seat0 hint read-back after set-false is '$HINT', expected no"
                        UTRI=$(proc_triple "$UPID")
                        [ -n "$UTRI" ] || fail "polkit: ssh case: cannot read the user-scope process triple for $UPID"
                        n=50; ok=0; rc=""
                        while [ "$n" -gt 0 ]; do
                            pkcheck --process "$UTRI" --action-id org.freedesktop.login1.reboot >/dev/null 2>&1
                            rc=$?
                            case $rc in 0|2|3) ok=1; break ;; esac
                            sleep 0.2; n=$((n - 1))
                        done
                        case $rc in
                            0|2|3) echo "polkit: ssh case: user-scope reboot is not refused when the seat0 session is unlocked (exit $rc)" ;;
                            1) fail "polkit: ssh case: user-scope reboot was still refused although the seat0 session is unlocked" ;;
                            *) fail "polkit: ssh case: user-scope reboot gave an error code ($rc), expected 0, 2 or 3" ;;
                        esac
                        set_hint false >/dev/null 2>&1 || true
                    fi
                fi
            fi
        fi
        # Round 6 (msg 17865 point 2): "not refused" with 2 means polkit asks for a
        # password, which nobody can type in the launcher. With the ssh stand-in gone,
        # a 2 would mean the rule is not reaching the seat0 session. Stop the stand-in,
        # wait until Display is the phone's own session, then ask the user-scope process
        # again: hint no = EXACTLY 0 for reboot and power-off, hint yes = 1. Stop the
        # scope only after this. If it is not 0, FAIL with the code and the Display
        # value: the owner has to know it; the check is not widened.
        guard_session
        if [ "$SSHCASE_OK" = 1 ] && [ -n "$UPID" ]; then
            echo "polkit: display check: stopping the seatless stand-in (taos-p6-ssh)"
            [ -n "$SSHSESS" ] && loginctl terminate-session "$SSHSESS" >/dev/null 2>&1 || true
            systemctl stop taos-p6-ssh >/dev/null 2>&1 || true
            n=50
            while [ "$n" -gt 0 ]; do
                PHDISP=$(loginctl show-user "$ACCOUNT" -p Display --value 2>/dev/null) || PHDISP=""
                [ "$PHDISP" = "$SID" ] && break
                sleep 0.2; n=$((n - 1))
            done
            if [ "$PHDISP" != "$SID" ]; then
                fail "polkit: display check: after stopping the stand-in, Display is '$PHDISP', expected the phone's session '$SID'"
            else
                echo "polkit: display check: Display is the phone's session ($SID); re-asking the user-scope process"
                if [ -z "$UPSTART" ] || [ "$(proc_start "$UPID")" != "$UPSTART" ]; then
                    fail "polkit: display check: the user-scope process is gone or was replaced; the question cannot be asked"
                else
                    # hint no: reboot and power-off are EXACTLY 0 (authorized, no password).
                    HINT=$(set_hint false)
                    [ "$HINT" = no ] || fail "polkit: display check: the hint read-back after set-false is '$HINT', expected no"
                    UTRI=$(proc_triple "$UPID")
                    [ -n "$UTRI" ] || fail "polkit: display check: cannot read the user-scope process triple for $UPID"
                    for a in reboot power-off; do
                        pkcheck --process "$UTRI" --action-id "org.freedesktop.login1.$a" >/dev/null 2>&1
                        rc=$?
                        if [ "$rc" = 0 ]; then
                            echo "polkit: display check: hint no, $a is exactly 0 (authorized, no password)"
                        else
                            fail "polkit: display check: hint no, $a gave $rc instead of exactly 0; Display='$PHDISP'"
                        fi
                    done
                    # hint yes: reboot and power-off are refused (exit 1).
                    HINT=$(set_hint true)
                    [ "$HINT" = yes ] || fail "polkit: display check: the hint read-back after set-true is '$HINT', expected yes"
                    for a in reboot power-off; do
                        if pkcheck_refused_process "$UTRI" "$a"; then
                            echo "polkit: display check: hint yes, $a is refused (exit 1)"
                        else
                            fail "polkit: display check: hint yes, $a was NOT refused; Display='$PHDISP'"
                        fi
                    done
                    set_hint false >/dev/null 2>&1 || true
                fi
            fi
        fi
        # Round 4 point 1: the user-scope process is stopped only AFTER the ssh case
        # and the display check above.
        if [ -n "$UPID" ]; then
            kill "$UPID" 2>/dev/null || true
            runuser -u "$ACCOUNT" -- env XDG_RUNTIME_DIR=/run/user/10000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/10000/bus \
                systemctl --user stop taos-p6-userscope.scope >/dev/null 2>&1 || true
        fi
        # Clean the seatless stand-in up too (the EXIT trap covers both as a backstop).
        [ -n "$SSHSESS" ] && loginctl terminate-session "$SSHSESS" >/dev/null 2>&1 || true
        systemctl stop taos-p6-ssh >/dev/null 2>&1 || true
        # The status rule (item 8): the runner has no taos-status account, so this part
        # makes one (a system account, no login), starts a sleep as it, and checks that
        # reboot and manage-units are refused for that process. With the rule taken away
        # again, reboot is NOT refused: its default for an account without a session is
        # auth_admin_keep (allow_inactive), so pkcheck without an agent answers 2 (needs
        # authentication), not 1. That is told apart from the refusal here. The old
        # list-sessions control is gone: it is not a real action and its result was never
        # checked.
        guard_session
        useradd --system --no-create-home --shell /usr/sbin/nologin taos-status || fail "polkit: cannot create the taos-status account"
        if id taos-status >/dev/null 2>&1; then
            runuser -u taos-status -- setsid sleep 98766 </dev/null >/dev/null 2>&1 &
            STATUS_PID=""
            n=50
            while [ "$n" -gt 0 ]; do
                for d in /proc/[0-9]*/cmdline; do
                    cl=$( { tr '\0' ' ' <"$d"; } 2>/dev/null) || continue
                    [ "${cl% }" = "sleep 98766" ] || continue
                    u=$(stat -c %u "$d" 2>/dev/null) || u=""
                    su=$(id -u taos-status 2>/dev/null) || su=""
                    if [ -n "$su" ] && [ "$u" = "$su" ]; then
                        STATUS_PID=${d#/proc/}; STATUS_PID=${STATUS_PID%/cmdline}
                        break
                    fi
                done
                [ -n "$STATUS_PID" ] && break
                sleep 0.2; n=$((n - 1))
            done
            if [ -z "$STATUS_PID" ]; then
                fail "polkit: no taos-status process could be started"
            else
                STRIPLE=$(proc_triple "$STATUS_PID")
                # reboot refused by the status rule (exit 1).
                n=50; rc=""
                while [ "$n" -gt 0 ]; do
                    pkcheck --process "$STRIPLE" --action-id org.freedesktop.login1.reboot >/dev/null 2>&1
                    rc=$?
                    [ "$rc" = 1 ] && break
                    sleep 0.2; n=$((n - 1))
                done
                [ "$rc" = 1 ] && echo "polkit: taos-status, reboot is refused (exit 1)" || fail "polkit: taos-status, reboot was NOT refused (exit $rc)"
                # manage-units refused by the status rule (exit 1).
                n=50; rc=""
                while [ "$n" -gt 0 ]; do
                    pkcheck --process "$STRIPLE" --action-id org.freedesktop.systemd1.manage-units >/dev/null 2>&1
                    rc=$?
                    [ "$rc" = 1 ] && break
                    sleep 0.2; n=$((n - 1))
                done
                [ "$rc" = 1 ] && echo "polkit: taos-status, manage-units is refused (exit 1)" || fail "polkit: taos-status, manage-units was NOT refused (exit $rc)"
                # CONTROL: with the status rule taken away, reboot is not refused.
                mv "$polkit_status_rule" "$polkit_status_rule.off"
                n=50; ctrl_ok=0; rc=""
                while [ "$n" -gt 0 ]; do
                    pkcheck --process "$STRIPLE" --action-id org.freedesktop.login1.reboot >/dev/null 2>&1
                    rc=$?
                    case $rc in 0|2|3) ctrl_ok=1; break ;; esac
                    sleep 0.2; n=$((n - 1))
                done
                mv "$polkit_status_rule.off" "$polkit_status_rule"
                case $rc in
                    0|2|3) echo "polkit: taos-status control: with the status rule removed, reboot is not refused (exit $rc)" ;;
                    1) fail "polkit: taos-status control: the status rule was removed but reboot was still refused; the check proves nothing" ;;
                    *) fail "polkit: taos-status control: reboot gave an error code ($rc), expected 0, 2 or 3" ;;
                esac
                # Stop the status stand-in's sleep so the machine is clean.
                kill "$STATUS_PID" 2>/dev/null || true
            fi
        fi
        # Leave the hint as it was and stop the session.
        set_hint false >/dev/null 2>&1 || true
    fi
fi
systemctl stop taos-mobile.service 2>/dev/null || true
reset
P6_DONE=1

# ---- 7: the boot step on real systemd --------------------------------------------------------------------------
# The boot step is taos-screen-boot moving the enable between taos-kiosk.service
# and taos-screen.service, and taos-screen-start reading /var/lib/taos/screen and
# starting ONE screen. This part runs the real taos-screen-boot, taos-screen-start
# and taos-screen.service on real systemd, in the five cases of the card:
#   a. native-once with a good session: the session is up and the setting says kiosk.
#   b. native-once with a failing session (each mode of part 2): the kiosk comes back.
#   c. native with a failing start and a status stand-in: the status page.
#   d. native failing with no status page: nothing active, the log line there.
#   e. taos-screen-boot off: the kiosk is enabled, taos-screen is not.
# taos-screen-boot on is proven first (it needs a finished install), then the five
# cases run with the boot choice on the screen step; case e switches back with off.
# taos-screen.service is started by hand here, the way graphical.target would at
# boot: it is never left enabled at the end, and enabling it would race this part's
# own systemctl calls. The real programs run; nothing is stubbed.

echo "boot: installing the screen step"
cp "$KWIN"/bin/taos-screen-boot /usr/local/bin/taos-screen-boot
cp "$KWIN"/bin/taos-screen-start /usr/local/bin/taos-screen-start
cp "$KWIN"/bin/taos-screen-set /usr/local/bin/taos-screen-set
cp "$KWIN"/systemd/taos-screen.service /etc/systemd/system/taos-screen.service
chmod 755 /usr/local/bin/taos-screen-boot /usr/local/bin/taos-screen-start /usr/local/bin/taos-screen-set
chmod 644 /etc/systemd/system/taos-screen.service
# taos-screen-boot on/off enable and disable taos-kiosk.service. The kiosk stand-in
# the earlier parts made has no [Install], so systemctl enable would refuse it; the
# real kiosk unit has [Install] WantedBy=graphical.target. Give the stand-in that
# section (same Conflicts and ExecStart as before), so the switch is real.
printf '[Unit]\nConflicts=plasma-mobile.service getty@tty1.service\n[Service]\nExecStart=/bin/sleep infinity\n[Install]\nWantedBy=graphical.target\n' \
    >/etc/systemd/system/taos-kiosk.service
# The finished-install marker taos-screen-boot on checks (installed.list a file and
# no txn/undo journal; `on` refuses an unfinished install).
mkdir -p /var/lib/taos-native-session
: >/var/lib/taos-native-session/installed.list
systemctl daemon-reload

# boot_run SETTING: set the setting, clear the boot step and the screens, run it.
# taos-screen.service is RemainAfterExit, so it is stopped first or a second start
# would not run taos-screen-start again.
boot_run() {
    setting "$1"
    systemctl stop taos-screen.service taos-status.service 2>/dev/null || true
    reset
    systemctl start taos-screen.service || fail "boot: taos-screen.service did not start"
}

# The switch the card asks for, before the five cases: the boot choice moves to the
# screen step (taos-screen enabled, taos-kiosk disabled), which is the state cases
# a to d run in. taos-screen-start starts nothing while the kiosk is enabled, so the
# kiosk must be off for them.
setting kiosk
taos-screen-boot on || fail "boot: taos-screen-boot on refused"
[ "$(systemctl is-enabled taos-screen.service)" = enabled ] || fail "boot: taos-screen.service is not enabled after on"
[ "$(systemctl is-enabled taos-kiosk.service)" = disabled ] || fail "boot: taos-kiosk.service is not disabled after on"
echo "boot: taos-screen-boot on -> taos-screen enabled, taos-kiosk disabled"

# a. native-once with a good session: the step sets kiosk FIRST, then the session
#    comes up (mode ready), and the setting says kiosk.
mode ready; boot_run native-once
wait_for 25 taos-mobile active || fail "boot a: the session is not up (native-once, good session)"
sleep 1
[ "$(cat "$SCREEN")" = kiosk ] || fail "boot a: the setting is '$(cat "$SCREEN")', expected kiosk"
echo "boot a: native-once good: session up, setting=$(cat "$SCREEN")"

# b. native-once with each failing mode of part 2: the trial already set kiosk, so
#    the session's failure brings the kiosk back through the fallback's kiosk row.
for m in hangs ends ends-later fails-later; do
    mode "$m"; boot_run native-once
    wait_for 25 taos-kiosk active || fail "boot b($m): the kiosk did not come back (session $(state taos-mobile))"
    sleep 1
    [ "$(state taos-mobile)" != active ] || fail "boot b($m): the session still runs under the kiosk"
    echo "boot b($m): kiosk=$(state taos-kiosk) session=$(state taos-mobile)"
done

# c. native with a failing start and a status stand-in: the status page. The setting
#    stays native (NOT native-once, which would set kiosk first), so the fallback's
#    status row starts taos-status.
mode fails-later
printf '[Unit]\nDescription=taos-status stand-in (boot test)\n[Service]\nExecStart=/bin/sleep infinity\n' >/etc/systemd/system/taos-status.service
systemctl daemon-reload
boot_run native
wait_for 25 taos-status active || fail "boot c: the status stand-in did not come up (session $(state taos-mobile))"
sleep 1
[ "$(state taos-kiosk)" != active ] || fail "boot c: the kiosk came back (it must not)"
[ "$(state taos-mobile)" != active ] || fail "boot c: the session still runs"
echo "boot c: status=$(state taos-status) kiosk=$(state taos-kiosk)"

# d. native failing with no status page: nothing active, the log line there. The
#    status stand-in is GONE (LoadState not loaded), so the fallback goes dark.
mode fails-later
systemctl stop taos-status.service 2>/dev/null || true
rm -f /etc/systemd/system/taos-status.service
systemctl daemon-reload
boot_run native
n=200
while [ "$n" -gt 0 ] && ! grep -q 'no status page is installed' "$LOG"; do
    sleep 0.2; n=$((n - 1))
done
grep -q 'no status page is installed' "$LOG" || fail "boot d: the fallback did not log the dark row"
sleep 5
[ "$(state taos-kiosk)" != active ] || fail "boot d: the kiosk came back (it must not)"
[ "$(state taos-mobile)" != active ] || fail "boot d: the session is still active"
[ "$(state taos-status)" != active ] || fail "boot d: the status page is active (it must not be installed)"
echo "boot d: nothing active, the log line is there"

# e. taos-screen-boot off: the kiosk is enabled, taos-screen is not.
taos-screen-boot off || fail "boot e: taos-screen-boot off refused"
[ "$(systemctl is-enabled taos-kiosk.service)" = enabled ] || fail "boot e: taos-kiosk.service is not enabled after off"
[ "$(systemctl is-enabled taos-screen.service)" = disabled ] || fail "boot e: taos-screen.service is not disabled after off"
echo "boot e: taos-screen-boot off -> taos-kiosk enabled, taos-screen disabled"

# Leave the machine clean: the boot step stopped, no screen running. The boot choice
# stays on the kiosk (case e's off), which is what the phone boots.
systemctl stop taos-screen.service 2>/dev/null || true
systemctl stop taos-mobile.service taos-kiosk.service plasma-mobile.service taos-screen-fallback.service taos-status.service 2>/dev/null || true
systemctl reset-failed
# ---- 8: the install at the start and the way back (tsk-gzy3xj) ----------------------------------------
# REAL systemd, stand-in installer. This part proves the WIRING of the units
# only: the real apply, start, fallback and trial-ok programs run, but the real
# installer does NOT (the runner is not postmarketOS and not aarch64, and the
# stand-in kiosk has no install section). A stand-in installer is written into
# each staged version folder (make_version above): it copies that version's
# stand-in taos-kwin-session to /opt/taos/kwin/bin, writes installed.id, moves
# the folders as rotate does, and knows --recover. The ready check waits for the
# version's healthy marker (a runner has no KWin), so it can tell a version that
# comes up from one that does not.
STATE=/var/lib/taos-native-session
# No status page: the dark row of tsk-7hzida must run in 8c and 8d. Parts 4 and
# 6 may have left the stand-in status unit here; take the file away so LoadState
# is not-found (the real systemctl answers, not a stub).
rm -f /etc/systemd/system/taos-status.service
systemctl daemon-reload
mode part8
reset
setting native
# Part 7 ends with the kiosk enabled, and then taos-screen-start starts nothing (a
# rule, not a fault). The phone this part is about has native as its normal screen.
systemctl disable taos-kiosk.service 2>/dev/null
[ "$(systemctl is-enabled taos-kiosk.service)" != enabled ] || fail "part8: the kiosk is still enabled, nothing below would start"

# The baseline: version A installed and its session running. A is started by
# hand (no trial): it is the phone's normal screen, not an update.
make_version "$STATE/next" A
taos-native-apply >/dev/null 2>&1 || fail "part8: applying A failed"
[ -d "$STATE/current" ] || fail "part8: A was not installed"
rm -f "$STATE/trial"
: >"$LOG"
systemctl start --no-block taos-mobile.service
wait_for 30 taos-mobile active || fail "part8: A's session did not come up"
# "active" comes before the session's first line, so wait for the line.
n=50
while [ "$n" -gt 0 ] && ! grep -q 'version=A' "$LOG"; do sleep 0.2; n=$((n - 1)); done
grep -q 'version=A' "$LOG" || fail "part8: A's session did not run"

# 8a: put version B aside WHILE the session runs, then start the screen step
# again. The new version runs and the trial is gone. (The screen step is
# restarted: it is RemainAfterExit, and the old session is stopped first, or
# `start taos-mobile.service` on the running unit would be a no-op.)
make_version "$STATE/next" B
bid=$(sha256sum "$STATE/next/SUMS" | cut -d' ' -f1)
systemctl stop taos-mobile.service 2>/dev/null || true
reset
: >"$LOG"
systemctl restart taos-screen.service || fail "part8: the screen step did not run"
n=300
while [ "$n" -gt 0 ] && ! grep -q 'version=B' "$LOG"; do sleep 0.2; n=$((n - 1)); done
grep -q 'version=B' "$LOG" || fail "part8: B did not run after the screen step"
n=300
while [ "$n" -gt 0 ] && [ -f "$STATE/trial" ]; do sleep 0.2; n=$((n - 1)); done
[ ! -f "$STATE/trial" ] || fail "part8: the trial is still there after B came up"
# The trial also goes when the fallback takes B back: say WHICH version is there.
[ "$(cat "$STATE/installed.id")" = "$bid" ] || fail "part8: B is not the installed version (8a)"
[ "$(state taos-mobile)" = active ] || fail "part8: B's session is not up (8a)"
echo "part8 8a: B=$(state taos-mobile) trial=gone kiosk=$(state taos-kiosk)"
systemctl stop taos-mobile.service 2>/dev/null || true
reset

# 8b: a version that hangs (C). The one before it (B) runs again, and the kiosk
# never started. C is staged and installed by the screen step; its ready check
# never answers, so the fallback runs the native block and brings B back.
make_version "$STATE/next" C hang
: >"$LOG"
systemctl restart taos-screen.service || fail "part8: the screen step did not run (8b)"
n=300
while [ "$n" -gt 0 ] && ! grep -q 'version=B' "$LOG"; do sleep 0.2; n=$((n - 1)); done
grep -q 'version=B' "$LOG" || fail "part8: the hanging version did not bring B back"
# The fallback stays until B is known; then B is what is installed and running.
wait_for 60 taos-screen-fallback inactive || fail "part8: the fallback did not end (8b)"
[ "$(cat "$STATE/installed.id")" = "$bid" ] || fail "part8: B is not the installed version (8b)"
[ "$(state taos-mobile)" = active ] || fail "part8: B's session is not up (8b)"
[ ! -f "$STATE/trial" ] || fail "part8: a trial is left after the way back (8b)"
[ "$(state taos-kiosk)" != active ] || fail "part8: the kiosk started (it must not)"
echo "part8 8b: B=$(state taos-mobile) kiosk=$(state taos-kiosk) (the kiosk never started)"
systemctl stop taos-mobile.service 2>/dev/null || true
reset

# 8c: the old version that fails in its first second (its ExecStartPre fails):
# the dark row runs. The way back is a version whose ExecStartPre fails, so when
# the fallback brings it back and stays until it is known, the start fails and
# the fallback goes on with the tsk-7hzida rows: no status page, the dark row.
rm -rf "$STATE"
mkdir -p "$STATE"
make_version "$STATE/current" X
make_version "$STATE/previous" F
xid=$(sha256sum "$STATE/current/SUMS" | cut -d' ' -f1)
echo "$xid" >"$STATE/installed.id"
# `new`, not `tried`: taos-screen-start marks it and starts X, X fails, and the
# FALLBACK brings F back. With `tried` the start itself would go back to F and the
# fallback's native block would never run.
echo "new $xid" >"$STATE/trial"
fid=$(sha256sum "$STATE/previous/SUMS" | cut -d' ' -f1)
# Make every version fail in its first second, at ExecStartPre (the pin check).
printf '#!/bin/sh\nexit 1\n' >/usr/local/bin/taos-mobile-pin-check
: >"$LOG"
systemctl restart taos-screen.service || fail "part8: the screen step did not run (8c)"
n=300
while [ "$n" -gt 0 ] && ! grep -q 'no status page is installed' "$LOG"; do sleep 0.2; n=$((n - 1)); done
grep -q 'no status page is installed' "$LOG" || fail "part8: the dark row did not run for the failing version"
grep -q 'the old version is installed; starting it once' "$LOG" || fail "part8: the fallback did not bring the old version back (8c)"
[ "$(cat "$STATE/installed.id")" = "$fid" ] || fail "part8: the way back is not the installed version (8c)"
echo "part8 8c: the way back was started once, failed too, dark row ran (kiosk=$(state taos-kiosk))"
printf '#!/bin/sh\nexit 0\n' >/usr/local/bin/taos-mobile-pin-check
systemctl stop taos-mobile.service 2>/dev/null || true
reset

# 8d: the control: without trial the same hang ends in the dark row. Setting
# native, no trial: the fallback does NOT run the native block, so the hang ends
# in the dark row (tsk-7hzida), proving the native block is what 8b changed.
make_version "$STATE/next" C hang
taos-native-apply >/dev/null 2>&1 || fail "part8: applying C (control) failed"
rm -f "$STATE/trial"   # no trial: the native block must stay out
: >"$LOG"
systemctl restart taos-screen.service || fail "part8: the screen step did not run (8d)"
n=300
while [ "$n" -gt 0 ] && ! grep -q 'no status page is installed' "$LOG"; do sleep 0.2; n=$((n - 1)); done
grep -q 'no status page is installed' "$LOG" || fail "part8: control: the hang without trial did not end in the dark row"
echo "part8 8d: control dark row ran (kiosk=$(state taos-kiosk))"
systemctl stop taos-mobile.service 2>/dev/null || true
reset
# Leave the machine clean: the staged folders and the state go.
rm -rf "$STATE"
systemctl daemon-reload

[ "$bad" = 0 ] || { journalctl -b --no-pager -u 'taos-*' -u plasma-mobile | tail -250; exit 1; }
echo "session start: ok"
