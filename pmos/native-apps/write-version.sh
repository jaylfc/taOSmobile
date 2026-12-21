#!/bin/sh
# write-version.sh: record what a native-apps bundle was built from.
#
#   write-version.sh <src dir> <out file> [root]     (root defaults to /)
#
# Writes exactly three key=value lines, in this order, atomically (temp file
# in the same dir as out, then mv):
#   taos_native_sha=<git -C <src> rev-parse HEAD; else the first line of <src>/NATIVE_REV if it is 7-40 hex; else 'unknown'>
#   qt=<x.y.z from <root>/usr/lib/libQt6Core.so.6.*.*, or 'unknown'/'ambiguous'>
#   mesa=<x.y.z from <root>/usr/lib/libgallium-*.so, or 'unknown'/'ambiguous'>
# 'ambiguous' when more than one real file matches (symlinks never count).
set -eu
src=${1:?usage: write-version.sh <src dir> <out file> [root]}
out=${2:?usage: write-version.sh <src dir> <out file> [root]}
root=${3:-/}

# 1. taOS native source SHA. An inherited GIT_DIR (a git hook exports one) would make
#    git -C read ANOTHER checkout, so drop the repository-location variables first.
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_OBJECT_DIRECTORY GIT_NAMESPACE
if sha=$(git -C "$src" rev-parse HEAD 2>/dev/null); then
    :
elif [ -r "$src/NATIVE_REV" ]; then
    sha=$(head -n 1 "$src/NATIVE_REV" | tr -d '\r')
    if printf '%s' "$sha" | grep -qE '^[0-9a-f]{7,40}$'; then
        :
    else
        sha=unknown
    fi
else
    sha=unknown
fi

# $1 = dir, $2 = pattern; sets MATCH_N and MATCH_ONE (real files only, no symlinks)
MATCH_N=0
MATCH_ONE=
match_files() {
    MATCH_N=0
    MATCH_ONE=
    for f in "$1"/$2; do
        [ -e "$f" ] || continue            # glob did not match
        [ -f "$f" ] && [ ! -L "$f" ] || continue   # a real file, never a symlink
        MATCH_N=$((MATCH_N + 1))
        MATCH_ONE=$f
    done
}

# 2. Qt
match_files "$root/usr/lib" 'libQt6Core.so.6.*.*'
if [ "$MATCH_N" -eq 0 ]; then
    qt=unknown
elif [ "$MATCH_N" -gt 1 ]; then
    qt=ambiguous
else
    b=${MATCH_ONE##*/}
    qt=${b#libQt6Core.so.}
fi

# 3. Mesa
match_files "$root/usr/lib" 'libgallium-*.so'
if [ "$MATCH_N" -eq 0 ]; then
    mesa=unknown
elif [ "$MATCH_N" -gt 1 ]; then
    mesa=ambiguous
else
    b=${MATCH_ONE##*/}
    b=${b#libgallium-}
    mesa=${b%.so}
fi

# atomic write: temp file beside out, then mv
dir=$(dirname "$out")
tmp=$(mktemp "$dir/.write-version.XXXXXX") || exit 1
{
    printf 'taos_native_sha=%s\n' "$sha"
    printf 'qt=%s\n' "$qt"
    printf 'mesa=%s\n' "$mesa"
} > "$tmp"
# mktemp makes 0600 and install-bundle.sh copies with cp -a: keep VERSION world-readable.
chmod 0644 "$tmp"
mv "$tmp" "$out"
