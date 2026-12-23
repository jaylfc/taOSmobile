#!/bin/sh
# Run pmbootstrap inside a container that may not create device files (LXC, Incus).
# Usage: pmb-in-container.sh <work folder> <pmbootstrap checkout> <pmbootstrap arguments...>
#
# Everything runs as root of an own user, mount and process namespace. Outside it those are the
# plain uids 100000 and up, and every mount is gone when the command ends. The work folder holds
# the package key, so it must be private (0700) and owned by uid 100000. See README.md.
set -eu
[ $# -ge 3 ] || { sed -n 3p "$0" >&2; exit 64; }
HERE=$(cd "$(dirname "$0")" && pwd)
W=$(readlink -f "$1"); PMB=$(readlink -f "$2"); shift 2
[ -d "$PMB/pmb" ] || { echo "no pmbootstrap checkout in $PMB" >&2; exit 1; }
[ "$(stat -c '%a %u' "$W")" = "700 100000" ] || { echo "$W must be mode 0700 and owned by uid 100000" >&2; exit 1; }
exec sudo -n unshare -Umpf --map-users=0:100000:65536 --map-groups=0:100000:65536 -S 0 -G 0 \
    --propagation private --kill-child sh -c '
set -eu
HERE=$1; W=$2; PMB=$3; X=$4; shift 4
umask 022
export HOME="$W/home" LANG=C.UTF-8
export PATH="$HERE/shim:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin${X:+:$X}"
mkdir -p "$HOME"
mount -t proc proc /proc
mount -t binfmt_misc binfmt_misc /proc/sys/fs/binfmt_misc
# pmbootstrap binds /sys and unmounts it again piece by piece, which the kernel refuses for the
# mounts inherited from the container. No build needs what is in it.
mount -t tmpfs -o size=1M tmpfs /sys
python3 -I -c "
import sys
sys.path.insert(0, sys.argv[1])
sys.argv = [\"pmbootstrap\"] + sys.argv[2:]
import pmb
sys.exit(pmb.main())
" "$PMB" --as-root -y -c "$W/pmb.cfg" -w "$W/work" -p "$W/aports" "$@"
' sh "$HERE" "$W" "$PMB" "${PMB_EXTRA_PATH:-}" "$@"
