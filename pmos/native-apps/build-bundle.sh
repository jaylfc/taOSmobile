#!/bin/sh
# build-bundle.sh: pack the native taOS apps, built in an Alpine edge aarch64 build root, into a
# SELF-CONTAINED runtime for the phone: /opt/taos/phone.
#
#   build-bundle.sh <src dir with build-* trees> <staging root>     (run INSIDE the build root)
#
# Why self-contained (bus 11355-11357, 12-16): the build root has Qt 6.12.1 and Mesa 26.3, the
# handset has Qt 6.11.1 and Mesa 26.2 and is 867 packages behind (kernel included), and a 6.12
# binary fails on the phone's libraries ("symbol not found"). Upgrading the phone needs a cable
# sitting and Jay's word. So the bundle carries its whole library closure INCLUDING musl's own
# loader, Qt's plugins and QML modules, and Mesa, and the wrappers start each app through the
# bundled loader with --library-path. Nothing from the system Qt or Mesa can be loaded, and no
# exported LD_LIBRARY_PATH leaks into child processes.
#
# Layout under <staging root>:
#   opt/taos/phone/lib/       ld-musl-aarch64.so.1 + every shared library the apps, plugins,
#                             QML modules and Mesa need; dri/ and gbm/ for Mesa; qt.conf
#   opt/taos/phone/plugins/   Qt plugins     opt/taos/phone/qml/   Qt QML modules
#   opt/taos/phone/apps/bin/  the app binaries (RUNPATH removed)
#   usr/local/bin/taos-*      wrappers       usr/local/share/applications/  .desktop files
#   usr/local/share/icons/    icons          opt/taos/phone/MANIFEST        what went in
set -eu
src=${1:?usage: build-bundle.sh <src> <stage>}
stage=${2:?usage: build-bundle.sh <src> <stage>}
here=$(dirname "$(readlink -f "$0")")
P=/opt/taos/phone
T=$stage$P
apps="taos-messages taos-decisions taos-projects taos-agents taos-notifications taos-dashboard taos-settings taos-store taos-task"

rm -rf "$stage"
mkdir -p "$T/lib" "$T/apps/bin" "$stage/usr/local/bin" "$stage/usr/local/share/applications"

# 1. the binaries
for a in $apps; do
    f=$(find "$src"/build-apps "$src"/build-apps-activity "$src"/build-apps-settings -type f -name "$a" -perm -u+x | head -1)
    [ -n "$f" ] || { echo "missing binary: $a" >&2; exit 1; }
    install -m755 "$f" "$T/apps/bin/$a"
    patchelf --remove-rpath "$T/apps/bin/$a"
done

# 1b. our own shared library (built once per tree from the same source; the apps tree's copy)
taosqt=$(find "$src/build-apps" -type f -name 'libtaosqt.so.*' | head -1)
[ -n "$taosqt" ] || { echo "missing libtaosqt" >&2; exit 1; }
cp -L "$taosqt" "$T/lib/libtaosqt.so.0"
patchelf --remove-rpath "$T/lib/libtaosqt.so.0"

# 2. Qt plugins and QML modules, Mesa drivers (whole trees: only Qt and Mesa are installed in the root)
cp -a /usr/lib/qt6/plugins "$T/plugins"
cp -a /usr/lib/qt6/qml "$T/qml"
[ -d /usr/lib/dri ] && cp -aL /usr/lib/dri "$T/lib/dri"
[ -d /usr/lib/gbm ] && cp -aL /usr/lib/gbm "$T/lib/gbm"

# 3. the library closure: everything ldd resolves for every ELF in the bundle, plus the EGL/GLES
#    entry points and libgallium, which Qt and Mesa dlopen rather than link.
list=$(mktemp)
find "$T" -type f \( -name '*.so*' -o -perm -u+x \) > "$list.elf"
for extra in /usr/lib/libEGL.so.1 /usr/lib/libGLESv2.so.2 /usr/lib/libgbm.so.1 /usr/lib/libwayland-egl.so.1 \
             /usr/lib/libgallium-*.so /usr/lib/libwayland-client.so.0 /usr/lib/libwayland-cursor.so.0; do
    [ -e "$extra" ] && echo "$extra" >> "$list.elf"
done
while read -r elf; do
    [ "$(head -c4 "$elf" | tail -c3)" = "ELF" ] || continue
    echo "$elf" | grep -q "^/usr/lib/" && echo "$elf" >> "$list"
    LD_LIBRARY_PATH="$T/lib" ldd "$elf" 2>/dev/null | awk '/=> \// {print $3}' >> "$list"
done < "$list.elf"
sort -u "$list" | while read -r lib; do
    case $lib in */ld-musl-*|/lib/libc.musl-*|"$T"/*) continue ;; esac
    cp -L "$lib" "$T/lib/$(basename "$lib")"
done
cp -L /lib/ld-musl-aarch64.so.1 "$T/lib/ld-musl-aarch64.so.1"
rm -f "$list" "$list.elf"

# 3b. every ELF in the bundle must resolve entirely inside it
missing=$(find "$T" -type f \( -name '*.so*' -o -perm -u+x \) | while read -r e; do
    [ "$(head -c4 "$e" | tail -c3)" = "ELF" ] || continue
    LD_LIBRARY_PATH="$T/lib" ldd "$e" 2>&1 | grep -E "not found|Error loading" | sed "s|^|$e: |"
done)
[ -z "$missing" ] || { echo "UNRESOLVED:"; echo "$missing" | head -20; exit 1; }

# 4. qt.conf: started through the loader, Qt's applicationDirPath is $P/lib, so qt.conf lives
#    there (and beside the binaries for safety). Without it Qt falls back to its compiled-in
#    /usr/lib/qt6 prefix, which on the phone is the SYSTEM Qt 6.11.
for d in "$T/lib" "$T/apps/bin"; do
    printf '[Paths]\nPrefix=%s\nPlugins=plugins\nQmlImports=qml\nLibraries=lib\n' "$P" > "$d/qt.conf"
done

# 5. wrappers: clean environment, bundled loader, no exported library path
for a in $apps; do
    cat > "$stage/usr/local/bin/$a" <<EOF
#!/bin/sh
# taOS phone app wrapper (taOSmobile pmos/native-apps/build-bundle.sh). Self-contained runtime: $P.
ENV_FILE=\${TAOS_SHELL_ENV_FILE:-/etc/taos/shell.env}
if [ -r "\$ENV_FILE" ]; then set -a; . "\$ENV_FILE"; set +a; fi
# Plasma Mobile exports its own Qt theme, style (startplasmamobile: QT_QPA_PLATFORMTHEME=KDE,
# QT_QUICK_CONTROLS_STYLE=org.kde.breeze) and paths; any of them would make the bundled
# Qt 6.12 load the system's Qt 6.11 plugins and fail.
unset QT_QPA_PLATFORMTHEME QT_STYLE_OVERRIDE QT_QUICK_CONTROLS_STYLE QT_PLUGIN_PATH QML_IMPORT_PATH QML2_IMPORT_PATH \\
      QT_QPA_PLATFORM_PLUGIN_PATH LD_LIBRARY_PATH LD_PRELOAD QT_WAYLAND_SHELL_INTEGRATION
export QT_PLUGIN_PATH=$P/plugins QML_IMPORT_PATH=$P/qml QML2_IMPORT_PATH=$P/qml \\
       LIBGL_DRIVERS_PATH=$P/lib/dri GBM_BACKENDS_PATH=$P/lib/gbm
exec $P/lib/ld-musl-aarch64.so.1 --library-path $P/lib $P/apps/bin/$a "\$@"
EOF
    chmod 755 "$stage/usr/local/bin/$a"
done

# 6. desktop files and icons from the source tree (the same ones install-apps.sh installs)
for a in $apps; do
    install -m644 "$src/native/apps/desktop/my.taos.${a#taos-}.desktop" "$stage/usr/local/share/applications/"
done
if [ -d "$src/native/apps/icons" ]; then
    mkdir -p "$stage/usr/local/share/icons/hicolor/scalable/apps"
    find "$src/native/apps/icons" -name 'my.taos.*.svg' -exec install -m644 {} "$stage/usr/local/share/icons/hicolor/scalable/apps/" \;
fi

# 7. manifest
sh "$here/write-version.sh" "$src" "$T/VERSION"
( cd "$stage" && find . -type f | sort ) > "$T/MANIFEST"
if command -v apk >/dev/null 2>&1; then
    pkg_versions=$(apk info -v 'qt6-*' 'mesa*' 2>/dev/null | sort || true)
    if [ -n "$pkg_versions" ]; then
        echo "=== Qt and Mesa apk versions ==="
        printf '%s\n' "$pkg_versions"
        {
            printf '# apk_versions_begin\n'
            printf '%s\n' "$pkg_versions" | sed 's/^/# apk /'
            printf '# apk_versions_end\n'
        } >> "$T/MANIFEST"
    fi
fi
echo "bundle: $(du -sh "$T" | cut -f1) in $T, $(grep -cv '^#' "$T/MANIFEST") files"
