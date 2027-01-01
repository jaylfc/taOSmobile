#!/bin/sh
# install-bundle.sh: install or remove the self-contained native taOS apps on the phone.
#
#   install-bundle.sh <staging root> [--controller-url URL]  install (run as root on the handset)
#   install-bundle.sh --uninstall                            remove everything this installs: the ONE-COMMAND ROLLBACK
#
# The staging root is what build-bundle.sh produced. Everything lands in /opt/taos/phone plus the
# wrappers, .desktop files and icons under /usr/local listed in /opt/taos/phone/MANIFEST, so the
# rollback removes exactly that list and touches nothing else (no system package, no Qt, no Mesa).
# /etc/taos/shell.env is written on install and left in place on uninstall: taOS's desktop shell
# (taos-shell-session) sources it too, so removing it here would break more than this bundle.
set -eu
P=/opt/taos/phone

if [ "${1:-}" = "--uninstall" ]; then
    [ -r "$P/MANIFEST" ] || { echo "nothing installed ($P/MANIFEST missing)"; exit 0; }
    # every entry outside $P: wrappers, desktop files, icons
    grep -v "^#" | grep -v "^\./opt/taos/phone/" "$P/MANIFEST" | sed 's|^\.||' | while read -r f; do
        case $f in /usr/local/*) rm -f "$f" ;; esac
    done
    rm -rf "$P"
    rmdir /opt/taos 2>/dev/null || true
    echo "removed $P and its wrappers"
    exit 0
fi

stage=${1:?usage: install-bundle.sh <staging root | bundle.tar.gz> [--controller-url URL] | --uninstall}
shift
cleanup_stage=
case $stage in
    *.tar.gz|*.tgz)
        tarball=$stage
        checksum="${tarball}.sha256"
        [ -r "$tarball" ] || { echo "install-bundle.sh: tarball not readable: $tarball" >&2; exit 1; }
        [ -r "$checksum" ] || { echo "install-bundle.sh: checksum file missing: $checksum" >&2; exit 1; }
        ( cd "$(dirname "$tarball")" && sha256sum -c "$(basename "$checksum")" ) || {
            echo "install-bundle.sh: checksum verification failed for $tarball" >&2
            exit 1
        }
        cleanup_stage=$(mktemp -d)
        trap 'rm -rf "$cleanup_stage"' EXIT
        tar -xzf "$tarball" -C "$cleanup_stage"
        if [ -d "$cleanup_stage/stage/opt/taos/phone" ]; then
            stage="$cleanup_stage/stage"
        else
            stage="$cleanup_stage"
        fi
        ;;
esac
controller_url=
controller_url_given=0
while [ $# -gt 0 ]; do
    case $1 in
        --controller-url)
            shift
            if [ $# -eq 0 ]; then
                echo "install-bundle.sh: --controller-url needs a URL" >&2
                exit 2
            fi
            controller_url=$1
            controller_url_given=1
            shift
            ;;
        --controller-url=*)
            echo "install-bundle.sh: unexpected argument: $1" >&2
            exit 2
            ;;
        *)
            echo "install-bundle.sh: unexpected argument: $1" >&2
            exit 2
            ;;
    esac
done
if [ $controller_url_given -eq 1 ] && [ -z "$controller_url" ]; then
    echo "install-bundle.sh: empty controller URL" >&2
    exit 2
fi
[ -r "$stage$P/MANIFEST" ] || { echo "no bundle at $stage$P" >&2; exit 1; }
# refuse to overwrite anything under /usr/local that this bundle does not own (collected first:
# an exit inside the while-pipeline would only leave its subshell)
conflicts=$(grep -v "^#" | grep -v "^\./opt/taos/phone/" "$stage$P/MANIFEST" | sed 's|^\.||' | while read -r f; do
    if [ -e "$f" ] && ! { [ -r "$P/MANIFEST" ] && grep -qFx ".$f" "$P/MANIFEST"; }; then echo "$f"; fi
done)
if [ -n "$conflicts" ]; then
    echo "refusing: these exist and are not ours:" >&2; echo "$conflicts" >&2; exit 1
fi
here=$(dirname "$(readlink -f "$0")")
if [ $controller_url_given -eq 1 ]; then
    "$here/write-shell-env.sh" /etc/taos/shell.env --controller-url "$controller_url" || exit $?
else
    "$here/write-shell-env.sh" /etc/taos/shell.env || exit $?
fi
rm -rf "$P.new"
mkdir -p /opt/taos
cp -a "$stage$P" "$P.new"
chown -R root:root "$P.new"
rm -rf "$P"
mv "$P.new" "$P"
grep -v "^#" | grep -v "^\./opt/taos/phone/" "$P/MANIFEST" | sed 's|^\.||' | while read -r f; do
    install -D -m "$(stat -c %a "$stage$f")" "$stage$f" "$f"
done
echo "installed $P ($(du -sh "$P" | cut -f1)); rollback: $0 --uninstall"
