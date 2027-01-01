#!/bin/sh
# install-bundle.sh: install, roll back, or remove the self-contained native taOS apps on the phone.
#
#   install-bundle.sh <staging root | bundle.tar.gz> [--controller-url URL]  install (run as root on the handset)
#   install-bundle.sh --rollback                                             restore the previous version from /opt/taos/phone.prev
#   install-bundle.sh --uninstall                                            remove everything this installs
#
# The staging root is what build-bundle.sh produced. Everything lands in /opt/taos/phone plus the
# wrappers, .desktop files and icons under /usr/local listed in /opt/taos/phone/MANIFEST.
# When upgrading over an existing install, the previous version and its outside files are saved in
# /opt/taos/phone.prev so --rollback (or an automatic rollback after a failed install) restores it.
# /etc/taos/shell.env is written on install and left in place on uninstall: taOS's desktop shell
# (taos-shell-session) sources it too, so removing it here would break more than this bundle.
set -eu
R=${TAOS_INSTALL_ROOT:-}
P=$R/opt/taos/phone
NEW=$P.new
PREV=$P.prev
SAVED_USR=.prev-usr

list_outside() {
    grep -v "^\./opt/taos/phone/" "$1" | sed 's|^\.||'
}

restore_from_prev() {
    [ -r "$PREV/MANIFEST" ] || { echo "no previous version at $PREV" >&2; return 1; }
    new_manifest=
    [ -r "$P/MANIFEST" ] && new_manifest=$(cat "$P/MANIFEST")
    rm -rf "$P"
    mv "$PREV" "$P"
    # Remove any outside files that only existed in the newer MANIFEST.
    if [ -n "$new_manifest" ]; then
        printf '%s\n' "$new_manifest" | grep -v "^\./opt/taos/phone/" | sed 's|^\.||' | while read -r f; do
            if ! grep -qFx ".$f" "$P/MANIFEST"; then
                case $f in /usr/local/*) rm -f "$R$f" ;; esac
            fi
        done
    fi
    # Restore every saved outside file from the previous version.
    if [ -d "$P/$SAVED_USR" ]; then
        list_outside "$P/MANIFEST" | while read -r f; do
            if [ -e "$P/$SAVED_USR$f" ]; then
                install -D -m "$(stat -c %a "$P/$SAVED_USR$f")" "$P/$SAVED_USR$f" "$R$f"
            fi
        done
        rm -rf "$P/$SAVED_USR"
    fi
}

if [ "${1:-}" = "--uninstall" ]; then
    [ -r "$P/MANIFEST" ] || { echo "nothing installed ($P/MANIFEST missing)"; exit 0; }
    list_outside "$P/MANIFEST" | while read -r f; do
        case $f in /usr/local/*) rm -f "$R$f" ;; esac
    done
    rm -rf "$P" "$PREV"
    rmdir "$R/opt/taos" 2>/dev/null || true
    echo "removed $P and its wrappers"
    exit 0
fi

if [ "${1:-}" = "--rollback" ]; then
    restore_from_prev || exit 1
    echo "rolled back to $P ($(du -sh "$P" | cut -f1))"
    exit 0
fi

stage=${1:?usage: install-bundle.sh <staging root | bundle.tar.gz> [--controller-url URL] | --rollback | --uninstall}
shift
cleanup_stage=
new_manifest_path=
live_touched=0
had_prev=0
cleanup() {
    rc=$?
    trap '' HUP INT TERM
    if [ "$rc" -ne 0 ] && [ "$live_touched" -eq 1 ]; then
        if [ "$had_prev" -eq 1 ]; then
            echo "install-bundle.sh: install failed, rolling back to previous version" >&2
            restore_from_prev || true
        else
            echo "install-bundle.sh: first install failed, removing partial install" >&2
            if [ -n "$new_manifest_path" ] && [ -r "$new_manifest_path" ]; then
                list_outside "$new_manifest_path" | while read -r f; do
                    case $f in /usr/local/*) rm -f "$R$f" ;; esac
                done
            fi
            rm -rf "$P"
        fi
    fi
    rm -rf "$NEW"
    [ -n "$cleanup_stage" ] && rm -rf "$cleanup_stage" || true
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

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

S=$stage/opt/taos/phone
[ -r "$S/MANIFEST" ] || { echo "no bundle at $S" >&2; exit 1; }
new_manifest_path=$S/MANIFEST

# Validate that every file named in the new MANIFEST exists and is readable BEFORE touching live files.
missing=$(while read -r rel; do
    [ -n "$rel" ] || continue
    f=${rel#.}
    [ -r "$stage$f" ] || echo "$f"
done < "$S/MANIFEST")
if [ -n "$missing" ]; then
    echo "install-bundle.sh: incomplete bundle, missing files:" >&2
    echo "$missing" >&2
    exit 1
fi

# Check free space on the nearest existing parent of $P: need unpacked new bundle + 200 MB headroom.
space_dir="$R/opt/taos"
while [ ! -d "$space_dir" ] && [ "$space_dir" != "/" ] && [ "$space_dir" != "." ]; do
    space_dir=$(dirname "$space_dir")
done
need_kb=$(( $(du -sk "$S" | awk '{print $1}') + 204800 ))
avail_kb=$(df -Pk "$space_dir" | awk 'NR==2 {print $4}')
if [ -n "$avail_kb" ] && [ "$avail_kb" -lt "$need_kb" ]; then
    echo "install-bundle.sh: not enough free space on $space_dir (need ${need_kb} KB, have ${avail_kb} KB)" >&2
    exit 1
fi

# Refuse to overwrite anything under /usr/local that this bundle does not own.
conflicts=$(list_outside "$S/MANIFEST" | while read -r f; do
    if [ -e "$R$f" ] && ! { [ -r "$P/MANIFEST" ] && grep -qFx ".$f" "$P/MANIFEST"; }; then echo "$f"; fi
done)
if [ -n "$conflicts" ]; then
    echo "refusing: these exist and are not ours:" >&2; echo "$conflicts" >&2; exit 1
fi

here=$(dirname "$(readlink -f "$0")")
if [ $controller_url_given -eq 1 ]; then
    "$here/write-shell-env.sh" "$R/etc/taos/shell.env" --controller-url "$controller_url" || exit $?
else
    "$here/write-shell-env.sh" "$R/etc/taos/shell.env" || exit $?
fi

rm -rf "$P.new"
mkdir -p "$R/opt/taos"
cp -a "$S" "$P.new"
if [ "$(id -u)" -eq 0 ]; then
    chown -R root:root "$P.new"
fi

old_manifest=
if [ -r "$P/MANIFEST" ]; then
    had_prev=1
    old_manifest=$(cat "$P/MANIFEST")
    rm -rf "$PREV"
    live_touched=1
    mv "$P" "$PREV"
    # Snapshot outside files belonging to the previous version.
    mkdir -p "$PREV/$SAVED_USR"
    printf '%s\n' "$old_manifest" | grep -v "^\./opt/taos/phone/" | sed 's|^\.||' | while read -r f; do
        if [ -e "$R$f" ]; then
            install -D -m "$(stat -c %a "$R$f")" "$R$f" "$PREV/$SAVED_USR$f"
        fi
    done
else
    live_touched=1
fi

mv "$P.new" "$P"
list_outside "$P/MANIFEST" | while read -r f; do
    install -D -m "$(stat -c %a "$stage$f")" "$stage$f" "$R$f"
done

# Remove outside files that existed in the old MANIFEST but are no longer in the new MANIFEST.
if [ -n "$old_manifest" ]; then
    printf '%s\n' "$old_manifest" | grep -v "^\./opt/taos/phone/" | sed 's|^\.||' | while read -r f; do
        if ! grep -qFx ".$f" "$P/MANIFEST"; then
            case $f in /usr/local/*) rm -f "$R$f" ;; esac
        fi
    done
fi

live_touched=0
echo "installed $P ($(du -sh "$P" | cut -f1)); rollback: $0 --rollback"
