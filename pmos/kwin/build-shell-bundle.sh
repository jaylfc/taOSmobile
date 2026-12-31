#!/bin/sh
# build-shell-bundle.sh <taOS checkout> <out dir>: build the native shell for the phone and pack the bundle that
# install-native-session.sh takes. Run as root INSIDE an aarch64 Alpine edge container (.github/workflows/shell-bundle.yml).
#
# The phone's Qt and Mesa are older than the ones this is built with, so the bundle carries every library it needs,
# musl's loader included. The programs name that loader (/opt/taos/shell/lib) and find their libraries by RUNPATH, so
# they run without a wrapper and nothing leaks into the apps they start.
set -eu
src=$(cd "${1:?usage: build-shell-bundle.sh <taOS checkout> <out dir>}" && pwd)
out=${2:?usage: build-shell-bundle.sh <taOS checkout> <out dir>}
P=/opt/taos/shell
LD=ld-musl-aarch64.so.1
b=${BUILD_DIR:-/tmp/build-shell}
programs="taos-bar taos-launcher taos-search taos-power-menu"
[ "$(uname -m)" = aarch64 ] || { echo "build this on aarch64" >&2; exit 1; }
[ ! -e "$out" ] || { echo "$out exists" >&2; exit 1; }

# No screensaver: it links libOpenGL, which Alpine does not have (tsk-ox5fyf).
cmake -S "$src/native/shell" -B "$b" -G Ninja -DCMAKE_BUILD_TYPE=Release -DTAOS_CARGO_TARGET_DIR="$b/cargo" -DTAOS_BUILD_SCENE=OFF
cmake --build "$b" --parallel "$(nproc)" --target $programs

# taos-session (tsk-4rdqny) lives in native/qt/tools and is not in the shell tree, so it is built from native/qt
# in the same container against the same Qt and the SAME cargo target dir (the Rust FFI is built once, shared).
# Its libtaosqt.so.0 is found through the program's build RUNPATH by the loop below, like every other library.
cmake -S "$src/native/qt" -B "$b-qt" -G Ninja -DCMAKE_BUILD_TYPE=Release -DTAOS_CARGO_TARGET_DIR="$b/cargo"
cmake --build "$b-qt" --parallel "$(nproc)" --target taos-session

mkdir -p "$out/bin" "$out/lib" "$out/plugins" "$out/qml"
for a in $programs taos-session; do
    f=$(find "$b" "$b-qt" -type f -name "$a" -perm -u+x | head -1)
    [ -n "$f" ] || { echo "missing binary: $a" >&2; exit 1; }
    install -m755 "$f" "$out/bin/$a"
    strip "$out/bin/$a"
done
install -m755 "$src/native/shell/taos-shell-session" "$out/bin/taos-shell-session"
printf '[Paths]\nPrefix=..\nPlugins=plugins\nQmlImports=qml\nLibraries=lib\n' >"$out/bin/qt.conf"

# Only what the bar and the home screen use: QtQuick with Shapes and Effects, on Wayland.
q=/usr/lib/qt6
for d in platforms imageformats iconengines tls wayland-shell-integration wayland-graphics-integration-client; do
    [ ! -d "$q/plugins/$d" ] || cp -rL "$q/plugins/$d" "$out/plugins/$d"
done
cp -rL "$q/qml/QtQml" "$q/qml/QtQuick" "$out/qml/"
rm -rf "$out/qml/QtQuick/Controls" "$out/qml/QtQuick/Dialogs" "$out/qml/QtQuick/VirtualKeyboard" "$out/qml/QtQuick/Pdf"

# Every library those need, and the EGL parts Qt opens by name.
cp -L "/lib/$LD" "$out/lib/$LD"
for l in /usr/lib/libEGL.so.1 /usr/lib/libGLESv2.so.2 /usr/lib/libwayland-egl.so.1 /usr/lib/libwayland-cursor.so.0; do
    cp -L "$l" "$out/lib/"
done
elves() { find "$out" -type f | while read -r e; do [ "$(od -An -tx1 -N4 "$e" | tr -d ' ')" != 7f454c46 ] || echo "$e"; done; }
elves >/tmp/elves
while read -r e; do ldd "$e" 2>/dev/null | awk '/=> \// { print $3 }'; done </tmp/elves | sort -u | while read -r l; do
    case $l in */ld-musl-*|*/libc.musl-*) continue ;; esac
    [ -e "$out/lib/${l##*/}" ] || cp -L "$l" "$out/lib/"
done
elves | while read -r e; do
    case $e in "$out/lib/$LD") continue ;; esac
    r='$ORIGIN'
    d=$(dirname "$e")
    [ "$d" = "$out/lib" ] || r="\$ORIGIN/$(realpath --relative-to="$d" "$out/lib")"
    patchelf --set-rpath "$r" "$e"
done
for a in $programs taos-session; do patchelf --set-interpreter "$P/lib/$LD" "$out/bin/$a"; done

# The home page lies over the wallpaper. Only the phone's size: taos-wallpaper takes the nearest size its list has, so the
# list holds nothing else. The phone has no /usr/share/taos, so the program looks in the shell's own folder.
wp=$src/distro/packages/taos-wallpapers/usr
mkdir -p "$out/wallpapers"
sed 's/"\(dark\|light\)": {[^}]*"1080x2400": "\([^"]*\)"[^}]*}/"\1": {"1080x2400": "\2"}/g' "$wp/share/taos/wallpapers/index.json" >"$out/wallpapers/index.json"
(cd "$wp/share/taos/wallpapers" && find . -type f -name '*-1080x2400.jpg') | while read -r f; do
    mkdir -p "$out/wallpapers/$(dirname "$f")"
    cp "$wp/share/taos/wallpapers/$f" "$out/wallpapers/$f"
done
# The list and the folder must say the same, and nothing but the phone's size: also catches a list in another layout and a failed copy.
[ -z "$(grep -oE '"[0-9]+x[0-9]+"' "$out/wallpapers/index.json" | grep -vx '"1080x2400"')" ] || { echo "wallpapers: the list names another size than the phone's" >&2; exit 1; }
grep -oE '"1080x2400": *"[^"]*"' "$out/wallpapers/index.json" | sed 's/.*: *"//; s/"$//' | sort -u >/tmp/wp-named
(cd "$out/wallpapers" && find . -type f ! -name index.json | sed 's|^\./||' | sort) >/tmp/wp-files
[ -s /tmp/wp-named ] && cmp -s /tmp/wp-named /tmp/wp-files || { echo "wallpapers: the list and the pictures differ" >&2; exit 1; }
sed "s|^dir=.*|dir=\${TAOS_WALLPAPER_DIR:-$P/wallpapers}|" "$wp/bin/taos-wallpaper" >"$out/bin/taos-wallpaper"
chmod 755 "$out/bin/taos-wallpaper"
for v in dark light; do
    f=$(TAOS_WALLPAPER_DIR="$out/wallpapers" sh "$out/bin/taos-wallpaper" path --variant $v --size 3840x2160)
    [ -s "$f" ] || { echo "wallpapers: no $v picture" >&2; exit 1; }
done

cp -rL "$src/native/kwin" "$out/kwin"
git -C "$src" -c safe.directory='*' rev-parse HEAD >"$out/VERSION"
chmod -R u+w,go-w "$out"
(cd "$out" && find . -type f ! -name MANIFEST | sort | xargs sha256sum >MANIFEST)

# Proof that it stands alone: with the bundle in its place, every library of every part comes from inside it.
[ ! -e "$P" ] || { echo "$P exists, cannot check the bundle" >&2; exit 1; }
mkdir -p "$P"
cp -a "$out/bin" "$out/lib" "$out/plugins" "$out/qml" "$P/"
find "$P" -type f | while read -r e; do
    case $e in "$P/lib/$LD") continue ;; esac
    [ "$(od -An -tx1 -N4 "$e" | tr -d ' ')" = 7f454c46 ] || continue
    "$P/lib/$LD" --list "$e" 2>&1 | grep -vE "=> $P/|^[[:space:]]*($P/lib/)?$LD|libc\.musl" | sed "s|^|$e: |"
done >/tmp/outside
rm -rf "$P"
[ ! -s /tmp/outside ] || { echo "not inside the bundle:" >&2; head -20 /tmp/outside >&2; exit 1; }
echo "bundle: $(du -sh "$out" | cut -f1), $(wc -l <"$out/MANIFEST") files, taOS $(cat "$out/VERSION")"
