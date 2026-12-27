#!/bin/sh
# check_no_plasma_power_service.sh [file...]: the taOS session starts no Plasma power service.
#
# Without arguments it checks every file in pmos/kwin/systemd, the folder all our units are installed from;
# with paths it checks those files. A file that names powerdevil (org_kde_powerdevil is its program) fails:
# under Plasma that service owns the power key, here taos-power-key does, and the two must never meet.
# Finding no file to check is a failure too, never a pass.
set -eu

if [ "$#" -eq 0 ]; then
    units=$(cd "$(dirname "$0")/../systemd" && pwd)
    set -- "$units"/*
fi
bad=0
for f in "$@"; do
    [ -f "$f" ] || { echo "check: no such file: $f" >&2; exit 1; }
    if grep -i powerdevil "$f" >&2; then
        echo "check: $f names a Plasma power service" >&2
        bad=1
    fi
done
exit "$bad"
