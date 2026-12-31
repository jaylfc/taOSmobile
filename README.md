# taOSmobile

Turning a Nothing Phone (1) into a dedicated [taOS](https://github.com/jaylfc/taOS)
device: a postmarketOS phone whose apps and agents follow the active taOS
controller on the network.

## Where things stand

**The current port is postmarketOS** (`pmos/`, from 2026-09-15). This is the
state last measured on the handset on 2026-12-16:

- **No local controller.** The taOS controller that used to run on the phone
  (`:6969`) was retired on 2026-12-16, its units disabled. Every app on the
  phone follows the active controller on the network (the Pi), through one
  address in `/etc/taos/shell.env`. That retirement and the kiosk's new address
  were applied on the handset by hand; no installer in this repo does it yet.
- **The full-screen surface** is still the sway kiosk: Chromium showing taOS
  (`pmos/kiosk/etc/sway-kiosk.conf`, `pmos/kiosk/bin/`), now pointed at the
  controller on the network. Double-tap to wake is handled below the page and
  stays local (`pmos/kiosk/bin/taos-kiosk-dt2w`). The power-hold menu and the
  volume keys post to the controller on `127.0.0.1`
  (`pmos/kiosk/bin/taos-kiosk-power-hold`, `pmos/kiosk/bin/taos-kiosk-volume`),
  so with no controller on the phone they do not reach the page today.
  Because the controller is not on the phone, there is no lock screen at the
  moment.
- **Native taOS apps** (Messages, Decisions, Projects, Agents, Notifications,
  Dashboard, Settings, Store, taOStask) are installed at `/opt/taos/phone` as a
  self-contained runtime (`pmos/native-apps/`, see its README).
- **The taOS node agent** is staged at `/opt/taos/node` but not paired, and its
  units are disabled (`pmos/node/`, see its README).
- Local speech: Parakeet-TDT v3 speech-to-text and Piper `en_GB-cori-medium`
  text-to-speech (`pmos/voice/`, attributions in `pmos/voice/NOTICE-STT.md` and
  `pmos/voice/NOTICE-TTS.md`).
- An opt-in on-device model, LFM3-1.7B, that is never bundled: its licence is
  accepted before first use and the file is fetched on the first start
  (`pmos/llm/`, see its README).
- Cameras (`pmos/camera/`), audio (`docs/pmos-audio-bringup.md`), a BLE check
  for pairing the taOS Orb (`pmos/ble/`), and the per-person taOS mesh instance
  installer (`pmos/mesh/`, not yet run on the handset; see `pmos/mesh/README.md`).
- GPS (added 2026-10-09, not yet installed on the handset): `pmos/kiosk/bin/taos-locationd`
  keeps the modem's GNSS on (it works with no SIM) and publishes the latest fix to
  `/run/taos-location/location.json` for the controller's `GET /api/system/location`
  (unit `pmos/kiosk/systemd/taos-locationd.service`, installer
  `pmos/kiosk/install-locationd.sh`, tests `pmos/kiosk/test_taos_locationd.py`).
- Quick OS switching (`pmos/dualboot/`, plan in `docs/dual-boot-plan.md`): taOS
  kexecs into a guest OS from a loop image on its own root, and a reboot comes
  back. Measured 2026-10-30: Omarchy Mobile's stock desktop on the panel with
  wifi, GPU and the touchscreen.

### Planned

- The phone sets itself up and joins the cluster when you sign in on it, with
  no password typed on the phone. Until then the node agent stays unpaired.
- A kernel and Plasma upgrade for the handset (it runs kernel 7.2.2 and Qt
  6.11.1, well behind edge).
- An installer for the controller retirement and the kiosk address above, so a
  reflash does not lose them.

**History:** Ubuntu Touch ran the controller natively but could not give a web
shell an exclusive full screen (`docs/android-kiosk-scope.md`). The Droidian port
came next (`docs/droidian-port-plan.md`, `docs/flash-procedure.md`), and was
superseded by postmarketOS on 2026-09-15.

## Layout

```
bridge/     Rust hardware bridge (SMS/dial/battery over D-Bus), scaffold only
kiosk/      Ubuntu Touch and Droidian era kiosk surface (history)
droidian/   Droidian port: kernel packaging (debian/, config fragments, CI)
pmos/       postmarketOS port, one folder per area (below)
scripts/    Device introspection and deployment helpers
            check-device-presence.sh: is the phone on USB, and in what state?
            Run it on the Linux USB host; exits 0/2/3/4/5, never guesses.
            a2a-post.py: post to the A2A bus and read the message BACK.
            Use this instead of curl for anything substantive: the bus secret
            scanner MANGLES rather than rejects, silently and with no signal to
            the sender, so a 200 is not evidence the bus holds what you sent.
            Exits 0 verified / 1 mangled / 2 could-not-verify; "not found" is 2,
            never 0.
            phone-checkpoint.sh: reflashable backup of the pmOS install
            (userdata + active boot slot), taken over ssh from the build host,
            lz4 on the phone, raw bytes counted and hashed on the host. See
            docs/pmos-checkpoint-images.md; restore needs a fresh go-ahead.
docs/       Specs, scopes, and the record of what was tried
```

`pmos/`, by folder:

```
apps/              taos-app-launch: start an app as a window above the nav bar
ble/               orb-gatt-check.py: BLE check for pairing the taOS Orb
browser/           install-firefox.sh
camera/            taos-camerad: camera daemon and capture page
demo/              taos-demod: demo daemon (port 6972) and a fake device
dualboot/          quick OS switching into guest OSes (taos-switch-os)
framelog/          taos-framelog: per-frame screen timing log (see its README)
gunyah/            probe of the firmware hypervisor for VMs (see its README)
host/              USB host side: udev rule and NetworkManager profile
incus/             incus id map and network, with its firewall rules
kernel/            kernel patches and config (see its README)
kernel-cmdline.d/  boot cmdline fragment for plymouth
kiosk/             sway kiosk session, power, screen, presence and GPS daemons
kwin/              taos-screen-guard for the Plasma Mobile KWin session
llm/               opt-in on-device model (see its README)
lock-feed/         lock screen data feed for the KWin lock (see its README)
mesh/              per-person taOS mesh instance installer
native-apps/       self-contained runtime for the native taOS apps
nftables/          taOS firewall rules and installer
node/              taOS node agent staging, short of pairing
packages/          the package key, its installer, and pmbootstrap in a container
shell/             taos-shelld: app windows and switcher previews
systemd/           units for the model, speech daemons and power
ucm2/              ALSA UCM profile for the speakers
udev/              backlight rule: screen off gates touch
usb-signaller/     Alpine usb-signaller package with one patch (see its README)
voice/             speech-to-text and text-to-speech daemons
```

## Documentation gate

Every change that adds or removes a script, a systemd unit, an adaptation file
or a doc has to touch the doc that covers it. This is enforced mechanically
rather than by intention:

```
python3 scripts/check_doc_gate.py invariants          # Layer A
python3 scripts/check_doc_gate.py diff-gate --staged  # Layer B, pre-commit
bash scripts/install-git-hooks.sh                     # wire it to pre-commit
```

- **Layer A0 (liveness)** -- refuses to let the gate pass by measuring nothing.
  Config that names a tree, a doc or a rule target this repo does not have is
  an error, not coverage: the token regex would match nothing and Layer A would
  be green forever. A gate that cannot fail is worse than no gate, because it
  gets reported as protection. It also asserts the reverse direction: every
  `.md` in the repo must be named in `referenced_paths_scan` or declared in
  `unscanned_paths`, because Layer A's coverage is a hand-maintained list and
  without this it shrank silently every time someone added a doc and forgot.
- **Layer A (invariants)** -- every `scripts/`, `docs/`, `droidian/`, `kiosk/`, `pmos/`
  or `bridge/` path named in the doc set must exist on disk. This is what
  catches a procedure doc still pointing at a renamed script.
- **Layer B (diff-gate)** -- path→doc rules. A rule fires only on a *structural*
  change (a file added or deleted, never a plain edit), because a noisy gate
  gets switched off. Satisfy it by editing one of the docs the rule names, or
  by explaining yourself in a `Docs-Reviewed: <why>` commit trailer.

Rules live in `docs/doc-gate.toml` and are data -- cover a new area by adding a
`[[rules]]` entry, not by editing the script. CI
(`.github/workflows/doc-gate.yml`) is authoritative on push and PR, so
`git commit --no-verify` skips the hook but not the gate.

## Changelog

Every PR that changes something a user or operator can see adds an entry under
[Unreleased] in [CHANGELOG.md](CHANGELOG.md).

## Upstream issues filed

Found while bringing taOS up on the device:

- [taOS#2080](https://github.com/jaylfc/taOS/issues/2080) -- installed package
  cannot serve the SPA; `static/` is not shipped as package data.
- [taOS#2081](https://github.com/jaylfc/taOS/issues/2081) -- login is impossible
  once a session cookie exists: a server-rendered form cannot send
  `X-CSRF-Token`.
- [taOS#2082](https://github.com/jaylfc/taOS/issues/2082) -- SPA renders blank in
  system webviews; the bundle calls `Object.hasOwn`/`structuredClone`
  (Chromium 93/98).

## Hardware notes

Findings from the device are in `docs/device-notes.md` -- including that
`/home/phablet` ships world-writable and root-owned, which makes sshd's
`StrictModes` silently reject every key.

Audio bring-up under postmarketOS is in `docs/pmos-audio-bringup.md`. Most of it
is already solved upstream in an open draft PR against the same kernel fork this
device runs; the speakers need two properties per amp (`sound-name-prefix` and
`sound-channel`), testable by editing the dtb on `/boot` and rebooting rather
than by flashing anything. The microphone is genuinely open. There is no
headphone jack -- Bluetooth audio already works.

Reflashable checkpoint images of the phone (what `fastboot flash userdata`
actually covers, how to take one, how to restore) are in
`docs/pmos-checkpoint-images.md`.

The plan for pairing the taOSusb board (a Pi Zero 2W agent) over Bluetooth into
the Cluster app, with Bluetooth kept as its fallback link, is
`docs/taosusb-pairing-plan.md`.

The plan for taOS Mirror, which shows and drives the handset from the MacBook over
Tailscale with the phone's own panel dark, is `docs/remote-mirror-plan.md`.

What was found about running iOS as an app through an emulator (parked 2026-10-25) is in
`docs/ios-emulation-findings.md`.

The plan for dual booting taOS and Omarchy Mobile, one OS per A/B boot slot
sharing userdata, is `docs/dual-boot-plan.md`.

The plan for updates of the native shell and apps, signed by our CI and started with a
tap in Settings, is `docs/phone-updates-plan.md`.

How the phone tells the controller its screen and power state for presence beats
(two files under the runtime dir) is `docs/presence-source.md`.

## Licence

taOSmobile is licensed under the GNU Affero General Public License v3.0 or later
(`AGPL-3.0-or-later`); see `LICENSE`. The Linux kernel patches and config diffs under
`pmos/kernel/` are derivative of the kernel and stay under its `GPL-2.0-only` licence.
