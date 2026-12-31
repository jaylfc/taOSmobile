# Updates on the phone: plan

Status: plan, nothing of it is built. The base is built: a version can be put aside while the phone is in use, is
installed at the next start, and goes back by itself when it does not come up (`pmos/kwin/README.md`, `--stage` and
`taos-native-apply`).

## What the person sees

1. Once a day, and when Settings > Software update is opened, the phone looks for a new version. A new one gives one
   notification and shows in Settings with what is new.
2. A tap on Update downloads it, checks its signature and puts it aside. The phone stays usable.
3. "Ready. It is installed at the next start." with **Restart now**. Without a tap it waits for the next start.
4. The start shows "Installing an update, do not switch off". Then the new version is there.
5. If it does not come up, the old version is there again, and Settings says so. That version is not offered again.

Nothing is downloaded or installed without the tap. Only the look for a new version is automatic.

**Not part of it:** the kernel, KWin and the other postmarketOS packages. KWin stays 6.7.5 until tsk-myouur is solved. An
update never runs `apk` and never writes a partition.

## One updater, not two

taOS has a finished updater for the desktop (`native/update` on the `native` branch). The phone uses its parts that decide
what may be installed, and has its own part that installs.

| Part | On the phone |
|---|---|
| `manifest.py`, `verify.py`, `fetch.py` (what is offered, is it ours, download) | the same files, with the phone's own origin (U1) |
| `check.py`, `status.py` (the answers Settings reads) | the same answers, plus "ready" and "went back" |
| `apply.py`, `switch.py`, `restart.py`, `trial.py`, ... | not used: `--stage`, `taos-native-apply` and `taos-screen-fallback` do this |
| Settings > Software update | the same page, calling the same program path |

## What may be installed

Only a build our CI attested, by the rule the desktop has:

- `update-manifest.json` with a GitHub build attestation of `jaylfc/taOSmobile`, `.github/workflows/shell-bundle.yml` at
  `refs/heads/main`, trigger `push`. No signing key is stored anywhere.
- Checked by cosign against a `trusted_root.json` that lies on the phone. Predicate type and subject are read by
  `verify.py` itself.
- The archive has the size and sha256 that the manifest names. Everything is checked before it is unpacked, and
  `--stage` checks every file again.
- The build number is higher than the installed one. The number is the workflow's run number, so this workflow file is
  never renamed: a new file would start at 1 and no phone would update again.
- Origin, paths and tools are fixed in the installed program. No argument and no environment variable changes them.
- The checker that judges a version is the one already installed, never the one inside the new version.

An update by hand as root (`--stage`, `--bundle`) stays possible and has no signature check. That is the way for tests.

**cosign on the phone.** It is not installed there, and `apk add` is ruled out for now. The bundle carries cosign's own
static arm64 build, pinned by sha256 in this repo, root's own at `/usr/lib/taos/update/cosign`. Price: about 130 MB on
disk for each kept version (the phone has 101 GB free) and a larger download.

## Who may start it

- `pkexec taos-desktop-update install <commit>` and `back`, the same two actions as on the desktop.
- No password for the phone's own account, but only while its session is unlocked. The two actions join
  `60-taos-session-lock.rules`: at the lock they are refused, as restart and power off are. An unclear answer is a no.
- `<commit>` must be the one the signed manifest names at that moment.
- The daily look runs as the phone's account and has no rights to change anything.

A program that already runs in his session can start the update as he can. It then gets the newest signed version and
nothing else.

## Refusals, each with a sentence in Settings

No network. A connection that is marked as metered (he can tap "Download anyway"). Less than 30 % battery without a
charger. Too little space (`--stage` asks for twice the size plus 100 MB). Another install is running (exit 75). No
signature, a wrong one, or one for something else. A version that already went back on this phone.

A cut download leaves nothing that could be installed: it is written under another name and thrown away.

If the update server serves an old manifest for ever, nothing is installed, but the phone would not know. Settings
therefore shows when the newest version was built, and "up to date" is never said when the look failed.

## Steps

| | Where | What | Proof |
|---|---|---|---|
| U1 | taOS `native` | repository, branch, workflow and address of the updater become fields of `Config`; the desktop's values stay the default | all updater tests unchanged and green; a phone `Config` refuses the desktop's real manifest and the desktop refuses the phone's |
| U2 | taOSmobile | on a push to `main` CI builds the bundle, writes the manifest, attests it and publishes `phone-latest` and `phone-<commit>`; only a merge commit is attested; the sources of the GPL and LGPL parts lie beside the bundle, or nothing is published | the job itself checks the published files with the pinned cosign; one changed byte in the manifest is refused |
| U3 | taOSmobile | the phone's part: check, download, verify, stage, back, status; polkit; cosign and trusted root in the bundle; the installer puts them in place and takes them away | every refusal above has a test that is red without its check; nothing outside `$STATE` changes before the next start |
| U4 | taOS `native` | Settings page: "ready, restart now", "went back", metered, battery; hides what the phone does not have | tests at 540 and 393 wide, pictures |
| U5 | taOSmobile | the daily look (a user timer, only with a network) and one notification for each new version | a second look at the same version is silent; a phone that is off for days looks once |
| U6 | taOSmobile | the nine apps (`/opt/taos/phone`) are built by the same CI and named in the same manifest, so shell and apps change together and go back together | a version whose apps do not match is refused; the way back restores both |

U1 and U2 can start at once. U3 needs both, U4 and U5 need U3. U6 needs U2 and changes the installer.

**Until U6 the apps are not updated by this.** Settings itself is one of these apps, so U4 reaches the phone with one more
install of the apps by hand.

## On the real phone, with Jay there

1. One last install by hand. It brings U3 and leaves the first kept copy; the version that is on the phone now was
   installed before kept copies existed, so there is no way back to it yet.
2. A second version by hand, so that there is a way back.
3. A real update: tap, restart, new version there.
4. A version broken on purpose, put aside by hand, because CI must never sign a broken one: the old one comes back.
5. The update tapped at the lock and with 20 % battery: refused.
6. Power cut while installing: the next start finishes or undoes it.

Only after 3, 4 and 6 may Jay be told that updates work.

## Open, for taOS-dev

1. U1 changes the updater of every desktop. Is a `Config` field right, or a second constant set beside the first?
2. Must one signed version always name shell and apps together (U6 before anyone uses it), or is shell first enough?
3. The published bundle carries Qt, Mesa and musl from Alpine: is the desktop's way of adding the sources enough here?
