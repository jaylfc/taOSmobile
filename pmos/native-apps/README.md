# Native taOS apps on the phone

The native Qt apps from taOS (`native/` on the `native` branch): Messages, Decisions, Projects, Agents,
Notifications, Dashboard, Settings, Store and taOStask. They run on the handset against the ACTIVE controller
(Jay 12-16: all apps follow it through one lookup; on the phone that is the Pi, set in `/etc/taos/shell.env`).

## Why a self-contained runtime

The apps need Qt 6.12. The handset runs Qt 6.11.1, Mesa 26.2 and kernel 7.2.2, and is hundreds of packages
behind edge, kernel included. A binary built against 6.12 fails on the phone's own libraries
(`Error relocating ...: symbol not found`). Upgrading the phone is its own sitting. So the bundle carries
everything: musl's loader, Qt 6.12 with its plugins and QML modules, Mesa 26.3, and their whole library
closure. Each wrapper starts its app through the bundled loader with `--library-path`, clears the Qt
variables Plasma Mobile exports, and pins Qt and Mesa to the bundle. `qt.conf` sits in `lib/` because,
started through the loader, Qt's application directory is the loader's.

Measured on the handset 12-16 (live Wayland, kiosk sway session): `taos-projects` created an OpenGL ES 3.2
context on freedreno (Adreno 7c+ Gen 3, Mesa 26.3.2 from the bundle), `/proc/<pid>/maps` held no library
outside `/opt/taos/phone` (only fonts and zoneinfo), and the sign-in form rendered on the glass.

## Build, install, roll back

1. A build root on the handset: an Alpine edge aarch64 chroot at `/home/jay/n1/root` (the live system's
   packages are never touched), with the taOS `native` sources in `root/src`, built the way
   `.github/workflows/native.yml` builds them (`native/qt`, `native/apps`, `native/apps/activity`,
   `native/apps/settings`). When the sources are not a git checkout, the build root records the
   native source revision in `/src/NATIVE_REV`, which `write-version.sh` reads. It needs `native`
   with taOS PR #4854 (musl include fix).
2. `build-bundle.sh /src /stage` inside the build root: packs `/stage/opt/taos/phone` plus the wrappers,
   `.desktop` files and icons under `/stage/usr/local`, and fails if any ELF in it resolves outside it.
3. `install-bundle.sh <build root>/stage` as root on the handset.
4. Rollback, one command: `install-bundle.sh --uninstall`. It removes `/opt/taos/phone` and exactly the
   `/usr/local` files listed in its `MANIFEST`, nothing else.

`install-bundle.sh` also writes `/etc/taos/shell.env` on the handset. It holds `KEY=value` lines that
the `/usr/local/bin/taos-*` app wrappers source (and taos-shell-session sources too when the taOS
desktop shell is installed), under a fixed comment header written by `install-bundle.sh`. Reinstalling
keeps every existing value line byte for byte; pass `--controller-url https://controller.example:6969`
to set or replace `TAOS_URL`. `--uninstall` deliberately does not remove `/etc/taos/shell.env`.

The file `/opt/taos/phone/VERSION` inside the installed bundle records what it was built from: the taOS
native source SHA and the Qt and Mesa versions it was packaged against, one `key=value` per line. Read it
on the handset without a screen, over ssh: `cat /opt/taos/phone/VERSION`.
The SHA is the source checkout's HEAD when the bundle was packaged; it is not checked against the build
trees, so rebuild before packaging after the checkout moves.

The build root's `/proc`, `/sys` and `/dev` are rbind-mounted. Before deleting it, run
`mount --make-rslave` on each, then `umount -R`, and confirm with `findmnt` that nothing is left.
