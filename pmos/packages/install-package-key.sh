#!/bin/sh
# Make this phone trust packages signed with the taOS package key. Run as root ON the handset.
# Idempotent. --uninstall takes the key away again. No other key is touched.
# ROOT=<folder> works on another root than / (tests).
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
KEY='taos-mobile@local-6b2c25de.rsa.pub'
DIR="${ROOT:-}/etc/apk/keys"

[ -n "${ROOT:-}" ] || [ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
[ -d "$DIR" ] || { echo "FAIL: $DIR does not exist, is this Alpine or postmarketOS?" >&2; exit 1; }

case "${1:-}" in
    --uninstall)
        rm -f "$DIR/$KEY"
        [ ! -e "$DIR/$KEY" ] && echo "PASS: $KEY is gone"
        exit ;;
    "") ;;
    *) echo "usage: $0 [--uninstall]" >&2; exit 64 ;;
esac

[ "$(head -n 1 "$HERE/$KEY")" = "-----BEGIN PUBLIC KEY-----" ] || { echo "FAIL: $HERE/$KEY is not a public key" >&2; exit 1; }
# apk finds a key by its file name, so the name is part of the key. Complete before visible.
cp "$HERE/$KEY" "$DIR/.$KEY.new"
chmod 0644 "$DIR/.$KEY.new"
mv "$DIR/.$KEY.new" "$DIR/$KEY"
cmp -s "$HERE/$KEY" "$DIR/$KEY" || { echo "FAIL: the installed key differs" >&2; exit 1; }
echo "PASS: $KEY installed, packages signed with it no longer need --allow-untrusted"
