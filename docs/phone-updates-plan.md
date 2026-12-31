# Updates on the phone: plan

Status: plan, nothing of it is built. The base is built: a version can be put aside while the phone is in use, is
installed at the next start, and goes back by itself when it does not come up (`pmos/kwin/README.md`, `--stage` and
`taos-native-apply`).

## What the person sees

1. Once a day, and when Settings > Software update is opened, the phone looks for a new version. A new one shows in
   Settings with what is new, and gives one notification once the phone has a place for those (U5).
2. A tap on Update downloads it, checks its signature and puts it aside. The phone stays usable.
3. "Ready. It is installed at the next start." with **Restart now**. Without a tap it waits for the next start.
4. The start shows "Installing an update, do not switch off". Then the new version is there.
5. If it does not come up, the old version is there again, and Settings says so. That version is not offered again.
6. **Go back** in Settings puts the version before this one aside in the same way; it is there after the next start.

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

## What must be true first

1. **`main` of this repo is protected.** Today it is not, and has no ruleset either (looked 2026-12-31). The signature says
   "pushed to `main` and built by this workflow", nothing more: whoever can push to `main` would get root on the phone
   after one tap. Needed: pull request and green checks required, also for administrators, no force push. This is a setting
   of the repository and Jay's decision. Its limit: all our seats use the same GitHub account, so it stops a mistake and a
   direct push, not somebody who has that account.
2. **Native is the normal screen (step F).** `taos-native-apply` runs only when the kiosk is not the enabled screen. Until
   then an update would be put aside and never installed, so the program refuses and says why.

## What is signed: the whole version

The archive holds a complete copy as `--stage` keeps it: `kwin/` (installer, guard, power key, lock rules,
`taos-native-apply`, this updater), `kiosk/` (the two files the installer reads) and `bundle/` (the shell). The installer
copies the folder it lies in, so staging with the installed installer would renew the shell only, never the rest. The order:

1. The installed updater checks the signature, the size and the sha256. **Up to here no byte of the new version runs.**
2. It unpacks into a new folder of root's own: plain files and folders only, no links, no path outside.
3. It runs the new version's own `kwin/install-native-session.sh --stage`. From here the new version's code runs as root.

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
- The number is a file in the archive, so a kept copy knows its own. A version made by hand has the number 0 and says
  "installed by hand" in Settings: every signed version is newer than it, also one built from older sources.
- Only a push that touches what goes into the archive makes a version (a paths filter): a change to a document or to the
  kiosk does not. When the files are the same as the installed ones except for the number, nothing is published.
- Origin, paths and tools are fixed in the installed program. No argument and no environment variable changes them.
- The checker that judges a version is the one already installed, up to the signature, size and sha256.

An update by hand as root (`--stage`, `--bundle`) stays possible and has no signature check. That is the way for tests.

**cosign on the phone.** It is not installed there, and `apk add` is ruled out for now. The bundle carries cosign's own
static arm64 build of the 2.x line (the desktop's `verify.py` was written for 2.5.0; 3.x only after a test of its own),
pinned by sha256 in this repo, root's own at `/usr/lib/taos/update/cosign`. It lies beside `bin`, `lib`, `plugins` and
`qml`, not in them: the build gives every program there our loader and checks its libraries, which a static one cannot
pass. Price: about 130 MB on disk for each kept version (the phone has 101 GB free) and a larger download.

## Who may start it

- `pkexec taos-desktop-update install <commit>` and `back`, the same two actions as on the desktop.
- No password for the phone's own account, but only while its session is unlocked. The desktop's rule does not fit: it
  asks for the group `sudo`, and the phone's account is in `wheel`.
- The question to the lock and the YES stand in ONE function of `60-taos-session-lock.rules`. That file answers only NO or
  nothing today. A YES in another file that is read earlier would win before the lock is asked. An unclear answer is a no.
  Tests: refused at the lock with the YES in place, and allowed when unlocked, as the control.
- `<commit>` must be the one the signed manifest names at that moment.
- The daily look runs as the phone's account and has no rights to change anything.

A program that already runs in his session can start the update as he can. It then gets the newest signed version and
nothing else.

## Refusals, each with a sentence in Settings

No network. A connection that is marked as metered (he can tap "Download anyway"). Less than 30 % battery without a
charger. Too little space (`--stage` asks for twice the size plus 100 MB). Another install is running (exit 75). No
signature, a wrong one, or one for something else. The kiosk is still the enabled screen. A version that already went back
on this phone: the updater writes the build numbers that went back into its own list, because the folder `refused` holds
only the last one and knows it by its files, not by its number.

A cut download leaves nothing that could be installed: it is written under another name and thrown away.

If the update server serves an old manifest for ever, nothing is installed, but the phone would not know. Settings
therefore shows when the newest version was built, and "up to date" is never said when the look failed.

**Go back** stages the copy `previous` with its own installer. The rule about the higher number does not count for it: it
was installed on this phone before. The version he left stays visible in Settings, but gives no notification.

## Steps

| | Where | What | Proof |
|---|---|---|---|
| U1 | taOS `native` | repository, branch, workflow and address of the updater become fields of `Config`; the desktop's values stay the default | all updater tests unchanged and green; a phone `Config` refuses the desktop's real manifest and the desktop refuses the phone's |
| U2 | taOSmobile | on a push to `main` CI builds the archive, writes the manifest, attests it and publishes `phone-latest` and `phone-<commit>`. Attesting and publishing are a job of their own, the only one with those permissions, and it never runs for a pull request; only a merge commit is attested; the sources of the GPL and LGPL parts lie beside the bundle, or nothing is published | the job itself checks the published files with the pinned cosign; one changed byte in the manifest is refused |
| U3 | taOSmobile | the phone's part: check, download, verify, stage, back, status; polkit; cosign and trusted root in the archive; the installer puts them in place and takes them away | every refusal above has a test that is red without its check; nothing outside `$STATE` changes before the next start |
| U4 | taOS `native` | Settings page: "ready, restart now", "went back", metered, battery; hides what the phone does not have | tests at 540 and 393 wide, pictures |
| U5 | taOSmobile | the daily look (a user timer, only with a network) and one notification for each new version. The phone's session starts no notification service today, so the notification waits for the pull-down menu; the look and Settings do not | a second look at the same version is silent; a phone that is off for days looks once |
| U6 | taOSmobile | the nine apps (`/opt/taos/phone`) are built by the same CI and named in the same manifest, so shell and apps change together and go back together | a version whose apps do not match is refused; the way back restores both |

U1 can start at once. U2 can be built at once and is switched on when `main` is protected. U3 needs both, U4 and U5 need
U3. U6 needs U2 and changes the installer.

**Until U6 the apps are not updated by this.** Settings itself is one of these apps, so U4 reaches the phone with one more
install of the apps by hand.

## On the real phone, with Jay there, after step F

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
4. `alpine:edge` is not pinned, so two builds of the same source differ. Is a pinned image digest plus a list of the package
   versions in the archive enough to know what a version was made of?
