#!/bin/sh
# install-bundle.sh: install or remove the self-contained native taOS apps on the phone.
#
#   install-bundle.sh <staging root>     install (run as root on the handset)
#   install-bundle.sh --uninstall        remove everything this installs: the ONE-COMMAND ROLLBACK
#
# The staging root is what build-bundle.sh produced. Everything lands in /opt/taos/phone plus the
# wrappers, .desktop files and icons under /usr/local listed in /opt/taos/phone/MANIFEST, so the
# rollback removes exactly that list and touches nothing else (no system package, no Qt, no Mesa).
set -eu
P=/opt/taos/phone

if [ "${1:-}" = "--uninstall" ]; then
    [ -r "$P/MANIFEST" ] || { echo "nothing installed ($P/MANIFEST missing)"; exit 0; }
    # every entry outside $P: wrappers, desktop files, icons
    grep -v "^\./opt/taos/phone/" "$P/MANIFEST" | sed 's|^\.||' | while read -r f; do
        case $f in /usr/local/*) rm -f "$f" ;; esac
    done
    rm -rf "$P"
    rmdir /opt/taos 2>/dev/null || true
    echo "removed $P and its wrappers"
    exit 0
fi

stage=${1:?usage: install-bundle.sh <staging root> | --uninstall}
[ -r "$stage$P/MANIFEST" ] || { echo "no bundle at $stage$P" >&2; exit 1; }
# refuse to overwrite anything under /usr/local that this bundle does not own (collected first:
# an exit inside the while-pipeline would only leave its subshell)
conflicts=$(grep -v "^\./opt/taos/phone/" "$stage$P/MANIFEST" | sed 's|^\.||' | while read -r f; do
    if [ -e "$f" ] && ! { [ -r "$P/MANIFEST" ] && grep -qFx ".$f" "$P/MANIFEST"; }; then echo "$f"; fi
done)
if [ -n "$conflicts" ]; then
    echo "refusing: these exist and are not ours:" >&2; echo "$conflicts" >&2; exit 1
fi
rm -rf "$P.new"
mkdir -p /opt/taos
cp -a "$stage$P" "$P.new"
chown -R root:root "$P.new"
rm -rf "$P"
mv "$P.new" "$P"
grep -v "^\./opt/taos/phone/" "$P/MANIFEST" | sed 's|^\.||' | while read -r f; do
    install -D -m "$(stat -c %a "$stage$f")" "$stage$f" "$f"
done
echo "installed $P ($(du -sh "$P" | cut -f1)); rollback: $0 --uninstall"
