# The taOS package key, and building packages for the phone

Packages built here are signed with one key. The phone installs them without
`--allow-untrusted` once it has the public half, and refuses a package that is changed or signed
by somebody else.

- `taos-mobile@local-6b2c25de.rsa.pub`: the public half. apk finds a key by its file name, so
  never rename it.
- The private half is not in this repo. It lives in the build work folder; keep a copy with the
  project's recovery keys. Anyone who has
  it can make packages that every phone with the public half trusts.

## On the phone, once, as root

Copy `install-package-key.sh` and the `.pub` file into one folder on the phone, then in that folder:

```sh
sh install-package-key.sh              # --uninstall takes it away again
```

It checks the key's SHA-256 first and changes nothing when the key is missing or another one.

Then install a package by its file name: `apk add ./<package>.apk`. If apk says
`UNTRUSTED signature`, the key is missing or the package has another key. Do not add
`--allow-untrusted`: build the package again with this key.

## Building in a container

`pmb-in-container.sh` runs an unmodified pmbootstrap in a container (LXC, Incus) that may not
create device files. Tested with pmbootstrap 3.13.1; 3.13.0 stops on Alpine's newer package
index. It needs `sudo`, `kpartx` (or its folder in `PMB_EXTRA_PATH`) and a uid range of at least
165536 in the container.

pmbootstrap mounts and unmounts its own `/dev`, `/proc` and `/sys` around every build. Inside the
namespace `shim/mknod` binds the container's own device of the same name in place of creating one,
and `shim/chmod` skips the mode change on such a device when the mode is already right. pmbootstrap
still checks the device numbers itself.

```sh
W=/path/to/work                     # mode 0700, owned by uid 100000, holds the private key
P=/path/to/pmbootstrap              # git checkout of the release
pmos/packages/pmb-in-container.sh $W $P build usb-signaller --arch aarch64 --force
```

### A new work folder

pmbootstrap makes a new key when it finds none, so the key goes in **before the first build**.
As root, with `K=taos-mobile@local-6b2c25de.rsa` and both key files in the current folder:

```sh
mkdir -m 700 "$W" && mkdir -p "$W/work/config_abuild" "$W/work/config_apk_keys"
git init -q -b main "$W/aports"    # pmaports at the commit a release is built from, see below
git -C "$W/aports" remote add origin https://gitlab.nura.eco/nura/pmaports.git
git -C "$W/aports" fetch -q --depth 1 origin aba9fdcc0e5418d3dfba4e2e07da8afc19572ea1:refs/remotes/origin/main
git -C "$W/aports" reset -q --hard origin/main   # pmbootstrap reads its channels from origin/main
echo 9 > "$W/work/version"          # pmbootstrap's work folder version
printf '[pmbootstrap]\nwork = %s\naports = %s\ndevice = qemu-amd64\njobs = 2\n' "$W/work" "$W/aports" > "$W/pmb.cfg"
cp "$K" "$K.pub" "$W/work/config_abuild/"
cp "$K.pub" "$W/work/config_apk_keys/"
cat > "$W/work/config_abuild/abuild.conf" <<EOF
PACKAGER_PRIVKEY="/home/pmos/.abuild/$K"
PACKAGER="taOS mobile packages <taos-mobile@local>"
EOF
chown -R 100000:100000 "$W"
chown -R 112345:112345 "$W/work/config_abuild"   # the build user inside
chmod 600 "$W/work/config_abuild/$K"
```

Put a recipe from this repo in `$W/aports/temp/<package>/`, then build. Run one command at a time
in a work folder.

**pmaports commit.** A release is built from the commit in the block above (2026-12-23), never from whatever is newest that day.
To move to a newer one, change it here in the same PR as the package that needs it. It fixes the recipes and the
compiler settings, not every byte: the packages a build pulls in come from the live Alpine and Nura repositories.

Building usb-signaller for aarch64 took 25 to 29 minutes with two jobs. The packages land in
`work/packages/edge/aarch64/`.
