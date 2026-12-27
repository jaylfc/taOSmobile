#!/bin/sh
# check_no_plasma_power_service.sh: the taOS session starts no Plasma power service.
#
# With no arguments it checks the units this repo ships: pmos/kwin/systemd and the units the
# installer puts in place. With one or more paths it checks those files instead, so a made-up unit can
# be shown to fail. A unit that names powerdevil or org_kde_powerdevil fails the check: under Plasma
# that service owns the power key, and the taOS session owns it instead (taos-power-key), so the two
# must never meet. Exits 0 when no named unit mentions a Plasma power service, 1 otherwise.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
kwin=$(cd "$here/.." && pwd)

found=
if [ "$#" -gt 0 ]; then
    for f in "$@"; do
        [ -f "$f" ] || { echo "check: no such file: $f" >&2; exit 1; }
        if grep -qiE 'powerdevil|org_kde_powerdevil' "$f"; then
            found="$found $f"
        fi
    done
else
    for f in "$kwin"/systemd/*.service "$kwin"/etc/logind-taos-phone.conf; do
        [ -f "$f" ] || continue
        if grep -qiE 'powerdevil|org_kde_powerdevil' "$f"; then
            found="$found $f"
        fi
    done
fi

if [ -n "$found" ]; then
    echo "check: a unit names a Plasma power service:$found" >&2
    exit 1
fi
exit 0
