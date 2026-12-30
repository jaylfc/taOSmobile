#!/bin/sh
# install-native-session.sh: put the native taOS phone session on the phone BESIDE the kiosk. Nothing is enabled
# or started: `taos-session-mode native` does that, by hand, later.
#
#   install-native-session.sh --bundle <dir> [--root <prefix>] [--user <name>]   (run as root on the phone)
#   install-native-session.sh --uninstall [--root <prefix>]
#
# The bundle layout and what is installed where: README.md next to this file.
# --root prefixes every path on the target, for tests. --user names the account of taos-mobile.service.
#
# Every change is noted in an undo journal, on the disk, before it is made, so a run that failed, was killed or lost
# power puts back what was there. One run at a time, and never under a running native session.
# installed.list is the running total of all good runs, and is what --uninstall works from.
set -eu
umask 022

HERE=$(cd "$(dirname "$0")" && pwd)
STATE=/var/lib/taos-native-session
HOLD=$STATE/txn
TREES="/opt/taos/shell /opt/taos/shell.previous /opt/taos/kwin"
TAB=$(printf '\t')
NL='
'
BUNDLE= ROOT= USER_NAME= UNINSTALL=0 OPEN=0

die() { echo "install-native-session: $*" >&2; exit 1; }
warn() { echo "WARNING: $*" >&2; }
usage() { echo "usage: install-native-session.sh --bundle <dir> | --uninstall [--root <prefix>] [--user <name>]" >&2; exit 2; }
# The account name that goes into the lock rule's JavaScript must be a safe POSIX
# name for polkit: first character a-z or _, every character a-z, 0-9, _ or -, at
# most 32. One function for BOTH places the name is checked (--user, and the name
# resolved from the unit's uid), under LC_ALL=C so the ranges are the ASCII ranges
# and not whatever the locale folds them into. A `case` glob alone is not the check:
# `[a-z_][a-z0-9_-]*` means first character, second character, then ANYTHING, so it
# accepted `jay/x`, `ja y` and `ab"||true||"` and refused the one-letter `j`. The
# second glob `*[!a-z0-9_-]*` refuses any character outside the set, the empty name
# and a name with a newline or a space; the length check refuses more than 32.
# The LC_ALL=C lives in a subshell: the check is byte-exact, the rest of the script
# keeps its locale. Returns 0 valid, 1 an odd character or the wrong first one,
# 2 longer than 32.
valid_polkit_name() {
    (
        LC_ALL=C
        export LC_ALL
        valid_name=$1
        case $valid_name in
            [a-z_]*) ;;
            * ) exit 1 ;;
        esac
        case $valid_name in
            *[!a-z0-9_-]* ) exit 1 ;;
        esac
        [ ${#valid_name} -le 32 ] || exit 2
        exit 0
    )
}
name_refused() {
    rc=0
    valid_polkit_name "$1" || rc=$?
    case $rc in
        0) return 0 ;;
        2) die "USER_NAME '$1' is too long (max 32 chars)" ;;
        * ) die "USER_NAME '$1' is not a valid account name for polkit (need a name of 1 to 32 characters: first a-z or _, then a-z, 0-9, _ or -)" ;;
    esac
}

while [ $# -gt 0 ]; do
    case $1 in
        --bundle) [ $# -ge 2 ] || usage; BUNDLE=$2; shift 2 ;;
        --root) [ $# -ge 2 ] || usage; ROOT=$2; shift 2 ;;
        --user) [ $# -ge 2 ] || usage; USER_NAME=$2; shift 2 ;;
        --uninstall) UNINSTALL=1; shift ;;
        *) usage ;;
    esac
done
[ "$UNINSTALL" = 1 ] || [ -n "$BUNDLE" ] || usage
# An account name given on the command line must be a valid POSIX name for polkit's
# JS: first a-z or _, then a-z, 0-9, _ or -, at most 32 (valid_polkit_name, the one
# function both checks use). Refuse an odd name here, before anything is read or
# changed. (The name resolved from the unit's uid goes through the same function
# later, once it is known, because it comes from the phone's own passwd.)
if [ -n "$USER_NAME" ]; then
    name_refused "$USER_NAME"
fi
if [ -n "$ROOT" ]; then
    ROOT=$(cd "$ROOT" && pwd) || die "no such --root"
    ROOT=${ROOT%/}
fi

# ---- is this the phone? ---------------------------------------------------------------------------------------
[ "$(id -u)" = 0 ] || die "must run as root"
grep -q '^ID="\{0,1\}postmarketos"\{0,1\}$' "$ROOT/etc/os-release" 2>/dev/null || die "this is not a postmarketOS system"
[ "$(uname -m)" = aarch64 ] || die "this machine is not aarch64"

# One run at a time: a second one would take the first one's journal for a dead run's and undo it. The lock is on a
# directory that is always there, so a refused run leaves nothing behind.
exec 9<"$ROOT/etc"
flock -n 9 || die "another install or uninstall is running"
case $(systemctl is-active taos-mobile.service 2>/dev/null || true) in
    active|activating|reloading|deactivating) die "the native session is running: go back first (taos-session-mode kiosk)" ;;
esac
unit_uid=$(sed -n 's/^User=//p' "$HERE/systemd/taos-mobile.service")

# ---- the journal ----------------------------------------------------------------------------------------------
present() { [ -e "$1" ] || [ -L "$1" ]; }
# The "." marks a whole line: one cut short by a power loss is skipped, its change was never made. The sync puts the
# line, and the copy a "back" line points to, on the disk before the change itself.
journal() { printf '%s\t%s\t%s\t.\n' "$1" "$2" "${3:-}" >>"$ROOT$HOLD/undo"; sync; }
record() { printf '%s\t%s%s\n' "$1" "$2" "${3:+$TAB$3}" >>"$ROOT$HOLD/list.add"; }
listed() { [ -f "$ROOT$STATE/installed.list" ] && awk -F'\t' -v p="$1" '($1 == "F" || $1 == "B") && $2 == p { f = 1 } END { exit !f }' "$ROOT$STATE/installed.list"; }
# A directory we made in an earlier run: same list, the D rows.
listed_dir() { [ -f "$ROOT$STATE/installed.list" ] && awk -F'\t' -v p="$1" '$1 == "D" && $2 == p { f = 1 } END { exit !f }' "$ROOT$STATE/installed.list"; }

# Undo the unfinished run, newest entry first. Each entry is cut from the journal once it is undone, so a rollback that
# is itself interrupted goes on where it stopped. Needs no free space: a full disk is a likely reason to be here.
# If something cannot be put back it stops and returns 1, and keeps the journal and the saved originals.
rollback() {
    set +e
    undo=$ROOT$HOLD/undo dirs= entries= failed=
    [ ! -f "$undo" ] || entries=$(LC_ALL=C awk -F'\t' '
        { at[NR] = n + 0; line[NR] = $4 == "." ? $1 "\t" $2 "\t" $3 : ""; n += length($0) + 1 }
        END { for (i = NR; i > 0; i--) if (line[i] != "") print at[i] "\t" line[i] }' "$undo") || failed="the journal"
    set -f; IFS=$NL
    for e in $entries; do
        at=${e%%"$TAB"*}; e=${e#*"$TAB"}
        op=${e%%"$TAB"*}; e=${e#*"$TAB"}
        a=${e%%"$TAB"*}; b=${e#*"$TAB"}
        case $op in
            gone) rm -rf "$ROOT$a" || failed=$a ;;
            back) ! present "$ROOT$a" || { rm -rf "$ROOT$b" && mv "$ROOT$a" "$ROOT$b"; } || failed=$b ;;
            # The state directory still holds the journal: its turn comes at the end.
            dir) rmdir "$ROOT$a" 2>/dev/null || dirs="$dirs$NL$a"; continue ;;
        esac
        [ -z "$failed" ] || break
        truncate -s "$at" "$undo"
        sync
    done
    if [ -z "$failed" ]; then
        rm -rf "$ROOT$HOLD"
        for d in $dirs; do rmdir "$ROOT$d" 2>/dev/null; done
    fi
    unset IFS; set +f
    set -e
    [ -z "$failed" ] || { warn "could not put back $failed; the saved originals are kept in $HOLD, run this again"; return 1; }
}

on_exit() {
    rc=$?
    trap '' INT TERM HUP
    if [ "$OPEN" = 1 ] && [ ! -f "$ROOT$HOLD/done" ]; then
        [ "$rc" -ne 0 ] || rc=1
        if rollback; then
            echo "install-native-session: failed: what was there before has been put back" >&2
        else
            echo "install-native-session: failed, and NOT everything was put back" >&2
        fi
        systemctl daemon-reload || warn "systemctl daemon-reload failed"
    fi
    exit "$rc"
}
trap on_exit EXIT
trap 'exit 1' INT TERM HUP

# A run is committed by one rename, undo -> done. Then only the leftovers are left to remove.
finish() { rm -rf "$ROOT/opt/taos/shell.previous.taos-old" "$ROOT/opt/taos/kwin.taos-old" "$ROOT$HOLD"; }

# A run that was killed (power loss, kill -9) left its journal behind: finish it, one way or the other.
recover() {
    if [ -f "$ROOT$STATE/installed.list.removing" ]; then
        echo "finishing an earlier uninstall"
        forget
    fi
    present "$ROOT$HOLD" || return 0
    if [ -f "$ROOT$HOLD/done" ]; then
        finish
    else
        echo "undoing an earlier run that did not finish"
        rollback || die "an earlier run could not be undone; nothing else was changed"
    fi
}

# ---- uninstall ------------------------------------------------------------------------------------------------
# The running user manager (if there is one) learns about the changed guard unit. Best effort: a reboot does it too.
reload_user() {
    [ -S "$ROOT/run/user/$unit_uid/systemd/private" ] || return 0
    name=$(awk -F: -v u="$unit_uid" '$3 == u { print $1; exit }' "$ROOT/etc/passwd")
    runuser -u "$name" -- env XDG_RUNTIME_DIR="/run/user/$unit_uid" systemctl --user daemon-reload ||
        warn "the user manager of $name did not reload its units; it will after a reboot"
}

# The second half of an uninstall: everything is restored, now drop the backups. Only what the list names: each backup
# by its path, then the directories that are left empty. Can be run again after an interruption.
forget() {
    list=$ROOT$STATE/installed.list.removing
    dirs=$(awk -F'\t' '$1 == "D" { print $2 }' "$list" | sort -r)
    awk -F'\t' '$1 == "B" { print $2 }' "$list" | while IFS= read -r p; do rm -f "$ROOT$STATE/backup$p"; done
    awk -F'\t' '$1 == "T" { print $2 }' "$list" | while IFS= read -r p; do rm -rf "$ROOT$STATE/backup$p"; done
    [ ! -d "$ROOT$STATE/backup" ] || find "$ROOT$STATE/backup" -depth -type d -exec rmdir {} \; 2>/dev/null || true
    rm -f "$list"
    for d in $dirs; do rmdir "$ROOT$d" 2>/dev/null || true; done
}

# Files, links and folders alike.
same() {
    if [ -L "$1" ] || [ -L "$2" ]; then
        [ -L "$1" ] && [ -L "$2" ] && [ "$(readlink "$1")" = "$(readlink "$2")" ]
    else
        diff -r "$1" "$2" >/dev/null 2>&1
    fi
}

# put_back <copy> <path>: by rename, and only once the new file is whole. A copy cut short by a full disk must never
# stand in the original's place: the next run would take it for the original. A login file is never missing either.
# A folder is not compared: a dangling link in it would look like a difference for ever.
put_back() {
    rm -rf "$2.taos-new"
    if ! cp -a "$1" "$2.taos-new" || { [ ! -d "$1" ] && ! same "$1" "$2.taos-new"; }; then
        rm -rf "$2.taos-new"
        die "could not put back ${2#"$ROOT"}; the original is kept in ${1#"$ROOT"}, run this again"
    fi
    mv -f "$2.taos-new" "$2"
}

# Plasma's own settings, ~/.config/plasmashellrc of the account. `[Shell] ShellPackage=` names the package Plasma Mobile
# loads, and without that package plasmashell does not start. Plasma Mobile is what the kiosk falls back to, so the
# settings must never name a package that is not there: the key goes before the package does, and comes back after it.
PACKAGE=org.taos.mobileshell
PLASMARC=.config/plasmashellrc
PACKAGE_DIR=.local/share/plasma/shells/$PACKAGE

# plasma_key get|drop|add <file>: print the package the settings name (the last one counts), or the settings without
# the key that names ours, or the settings with it.
plasma_key() {
    awk -v op="$1" -v ours="$PACKAGE" '
        /^[ \t]*\[/ { shell = /^[ \t]*\[Shell\](\[\$i\])?[ \t]*$/ }
        shell && /^[ \t]*ShellPackage(\[\$[a-z]+\])?[ \t]*=/ {
            name = $0; sub(/^[^=]*=[ \t]*/, "", name); sub(/[ \t]*$/, "", name)
            if (op == "drop" && name == ours) next
        }
        op != "get" { print }
        op == "add" && shell && !added { print "ShellPackage=" ours; added = 1 }
        END {
            if (op == "get") print name
            if (op == "add" && !added) print "\n[Shell]\nShellPackage=" ours
        }' "$2"
}

# plasma_write drop|add <settings>: by rename, with the owner and mode it had, and only once the new file is whole.
plasma_write() {
    if ! cp -a "$2" "$2.taos-new" || ! plasma_key "$1" "$2" >"$2.taos-new" || ! plasma_key "$1" "$2" | diff - "$2.taos-new" >/dev/null 2>&1; then
        rm -f "$2.taos-new"
        die "could not write ${2#"$ROOT"}; it is as it was, run this again"
    fi
    mv -f "$2.taos-new" "$2"
}

# plasma_back <settings> <saved copy>: the key as it was. What Plasma or the person wrote since then stays.
plasma_back() {
    rc=$ROOT$1 was=$ROOT$2 now=
    present "$was" || { [ "$(plasma_key get "$rc" 2>/dev/null)" = "$PACKAGE" ] || warn "$1 was not put back: its saved copy $2 is missing"; return 0; }
    rm -f "$rc.taos-new"
    [ ! -f "$rc" ] || now=$(plasma_key get "$rc") || die "could not read $1; the settings as they were are in $2, run this again"
    if [ "$now" != "$PACKAGE" ]; then
        if ! present "$ROOT${1%"$PLASMARC"}$PACKAGE_DIR"; then
            warn "$1 no longer names $PACKAGE, because that package is not there; the settings as they were stay in $2"
            return 0
        elif [ -n "$now" ]; then
            warn "$1 names another shell now, $now; it stays, and the settings as they were are in $2"
            return 0
        elif ! present "$rc" || plasma_key drop "$was" | diff - "$rc" >/dev/null 2>&1; then
            put_back "$was" "$rc"
        else
            plasma_write add "$rc"
        fi
        sync
    fi
    rm -f "$was"
}

# The power key's rule counts for a device that is already there only when udev looks at it again, or from the next boot.
# Best effort: the install or uninstall stands. The key's node is the one name etc/70-taos-power-key.rules is about.
KEY_RULE=/etc/udev/rules.d/70-taos-power-key.rules
KEY_NODE=/dev/input/by-path/platform-c440000.spmi-platform-c440000.spmi:pmic@0:pon@1300:pwrkey-event
power_key_access() { # give | take
    if [ -e "$ROOT$KEY_NODE" ] && udevadm control --reload; then
        case $1 in
            give) udevadm trigger --action=change --name-match="$ROOT$KEY_NODE" && return 0 ;;
            take) setfacl -x "u:$unit_uid" "$ROOT$KEY_NODE" && return 0 ;;
        esac
    fi
    echo "the access to the power key changes with the next boot" >&2
}

uninstall() {
    recover
    list=$ROOT$STATE/installed.list
    [ -f "$list" ] || { echo "nothing installed ($STATE/installed.list is missing)"; return 0; }
    key=0
    ! listed "$KEY_RULE" || key=1
    awk -F'\t' '$1 == "F" { print $2 }' "$list" | while IFS= read -r p; do rm -f "$ROOT$p"; done
    awk -F'\t' '$1 == "D" { print $2 }' "$list" | sort -r | while IFS= read -r p; do rmdir "$ROOT$p" 2>/dev/null || true; done
    # The trees as they were: directories with their modes, and every file that is now missing. A file that is there
    # now was not written by us, and stays. If it differs from the original, the original is kept too.
    awk -F'\t' '$1 == "T" { print $2 }' "$list" | while IFS= read -r t; do
        old=$ROOT$STATE/backup$t
        (cd "$old" && find . -type d) | while IFS= read -r p; do
            mkdir -p "$ROOT$t/$p"
            chmod "$(stat -c %a "$old/$p")" "$ROOT$t/$p"
            chown "$(stat -c %u:%g "$old/$p")" "$ROOT$t/$p"
        done
        (cd "$old" && find . ! -type d) | while IFS= read -r p; do
            if ! present "$ROOT$t/$p"; then
                put_back "$old/$p" "$ROOT$t/$p"
            elif ! same "$old/$p" "$ROOT$t/$p"; then
                saved=$STATE/moved/originals.$(date +%Y%m%d-%H%M%S).$$$t/${p#./}
                mkdir -p "$(dirname "$ROOT$saved")"
                mv "$old/$p" "$ROOT$saved"
                warn "$t/${p#./} is not the original; it stays, and the original is in $saved"
            fi
        done
    done
    awk -F'\t' '$1 == "B" { print $2 }' "$list" | while IFS= read -r p; do
        mkdir -p "$(dirname "$ROOT$p")"
        put_back "$ROOT$STATE/backup$p" "$ROOT$p"
    done
    # Oldest first: that is the copy that was there before us. A later one stays where it is, never deleted. The saved copy
    # goes only when the original is back, so an uninstall that is killed here is finished by the next one.
    awk -F'\t' '$1 == "M"' "$list" | while IFS="$TAB" read -r _ orig saved; do
        if ! present "$ROOT$saved"; then
            present "$ROOT$orig" || warn "$orig was not put back: its saved copy $saved is missing"
            continue
        elif ! present "$ROOT$orig"; then
            put_back "$ROOT$saved" "$ROOT$orig"
            sync
        elif ! same "$ROOT$saved" "$ROOT$orig"; then
            warn "$orig exists again; the copy moved away earlier stays in $saved"
            continue
        fi
        rm -rf "$ROOT$saved"
    done
    # Only now: the package these settings name is back.
    awk -F'\t' '$1 == "K"' "$list" | while IFS="$TAB" read -r _ orig saved; do plasma_back "$orig" "$saved"; done
    # The restored files are on the disk before the backups go. The list is renamed first, so a second go after an
    # interruption does not remove what was just restored.
    sync
    mv "$list" "$list.removing"
    sync
    forget
    systemctl daemon-reload
    reload_user
    [ "$key" = 0 ] || power_key_access take
    echo "removed the native session; the kiosk was not touched"
}

# ---- the screen step: exactly one of the kiosk unit and the screen unit is enabled ---------------
# The screen step (tsk-7mbncy) starts one screen at boot; the kiosk unit is the other way. Both on
# would start two screens and they conflict; none on would leave the phone without one.
KIOSK_UNIT=taos-kiosk.service
SCREEN_UNIT=taos-screen.service
# Read the printed word, not the exit code: `static` is a unit with no [Install], it exits 0 but is
# not on. A unit that gives no answer at all (systemctl missing, unit not found, empty output) also
# counts as not enabled: this installer installs taos-screen.service itself, so a phone not set up
# yet has no screen unit, and "not enabled" is the true reading of that, not a hidden failure.
enabled_word() { case $(systemctl is-enabled "$1" 2>/dev/null || true) in enabled | enabled-runtime | alias) return 0 ;; esac; return 1; }

if [ "$UNINSTALL" = 1 ]; then
    # `taos-screen-boot on` can switch the kiosk off in between the enabled_word
    # check below and the removal of the screen files, and then the files are
    # gone with the kiosk off: no screen at the next boot. So take the boot
    # lock first, when there is a run folder to lock in. Only -n: busybox flock
    # may not know -w. Hold it until the installer ends; never record or remove
    # the lock file. No "$ROOT/run" folder (a --root prefix) means no lock.
    #
    # The open is tested in a subshell first (tsk-p4xyqp point 4): a failed
    # redirection on `exec` ends the shell with a bare shell word, not our line,
    # and `>` would truncate the lock file. Open it 8<> (read-write, nothing
    # truncated); when that cannot be done, end with one clear line through die,
    # nothing removed.
    if [ -d "$ROOT/run" ]; then
        if ! ( old_umask=$(umask); umask 077; exec 8<>"$ROOT/run/taos-screen-boot.lock" ) 2>/dev/null; then
            die "cannot open $ROOT/run/taos-screen-boot.lock; nothing removed"
        fi
        exec 8<>"$ROOT/run/taos-screen-boot.lock"
        flock -n 8 || die "a screen switch is running; try again"
    fi
    # installed.list means the screen step is on the phone. Taking it away while the kiosk is off
    # leaves nothing to start a screen. A missing list, or an interrupted uninstall that already
    # renamed the list, still goes through to uninstall.
    if [ -f "$ROOT$STATE/installed.list" ] && ! enabled_word "$KIOSK_UNIT"; then
        die "$KIOSK_UNIT is not enabled: removing the screen step would leave the phone without a screen; run taos-screen-boot off first"
    fi
    uninstall
    exit 0
fi

# ---- checks: nothing is changed until all of them pass --------------------------------------------------------
# First, so the checks see the phone as it was before a run that was killed, not half way through it.
recover
BUNDLE=$(cd "$BUNDLE" && pwd) || die "no such bundle directory"
[ -f "$BUNDLE/MANIFEST" ] || die "the bundle has no MANIFEST"
odd=$(cd "$BUNDLE" && find . ! -type f ! -type d)
[ -z "$odd" ] || die "the bundle holds links or special files (copy with cp -L): $odd"
listed_files=$(sed 's/^[0-9a-f]\{64\} [ *]//; s|^\./||' "$BUNDLE/MANIFEST" | sort)
actual_files=$(cd "$BUNDLE" && find . -type f ! -path ./MANIFEST | sed 's|^\./||' | sort)
[ "$listed_files" = "$actual_files" ] || die "MANIFEST does not list exactly the files in the bundle"
(cd "$BUNDLE" && sha256sum -c MANIFEST >/dev/null 2>&1) || die "checksum mismatch against MANIFEST"

is_elf() { [ "$(od -An -tx1 -N4 "$1" | tr -d ' \n')" = 7f454c46 ]; }
# 64 bit, little endian, e_machine 183 (aarch64)
is_aarch64() {
    h=$(od -An -tx1 -N20 "$1" | tr -d ' \n')
    case $h in 7f454c460201*) [ "$(printf '%s' "$h" | cut -c37-40)" = b700 ] ;; *) return 1 ;; esac
}
printf '%s\n' "$actual_files" | while IFS= read -r f; do
    ! is_elf "$BUNDLE/$f" || is_aarch64 "$BUNDLE/$f" || die "$f is not an aarch64 ELF"
done
for f in bin/taos-bar bin/taos-launcher bin/taos-power-menu plugins/platforms/libqwayland.so plugins/wayland-shell-integration/liblayer-shell.so; do
    [ -f "$BUNDLE/$f" ] && is_aarch64 "$BUNDLE/$f" || die "$f is missing or is not an aarch64 ELF"
done
for f in bin/taos-shell-session bin/taos-bar bin/taos-launcher bin/taos-power-menu; do
    [ -x "$BUNDLE/$f" ] || die "$f is missing or not executable"
done
[ -f "$BUNDLE/kwin/install.sh" ] || die "the bundle has no kwin/install.sh"

[ -n "$USER_NAME" ] || USER_NAME=$(awk -F: -v u="$unit_uid" '$3 == u { print $1; exit }' "$ROOT/etc/passwd")
account=$(awk -F: -v n="$USER_NAME" '$1 == n { print $3 ":" $6; exit }' "$ROOT/etc/passwd")
[ -n "$USER_NAME" ] && [ -n "$account" ] || die "no such account: ${USER_NAME:-uid $unit_uid}"
uid=${account%%:*}
home=${account#*:}
[ "$uid" = "$unit_uid" ] || die "$USER_NAME has uid $uid, but taos-mobile.service runs as uid $unit_uid"
case $home in /?*) ;; *) die "$USER_NAME has no usable home directory" ;; esac
# The name resolved from the unit's uid (when --user was not given) goes through the
# SAME function as --user (valid_polkit_name): the phone's own passwd can hold a
# name the lock rule's JavaScript must not carry. (--user was validated at the top,
# before any read.)
name_refused "$USER_NAME"

# True when exactly one of the two is enabled. Both on, or neither on, is refused by name.
kiosk_enabled() {
    k=0; s=0
    enabled_word "$KIOSK_UNIT" && k=1
    enabled_word "$SCREEN_UNIT" && s=1
    if [ "$k" = 1 ] && [ "$s" = 1 ]; then
        die "both $KIOSK_UNIT and $SCREEN_UNIT are enabled: the phone would start two screens"
    fi
    [ "$k" = 1 ] || [ "$s" = 1 ] || die "neither $KIOSK_UNIT nor $SCREEN_UNIT is enabled: this is not a phone with a screen step"
    return 0
}
kiosk_enabled

# ---- the screen setting's folder: a guard, read only, in the checks phase --------------------------
# /var/lib/taos holds the screen setting. If another account could write it, it could swap the setting
# and change which screen the phone shows, so a folder that is a link, owned by someone else, or writable
# for group or others is refused and nothing is changed. This runs before any write, so a refusal leaves
# the tree as it was. The folder is made later, once the journal is open, by screen_folder_make.
SCREEN_DIR=/var/lib/taos
# check_screen_folder <uid> <mode>: takes the stat result. Refuses a non-root owner or group/other write.
check_screen_folder() {
    if [ "$1" != 0 ]; then
        die "$SCREEN_DIR is not owned by root (uid $1): another account could swap the screen setting"
    fi
    if [ $((0$2 & 0022)) -ne 0 ]; then
        die "$SCREEN_DIR is writable by group or others (mode $2): another account could swap the screen setting"
    fi
    return 0
}
# screen_folder_guard: refuse a bad pre-existing folder before anything is written. A folder we made in
# an earlier run is ours and is left as it is. A missing folder is fine here (screen_folder_make makes it).
screen_folder_guard() {
    [ -e "$ROOT$SCREEN_DIR" ] || [ -L "$ROOT$SCREEN_DIR" ] || return 0
    if [ -L "$ROOT$SCREEN_DIR" ]; then
        die "$SCREEN_DIR is a link: the screen setting must be in a real folder of root"
    fi
    listed_dir "$SCREEN_DIR" && return 0
    info=$(stat -c '%u %a' "$ROOT$SCREEN_DIR" 2>/dev/null) || die "could not read $SCREEN_DIR"
    set -- $info
    check_screen_folder "$1" "$2"
}
screen_folder_guard

rc=$home/$PLASMARC
plasma_shell=
[ ! -f "$ROOT$rc" ] || plasma_shell=$(plasma_key get "$ROOT$rc") || die "could not read $rc"
[ "$plasma_shell" != "$PACKAGE" ] || [ ! -L "$ROOT$rc" ] || die "$rc is a link and names $PACKAGE: put the file itself there"

# The session finds the shell's programs by name, so each gets a link in /usr/local/bin. Never over a stranger's file.
links=$(cd "$BUNDLE/bin" && find . -type f ! -name qt.conf | sed 's|^\./||' | sort)
for n in $links; do
    dest=$ROOT/usr/local/bin/$n
    ! present "$dest" || listed "/usr/local/bin/$n" || die "/usr/local/bin/$n exists and is not ours"
done

# ---- install --------------------------------------------------------------------------------------------------
first=1
[ ! -f "$ROOT$STATE/installed.list" ] || first=0
made=
d=$STATE
while [ ! -d "$ROOT$d" ]; do made="$d $made"; d=$(dirname "$d"); done
for d in $made; do mkdir "$ROOT$d"; done
mkdir "$ROOT$HOLD"
OPEN=1
for d in $made; do journal dir "$d"; record D "$d"; done

# mkd <dir>: mkdir -p that can be undone
mkd() {
    [ -d "$ROOT$1" ] && return 0
    mkd "$(dirname "$1")"
    journal dir "$1"
    record D "$1"
    mkdir "$ROOT$1"
}

# keep <path>: before writing <path>, save what is there (for this run's undo, and the first time for --uninstall)
keep() {
    mkd "$(dirname "$1")"
    journal gone "$1.taos-new"
    if present "$ROOT$1"; then
        mkdir -p "$(dirname "$ROOT$HOLD/old$1")"
        cp -a "$ROOT$1" "$ROOT$HOLD/old$1"
        journal back "$HOLD/old$1" "$1"
        if ! listed "$1"; then
            mkdir -p "$(dirname "$ROOT$HOLD/backup$1")"
            cp -a "$ROOT$1" "$ROOT$HOLD/backup$1"
            record B "$1"
        fi
    else
        journal gone "$1"
        listed "$1" || record F "$1"
    fi
}

put() { # <source> <path> <mode>
    keep "$2"
    cp "$1" "$ROOT$2.taos-new"
    chmod "$3" "$ROOT$2.taos-new"
    mv -f "$ROOT$2.taos-new" "$ROOT$2"
}

# screen_folder_make: create /var/lib/taos when it is missing, root's and 755, and journal it so
# --uninstall removes it again. A folder that is ours (made by an earlier run) is left as it is.
screen_folder_make() {
    [ -d "$ROOT$SCREEN_DIR" ] && return 0
    mkd "$SCREEN_DIR"
    chown 0:0 "$ROOT$SCREEN_DIR" 2>/dev/null || true
    chmod 755 "$ROOT$SCREEN_DIR"
}
# write_screen_default: write the default `kiosk` through the installed taos-screen-set, only when no
# setting exists. The setting and its lock file are journaled, so --uninstall takes them away again.
# On a phone ROOT is empty and the program writes /var/lib/taos/screen. Under --root TAOS_SCREEN_FILE
# points it into that folder, but it never listens to that as root: it would write to the machine the
# test runs on. So there root writes the two files itself.
write_screen_default() {
    [ -f "$ROOT$SCREEN_DIR/screen" ] && return 0
    keep "$SCREEN_DIR/screen"
    keep "$SCREEN_DIR/screen.lock"
    if [ -n "$ROOT" ] && [ "$(id -u)" = 0 ]; then
        : >"$ROOT$SCREEN_DIR/screen.lock"
        echo kiosk >"$ROOT$SCREEN_DIR/screen"
        chmod 600 "$ROOT$SCREEN_DIR/screen.lock"
        chmod 644 "$ROOT$SCREEN_DIR/screen"
        return 0
    fi
    TAOS_SCREEN_FILE="$ROOT$SCREEN_DIR/screen" "$ROOT/usr/local/bin/taos-screen-set" kiosk
}

# move_aside <path> <to>: rename, undone by renaming back. Both in one directory, so it is atomic.
move_aside() {
    journal back "$2" "$1"
    mv "$ROOT$1" "$ROOT$2"
}

mkd /opt/taos
if [ "$first" = 1 ]; then
    for t in $TREES; do
        [ -d "$ROOT$t" ] || continue
        mkdir -p "$ROOT$HOLD/backup/opt/taos"
        cp -a "$ROOT$t" "$ROOT$HOLD/backup$t"
        record T "$t"
    done
fi

# The shell: built beside the old one, then swapped by rename. An unchanged bundle leaves both copies alone.
new=/opt/taos/shell.taos-new
journal gone "$new"
mkdir "$ROOT$new"
for d in bin lib plugins qml; do
    [ ! -d "$BUNDLE/$d" ] || cp -a "$BUNDLE/$d" "$ROOT$new/$d"
done
cp "$BUNDLE/MANIFEST" "$ROOT$new/MANIFEST"
chown -R 0:0 "$ROOT$new"
chmod -R go-w "$ROOT$new"
if [ -d "$ROOT/opt/taos/shell" ] && diff -r "$ROOT/opt/taos/shell" "$ROOT$new" >/dev/null 2>&1; then
    rm -rf "$ROOT$new"
else
    # Ours in the old copy, so ours in shell.previous too. Anything else in there is carried along but not claimed.
    if [ -d "$ROOT/opt/taos/shell" ]; then
        (cd "$ROOT/opt/taos/shell" && find . ! -type d) | while IFS= read -r p; do
            p=${p#./}
            if [ "$first" = 1 ] || listed "/opt/taos/shell/$p"; then record F "/opt/taos/shell.previous/$p"; fi
        done
    fi
    (cd "$ROOT$new" && find . ! -type d) | while IFS= read -r p; do record F "/opt/taos/shell/${p#./}"; done
    ! present "$ROOT/opt/taos/shell.previous" || move_aside /opt/taos/shell.previous /opt/taos/shell.previous.taos-old
    if present "$ROOT/opt/taos/shell"; then
        move_aside /opt/taos/shell /opt/taos/shell.previous
    else
        journal gone /opt/taos/shell
    fi
    mv "$ROOT$new" "$ROOT/opt/taos/shell"
fi

# KWin session files: the bundle's own install.sh, into a copy, then the same swap.
new=/opt/taos/kwin.taos-new
journal gone "$new"
[ ! -d "$ROOT/opt/taos/kwin" ] || cp -a "$ROOT/opt/taos/kwin" "$ROOT$new"
kwin_install() { sh "$BUNDLE/kwin/install.sh" "$@"; }
# Once into an empty directory, only to learn which files it writes; then over the copy.
kwin_install --destdir "$ROOT$HOLD/kwin-files" --prefix /opt/taos/kwin >/dev/null
(cd "$ROOT$HOLD/kwin-files/opt/taos/kwin" && find . ! -type d) | while IFS= read -r p; do record F "/opt/taos/kwin/${p#./}"; done
kwin_install ${ROOT:+--destdir "$ROOT"} --prefix "$new"
if present "$ROOT/opt/taos/kwin"; then
    move_aside /opt/taos/kwin /opt/taos/kwin.taos-old
else
    journal gone /opt/taos/kwin
fi
mv "$ROOT$new" "$ROOT/opt/taos/kwin"

for n in $links; do
    keep "/usr/local/bin/$n"
    ln -s "/opt/taos/shell/bin/$n" "$ROOT/usr/local/bin/$n.taos-new"
    mv -f "$ROOT/usr/local/bin/$n.taos-new" "$ROOT/usr/local/bin/$n"
done

put "$HERE/bin/taos-mobile-pin-check" /usr/local/bin/taos-mobile-pin-check 755
put "$HERE/bin/taos-mobile-ready" /usr/local/bin/taos-mobile-ready 755
put "$HERE/bin/taos-screen-guard" /usr/local/bin/taos-screen-guard 755
put "$HERE/../kiosk/bin/taos-session-mode" /usr/local/bin/taos-session-mode 755
put "$HERE/etc/pam.d/kde-fingerprint" /etc/pam.d/kde-fingerprint 644
put "$HERE/etc/pam.d/kde-smartcard" /etc/pam.d/kde-smartcard 644
# The phone screen switch, stage 0. A drop-in in logind.conf.d is merged with the image's own
# /usr/lib/systemd/logind.conf, so it names both power keys and hides nothing. NEVER write a whole
# /etc/systemd/logind.conf here: a file of that name in /etc hides the image's setting completely and
# systemd's built-in default then switches the phone off on a short press (see etc/logind-taos-phone.conf).
put "$HERE/etc/logind-taos-phone.conf" /etc/systemd/logind.conf.d/50-taos-phone.conf 644
# Mask ctrl-alt-del.target, recorded like every other file, so --uninstall brings back exactly what
# was there. The mask counts from the daemon-reload below. logind is never restarted, reloaded or killed:
# that can end the running session, so the drop-in counts from the next boot (said at the end).
keep "/etc/systemd/system/ctrl-alt-del.target"
ln -s /dev/null "$ROOT/etc/systemd/system/ctrl-alt-del.target.taos-new"
mv -f "$ROOT/etc/systemd/system/ctrl-alt-del.target.taos-new" "$ROOT/etc/systemd/system/ctrl-alt-del.target"
put "$HERE/../kiosk/etc/50-taos-session.rules" /etc/polkit-1/rules.d/50-taos-session.rules 644
put "$HERE/systemd/taos-screen-guard.service" /etc/systemd/user/taos-screen-guard.service 644
put "$HERE/bin/taos-power-key" /usr/local/bin/taos-power-key 755
put "$HERE/etc/70-taos-power-key.rules" "$KEY_RULE" 644
put "$HERE/etc/40-taos-status.rules" /etc/polkit-1/rules.d/40-taos-status.rules 644
# The lock rule is a template: USER_NAME is the phone's session account. Render it
# into the journal's temp area ($HOLD, made above), refuse if the placeholder
# survived, then put the rendered file. The repo file keeps the placeholder; only
# the installed file has the name.
lock_tmp="$ROOT$HOLD/60-taos-session-lock.rules.rendered"
sed "s/USER_NAME/$USER_NAME/g" "$HERE/etc/60-taos-session-lock.rules" >"$lock_tmp" || { rm -f "$lock_tmp"; die "cannot render the lock rule"; }
grep -q '"USER_NAME"' "$lock_tmp" && { rm -f "$lock_tmp"; die "the lock rule still holds the placeholder after rendering"; }
put "$lock_tmp" /etc/polkit-1/rules.d/60-taos-session-lock.rules 644
rm -f "$lock_tmp"
put "$HERE/systemd/taos-power-key.service" /etc/systemd/user/taos-power-key.service 644
put "$HERE/systemd/taos-mobile-ready.service" /etc/systemd/system/taos-mobile-ready.service 644
put "$HERE/systemd/taos-mobile.service" /etc/systemd/system/taos-mobile.service 644
put "$HERE/bin/taos-screen-set" /usr/local/bin/taos-screen-set 755
put "$HERE/bin/taos-screen-boot" /usr/local/bin/taos-screen-boot 755
put "$HERE/bin/taos-screen-start" /usr/local/bin/taos-screen-start 755
put "$HERE/systemd/taos-screen.service" /etc/systemd/system/taos-screen.service 644
# tsk-7hzida: the screen fallback, the way back that is not always the kiosk.
put "$HERE/bin/taos-screen-fallback" /usr/local/bin/taos-screen-fallback 755
put "$HERE/systemd/taos-screen-fallback.service" /etc/systemd/system/taos-screen-fallback.service 644

# The screen step needs its setting's folder and a default. The folder was guarded above; now make it
# (root 755, journaled) when it is missing, then write the default `kiosk` through the installed
# taos-screen-set, only when no setting exists. The installer still enables nothing.
screen_folder_make
write_screen_default

# set_aside <path> <what>: move something of the account's that would win over ours out of the way, and keep it
set_aside() {
    mkd "$STATE/moved"
    saved=$STATE/moved/${1##*/}.$(date +%Y%m%d-%H%M%S).$$
    journal gone "$saved"
    cp -a "$ROOT$1" "$ROOT$saved"
    journal back "$saved" "$1"
    rm -rf "$ROOT$1"
    record M "$1" "$saved"
    echo "moved $2 $1 to $saved"
}

# Before the package itself is moved (see plasma_key).
if [ "$plasma_shell" = "$PACKAGE" ]; then
    mkd "$STATE/moved"
    saved=$STATE/moved/${rc##*/}.$(date +%Y%m%d-%H%M%S).$$
    journal gone "$saved"
    cp -a "$ROOT$rc" "$ROOT$saved"
    journal gone "$rc.taos-new"
    journal back "$saved" "$rc"
    plasma_write drop "$ROOT$rc"
    record K "$rc" "$saved"
    echo "$rc no longer names $PACKAGE, so Plasma Mobile uses its own shell; the old settings are in $saved"
fi

# A copy of our lock package in the account's own data directory wins over /opt: move it out of Plasma's sight.
own=$home/$PACKAGE_DIR
! present "$ROOT$own" || set_aside "$own" "the old lock screen copy"
# So does a guard unit in the account's own unit directory. The same unit there does no harm and stays.
own=$home/.config/systemd/user/taos-screen-guard.service
if present "$ROOT$own" && ! diff "$ROOT$own" "$HERE/systemd/taos-screen-guard.service" >/dev/null 2>&1; then
    set_aside "$own" "a different screen guard unit"
fi

systemctl daemon-reload

# "static" is what a unit with no [Install] reports, and it exits 0: compare the word, not the exit code.
state=$(systemctl is-enabled taos-mobile.service 2>/dev/null || true)
case $state in
    static|disabled) ;;
    *) die "taos-mobile.service must not be enabled, but is-enabled says '$state'" ;;
esac
kiosk_enabled

# ---- record it ------------------------------------------------------------------------------------------------
for t in $TREES; do
    [ -d "$ROOT$t" ] || continue
    find "$ROOT$t" -type d | while IFS= read -r p; do
        p=${p#"$ROOT"}
        [ -d "$ROOT$HOLD/backup$p" ] || [ -d "$ROOT$STATE/backup$p" ] || record D "$p"
    done
done
if [ -d "$ROOT$HOLD/backup" ]; then
    [ -d "$ROOT$STATE/backup" ] || journal gone "$STATE/backup"
    mkd "$STATE/backup"
    cp -a "$ROOT$HOLD/backup/." "$ROOT$STATE/backup/"
fi
[ -f "$ROOT$STATE/installed.list" ] || journal gone "$STATE/installed.list"
touch "$ROOT$STATE/installed.list" "$ROOT$HOLD/list.add"
# A path keeps the first kind it was recorded with: a later run must not turn an original (B) into one of ours (F).
awk -F'\t' '{ k = ($1 == "F" || $1 == "B") ? "file\t" $2 : $0 } !seen[k]++' \
    "$ROOT$STATE/installed.list" "$ROOT$HOLD/list.add" >"$ROOT$HOLD/list.new"
if [ -s "$ROOT$STATE/installed.list" ]; then
    cp -a "$ROOT$STATE/installed.list" "$ROOT$HOLD/list.old"
    journal back "$HOLD/list.old" "$STATE/installed.list"
fi
mv -f "$ROOT$HOLD/list.new" "$ROOT$STATE/installed.list"
sync
mv "$ROOT$HOLD/undo" "$ROOT$HOLD/done"
OPEN=0
sync
finish
reload_user
power_key_access give
[ -x "$ROOT/usr/bin/setfacl" ] || warn "/usr/bin/setfacl is missing (package acl): the session cannot read the power key, so the key does nothing until it is there and the phone has booted again"

# ---- reports: the install stands whatever they say ------------------------------------------------------------
if verdict=$(TAOS_ETC="$ROOT/etc" "$ROOT/usr/local/bin/taos-mobile-pin-check" "$uid" 2>&1); then
    echo "PIN check: PASS (uid $uid)"
else
    warn "PIN check FAILED, taos-mobile.service will refuse to start: $verdict"
fi
conf=$home/.config/taos/sway.d/20-display.conf
if [ -f "$ROOT$conf" ]; then
    grep -E '^output .* scale 1(\.0+)?([[:space:]]|$)' "$ROOT$conf" | while IFS= read -r line; do
        warn "$conf saves scale 1, which is unreadably small if this is the phone's panel: $line"
    done
fi
echo "installed the native session beside the kiosk; nothing was enabled or started"
echo "the power key setting for logind counts from the next boot; logind was not restarted"
echo "switch with: taos-session-mode native   undo this install with: $0 --uninstall"
