#!/bin/sh
# write-shell-env.sh: write /etc/taos/shell.env, keeping existing KEY=value lines.
#
#   write-shell-env.sh <file> [--controller-url URL]
#
# Writes the fixed 3-line header, then every existing line matching
# ^[A-Za-z_][A-Za-z0-9_]*= byte for byte and in its order (comments, blank
# lines and anything else are dropped). TAOS_PHONE_CHROME=1 is present exactly
# once: an existing TAOS_PHONE_CHROME line is kept only when it is exactly
# TAOS_PHONE_CHROME=1, otherwise it is replaced in place, and it is appended
# when missing. --controller-url URL sets TAOS_URL=URL (replaced in place or
# appended); the URL is validated and anything else exits 2 without touching
# the file. Without the flag an existing TAOS_URL is kept as is. When no
# TAOS_URL line exists after this, a warning is printed to stderr and the
# exit code is still 0. Atomic: temp file in the same dir as <file>, chmod
# 0644, then mv over <file>; the parent directory is created if missing.
set -eu

nl='
'
file=${1:?usage: write-shell-env.sh <file> [--controller-url URL]}
shift

controller_url=
controller_url_given=0
while [ $# -gt 0 ]; do
    case $1 in
        --controller-url)
            shift
            if [ $# -eq 0 ]; then
                echo "write-shell-env: --controller-url needs a URL" >&2
                exit 2
            fi
            controller_url=$1
            controller_url_given=1
            ;;
        *)
            echo "write-shell-env: unexpected argument: $1" >&2
            exit 2
            ;;
    esac
    shift
done

if [ $controller_url_given -eq 1 ]; then
    case $controller_url in
        *"$nl"*)
            echo "write-shell-env: bad controller URL: $controller_url" >&2
            exit 2
            ;;
    esac
    if ! printf '%s\n' "$controller_url" | grep -Eq '^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?$'; then
        echo "write-shell-env: bad controller URL: $controller_url" >&2
        exit 2
    fi
fi

kept=
pc_seen=0
url_seen=0
if [ -r "$file" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
        case $line in
            [A-Za-z_][A-Za-z0-9_]*=*)
                key=${line%%=*}
                if [ "$key" = "TAOS_PHONE_CHROME" ]; then
                    if [ $pc_seen -eq 1 ]; then
                        continue    # second TAOS_PHONE_CHROME line: drop it
                    fi
                    pc_seen=1
                    if [ "$line" = "TAOS_PHONE_CHROME=1" ]; then
                        kept="${kept}${line}${nl}"
                    else
                        kept="${kept}TAOS_PHONE_CHROME=1${nl}"
                    fi
                elif [ "$key" = "TAOS_URL" ]; then
                    if [ $controller_url_given -eq 1 ]; then
                        if [ $url_seen -eq 0 ]; then
                            kept="${kept}TAOS_URL=${controller_url}${nl}"
                        fi
                    else
                        kept="${kept}${line}${nl}"
                    fi
                    url_seen=1
                else
                    kept="${kept}${line}${nl}"
                fi
                ;;
        esac
    done < "$file"
fi

if [ $pc_seen -eq 0 ]; then
    kept="${kept}TAOS_PHONE_CHROME=1${nl}"
fi
if [ $controller_url_given -eq 1 ] && [ $url_seen -eq 0 ]; then
    kept="${kept}TAOS_URL=${controller_url}${nl}"
fi

if [ $url_seen -eq 0 ] && [ $controller_url_given -eq 0 ]; then
    printf 'write-shell-env: no TAOS_URL yet: the apps have no controller until pairing sets it (or rerun with --controller-url)\n' >&2
fi

dir=$(dirname "$file")
mkdir -p "$dir" || exit 1
tmp=
trap 'rm -f "$tmp"' EXIT
tmp=$(mktemp "$dir/.write-shell-env.XXXXXX") || exit 1
{
    printf '# /etc/taos/shell.env: written by taOSmobile pmos/native-apps/install-bundle.sh.\n'
    printf '# Sourced by the /usr/local/bin/taos-* app wrappers, and by taos-shell-session when the taOS desktop shell is installed.\n'
    printf '# Reinstalling keeps every KEY=value line below; change values, not this header.\n'
    printf '%s' "$kept"
} > "$tmp"
chmod 0644 "$tmp"
mv "$tmp" "$file"
tmp=
trap - EXIT
