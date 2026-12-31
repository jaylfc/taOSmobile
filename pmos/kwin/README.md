# pmos/kwin: taos-screen-guard

OLED safety for the Plasma Mobile KWin session: turns the panel off after an
idle/cap window and re-anchors on wake. A panel whose state cannot be read may be lit,
so it is turned off after the cap too, then at most once per cap. See `bin/taos-screen-guard`.

## Change: demo server no longer starts the kiosk

The demo server `pmos/demo/taos-demod.service` previously had `Wants=taos-kiosk.service`,
which meant starting the demo server would also start the kiosk, stopping the native
session. That `Wants=` line has been removed; `After=taos-kiosk.service` remains so
the ordering is preserved but no longer forces the kiosk to start.
A comment `# After= only orders; the demo server must not pull the kiosk in (tsk-e7itif)`
was added to the service file to document this intent.

This is stage 0: phone screen switch, simulator and test machine only. Nothing here
is installed, enabled or started on a phone.

## taos-screen-set: the phone screen setting

`bin/taos-screen-set` is the only writer of `/var/lib/taos/screen`, the file that says which
screen the phone should show. It runs as root and takes exactly one argument: `kiosk`,
`native`, `native-once` or `status`. All four are values that get written; `status` is a
status page, not a question. Anything else, and any count of arguments but one, is refused
with exit 2 and the old file stays as it was.

The word and a newline are written through a temp file in the same folder: fsync the file,
rename it over the target, fsync the folder. The temp file is mode 0644 before the rename,
so the target never shows a partial word. The write loops until every byte is written, so a
short write cannot leave half a word. Two calls at once take a lock file next to the screen
file and run one after the other; the last one wins and no reader ever sees half a file. A
call that cannot take the lock within 5 s exits 1 with one clear line and leaves the old
file untouched. A failing write leaves the old file and removes its temp file, except when
the rename already succeeded and only the folder fsync failed: then the new value IS in
place, stderr says exactly that, the value and caller are still logged, and the exit is 1.
Every call that wrote logs value and caller (SUDO_UID or PKEXEC_UID when set, else the real
uid) with `logger -t taos-screen`; a logger that hangs or cannot run is reported on stderr
but does not un-write the screen.

`TAOS_SCREEN_FILE` changes the path for tests and counts only when the program does not
run as root (euid not 0). As root the path is always `/var/lib/taos/screen`. Nothing here
is installed, enabled or started on a phone: stage 0, simulator and test machine only.

## taos-screen-start: the boot step that reads it and starts one screen

`bin/taos-screen-start` reads `/var/lib/taos/screen` and starts exactly one unit with
`systemctl --no-block start`: `kiosk` is `taos-kiosk.service`, `native` is
`taos-mobile.service`, `status` is `taos-status.service`. A missing, empty, unreadable or
unknown value is the kiosk, with a log line that says which it was. `--no-block` is needed:
a blocking start inside a unit that the boot waits for can hang the boot. A `systemctl
start` that fails (a unit that is not installed) is a fault: it is logged and the exit is 1.
For `native` and `status` the way back is `taos-screen-fallback.service`, which reads the
setting and decides (the kiosk for a trial, the status page for native, or a dark panel when
there is no status page). For `native-once` and `kiosk` the kiosk is started instead, so the
phone is never without a screen; the default for a missing setting changes later, in tsk-hyipxi.

`native-once` calls `taos-screen-set kiosk` FIRST, reads the file back, and only when it
says `kiosk` starts `taos-mobile.service`. When that set fails, or the file still says
`native-once`, or the mobile unit cannot even be asked to start, the kiosk starts instead.
The other order loops when the phone hangs. The step never writes the file itself.

When `taos-kiosk.service` is enabled as well, nothing is started: `graphical.target` starts
the kiosk already, and the units conflict. That is logged and the exit is 1. When systemctl does
not answer whether it is enabled, only the kiosk is started, whatever the setting says.

`systemd/taos-screen.service` is the unit that runs it: a oneshot, `WantedBy=graphical.target`,
that stays active so that it runs once per boot.
This card neither installs nor enables it; the kiosk stays what the phone boots. `TAOS_SCREEN_FILE`
changes the path for tests and counts only when the program does not run as root (euid not 0).

## taos-screen-fallback: the way back that is not always the kiosk

`bin/taos-screen-fallback` reads the screen setting and starts at most one unit with
`systemctl --no-block start`. It is what `OnFailure=` of `taos-mobile.service` and
`taos-mobile-ready.service` now starts, in place of the kiosk, and what a failing `native` or
`status` start asks for. "Native only, no kiosk fallback on phone" (Jay 12-27): trials must still
go back to the kiosk, and the setting tells the two apart, because `taos-screen-start` writes
`kiosk` before it starts native and says `native` only when native is the phone's normal screen.

| setting | what it does |
|---|---|
| `kiosk`, `native-once`, missing, empty, unreadable, unknown | `taos-kiosk.service` |
| `native` or `status`, and `taos-status.service` is installed | `taos-status.service` |
| `native` or `status`, and it is not installed | starts nothing, switches the panel off, logs one line, exit 0 |

Installed means `systemctl show -p LoadState --value taos-status.service` prints `loaded`; no
answer counts as not installed. In both rows without the kiosk it first runs
`systemctl --no-block stop taos-mobile.service` (a session that hangs is stopped today only
because the kiosk starts over it); a stop that fails is logged with its exit code and the run
goes on. It then stops the screen guard under the person's user manager,
`systemctl --user --machine=<uid>@.host stop taos-screen-guard.service`, the uid read from
`User=` of `taos-mobile.service`, not written down twice; when `User=` is missing, unreadable or
not a number it still uses `10000`, but logs one line that says so. The guard is stopped only
when the person's user manager (`user@<uid>.service`) is up: `inactive` or `failed` means no
guard runs and a stop could start one, so the guard stop is skipped with no log line; every other
answer, and no answer, stops the guard. A `--no-block` stop or start only queues a job, so it is
limited to 10 s. If everything hangs up to its limit, the log lines too, a run takes about 111 s;
the unit ends it at 930 s (`TimeoutStartSec=930`, `TimeoutStopSec=300` so an install can finish its undo). It never starts `taos-mobile.service` in a loop and never writes the
setting, with one exception (card tsk-gzy3xj): with the setting `native` AND `trial` = `tried`
with the ID in `installed.id`, before the rows above, the native block stops `taos-mobile.service`
and `taos-mobile-ready.service` and the guard, waits until both are settled, runs
`taos-native-apply --back` (which removes the `trial` first, so this happens once) and, when the
old version is there, starts it ONCE and stays until the ready check says it came up. That start
is not a loop: the trial is removed first, so a second fallback run does the rows above.
When the chosen start fails: log it, exit 1, start nothing else. Both session units may
fail for the same reason, so the fallback may run twice; that does no harm (`StartLimitIntervalSec=0`,
no `RemainAfterExit`).

Dark must be dark (OLED), only in the row without a status page. After the stop it waits until
`taos-mobile.service` is settled (at most 30 s; its own limit is 20 s). Settled means the answer
is exactly `inactive` or `failed`: anything else, including no answer, is not settled, so a hang
is never read as stopped. A session that never settles: the program writes nothing, logs that it
did not stop and the screen may still be lit, repair over ssh or USB, exit 1. Then, only when
none of `taos-mobile`, `taos-kiosk`, `plasma-mobile` and `taos-status` is active or starting:
tells the console on `/dev/tty1` to go dark by itself after a minute (`ESC [ 9 ; 1 ]`, opened
with `O_WRONLY | O_NOCTTY` so the console never becomes the controlling terminal), writes `4` to
`/sys/class/graphics/fb0/blank`, and reads the `dpms` file of every connected real panel (the
same three answers as `panel_state()` in `taos-screen-guard`: `on`, `off` or `None`, writeback
and disconnected ones are not panels), 5 tries 1 s apart. `off`: dark, exit 0. `None` after the
tries (no panel whose dpms can be read): write `4` to `bl_power` too, log `the panel state could
not be read`, exit 1. Still `On`: write `4` to `bl_power` of the backlight, log `the panel could
not be switched off`, exit 1. Every way out logs its line, whether or not a write went through.
The dark row logs around the panel switch: before it, one line that the native session failed, no
status page is installed, repair over ssh or USB (the CI script waits for `no status page is
installed`); after the panel went dark, `the screen is dark`; after a failure, the panel's own
line says why. When systemctl gives no answer for one of the four units, that is not known: the
program logs it, writes nothing, exit 1. When another screen unit is up or starting, the panel is
left alone: one log line that names the unit, exit 0. It never writes `brightness`: that would
stay for the next session. Which of the two ways works on this phone is not known; it is proven in
the forced failure on the real phone (tsk-hyipxi). The `TAOS_SCREEN_FALLBACK_*` overrides change
the paths and the numbers (tries, retry, query, settle) for tests; all of them count only when the
program does not run as root. Every systemctl
question is limited to 5 s, and the unit is killed at 120 s (`TimeoutStartSec=120`), so a
question can never end the unit without a log line.

## taos-screen-boot: which unit the phone starts at boot

`bin/taos-screen-boot on|off|status` moves the boot choice between the two screen units, in the
one order that is safe: at every moment at least one of `taos-screen.service` and
`taos-kiosk.service` stays enabled. `on` makes the screen setting decide what starts at boot: it
enables `taos-screen.service` first, reads it back, and only then disables `taos-kiosk.service`.
`off` is the reverse: it enables `taos-kiosk.service` first, then disables `taos-screen.service`.
`status` prints `on`, `off`, `both` or `none` and changes nothing. `both` counts `enabled-runtime`
as on, and that one is gone after a restart, so `both` with such a kiosk is no promise that the
kiosk comes up.

Every step is read back with the printed word of `is-enabled`, including the disable: only a word
that is not empty and not one of the three on-words is a success. The unit switched to must read
back the exact word `enabled` before the other one is disabled (`enabled-runtime` is gone at the
next boot, `alias` does not say the boot wants the unit), and it is read once more after the sync,
directly before the disable. When systemctl gives no word for
one of the two units, `status` prints one line on stderr and exits 1, and the other error texts
never claim `none` either. Before the disable the program syncs the disk, and once more after the
disable reads back off, so a power cut cannot find only the second change on disk or boot the
kiosk right after a success.

`on` and `off` run as a whole under one exclusive lock of their own, `/run/taos-screen-boot.lock`
(the shape of the lock in `taos-screen-set`: `O_NOFOLLOW`, `O_CLOEXEC`, mode 0600, 5 s limit), so
two runs at once cannot leave no screen enabled. Not got in time: one line on stderr, exit 1, no
systemctl call at all. `status` takes no lock. The lock file is never deleted.
`--uninstall` takes the same lock before it checks the kiosk, so no `on` can switch the kiosk
off while the screen files are being removed; a `--root` prefix without a `run` folder
takes no lock.

When both units are enabled `taos-screen-start` starts nothing and the kiosk comes up, so a power
cut in the middle of a switch is harmless. A failing step stops there and says what is on now; it
does not undo, because both on is the safe state. `on` refuses, and changes nothing, unless the
screen step is really there: the unit file, `taos-screen-start` and `taos-screen-set` exist, the
setting holds exactly one of `kiosk`, `native`, `native-once`, `status`, and the unit that setting
names is loaded. Otherwise the next boot would be dark. `on` also refuses an install that did not
finish: unless `installed.list` is a file and the journal `txn/undo` is absent, the next installer
run would roll the files back without switching the kiosk on again; `off` never refuses, because it
is the way back.

It reads the printed word of `is-enabled`, never its exit code (a `static` unit exits 0 but is not
enabled); the words that count as on are `enabled`, `enabled-runtime` and `alias`. It never passes
`--now`, `start`, `stop`, `restart` or `isolate`: the screen that is running stays. It does not
write the setting; `taos-screen-set` is the only writer. Running it twice is safe and ends the
same. Every systemctl call has a 30 second limit. Not root: exit 1 with one line. `TAOS_ROOT` puts
a folder in front of the paths and counts only when the program does not run as root.

## Install

`taos-screen-guard.service` is a systemd **user** unit (graphical-session.target),
so to use it under Plasma Mobile, install it into the per-user unit dir and enable it with `--user`:

```sh
install -D -m 0644 pmos/kwin/systemd/taos-screen-guard.service \
    ~/.config/systemd/user/taos-screen-guard.service
install -D -m 0755 pmos/kwin/bin/taos-screen-guard \
    /usr/local/bin/taos-screen-guard
systemctl --user daemon-reload
systemctl --user enable taos-screen-guard.service
systemctl --user start taos-screen-guard.service
```

The unit is pulled in by `graphical-session.target` (`WantedBy=graphical-session.target`)
and runs as the session user (no `User=` line).

## Health file

The daemon writes `$XDG_RUNTIME_DIR/taos-screen-guard.health` on every tick, one line
`<pid> <counter> <word>`:

| word | meaning |
|---|---|
| `ok` | the panel is off, or lit within its time |
| `lit` | an off was due and the panel is still on |
| `blind` | no panel state could be read |

The counter moves with every write (one tick can take up to about 55 s when KWin does not
answer). A reader must treat a missing file, a counter that stands still and any word but `ok`
as a fault: "the service is active" does not mean the panel went off. taOS's phone session
(`native/kwin/session/taos-kwin-session`) reads it and ends itself, so the kiosk returns.

## Environment it relies on

The unit inherits the Plasma session environment, which must provide:

* `XDG_RUNTIME_DIR` -- the pidfile and input stamp live under it
* `WAYLAND_DISPLAY` -- the KWin/Wayland display the daemon talks to
* the user D-Bus bus (`busctl --user`) -- lock state via
  `org.freedesktop.ScreenSaver.GetActive`, and `Lock` on an already locked
  phone just before the panel goes off, which makes the taOS lock screen drop half-typed PIN digits
* `graphical-session.target` -- the target that imports the above and starts the unit

It is not a system service: do not put it in `/etc/systemd/system` or enable it with
the system `systemctl`.

## taos-power-key: the power key of the native session

`bin/taos-power-key` owns the power key of the native Plasma Mobile KWin session:
tap toggles the panel, hold for 1.5 s opens the power menu, but only when the
phone is unlocked -- at the lock a hold offers nothing, the phone's owner decided.
A phone that goes dark is locked, at once: the tap that switches the panel off
asks for the lock first, locked or not (taos-screen-guard), waits up to 3 s for
the session to say it is locked, then switches the panel off in any case, and
keeps asking for the lock while it is dark. Before the panel goes on again, when
the session is still not locked, it asks once more and waits up to the same
limit, then lights the panel in any case and logs that it came on unlocked;
--on never unlocks.

It reads KEY_POWER (116) from every input device that reports it, found by
capability in /proc/bus/input/devices, never by a fixed event number; more than
one device may report the key. The decision lives in one class without I/O
(events and a clock go in, actions come out), the I/O around it: the panel
state is the last sysfs sample taken before the press (the same reading as
panel_state() in taos-screen-guard, imported from nowhere), unknown means --on
so nobody is left with a dark phone; a hold, fired while the key is still
down, asks
`busctl --user call org.freedesktop.ScreenSaver /org/freedesktop/ScreenSaver org.freedesktop.ScreenSaver GetActive`
with a 3 s limit and only the exact answer `b false` starts `taos-power-menu show`;
the release after a hold does nothing. While the menu is open the lock state is
asked every 0.5 s: anything but `b false` runs `taos-power-menu hide` and asks
the menu's state, and while
still unlocked `taos-power-menu status` is run (3 s limit) and only a JSON object
whose `"open"` is exactly `false` closes the menu and ends the re-checks, so the
menu opens again after the person closes it; a hide alone never ends them. A shown menu may take a moment to
open, so a `{"open": false}` answer is trusted only once the menu has been seen
open or 10 s have passed since the show, and a menu that opens late is not
closed by an early answer. Key repeat is ignored, a second device's
press during a press starts no second hold, and a device that goes away while
held cancels the press. It never restarts or switches off anything and never
calls systemctl. Python 3 standard library only, runs as the session's user.

A screen guard that hangs is given up after 15 s, and a menu hide after 3 s, so neither ever stops the key; the guard is given that room because it now locks the session before it switches the panel off. The 15 s is written as that sum in taos-power-key: the one lock limit (3 s) plus one kscreen-doctor call (10 s) plus 2 s of slack. One limit covers everything that talks to the session bus in one switch, the first GetActive of --on included, and every call gets at most the time that is left, so a bus that hangs (a busctl that never answers) can never make the panel stay dark past the limit: the switch finishes, the panel goes dark or lit in any case, and the guard keeps asking while it is dark.

The session's account is not in the group `input`. `etc/70-taos-power-key.rules` gives it read access to the phone's own
power key and to no other input device (with `/usr/bin/setfacl`, package `acl`; the installer warns when it is missing); the installer applies it at once when the key's node is there. The user unit
`systemd/taos-power-key.service` comes and goes with `taos-screen-guard.service`. Tested with stand-ins only, not run on
a phone. See `pmos/kwin/tests/test_taos_power_key.py` and `test_taos_power_key_access.py`.

## The polkit rules

Three rules go to `/etc/polkit-1/rules.d` and are taken away again by `--uninstall`. They are JavaScript, run by
polkitd, and tested in node with a stand-in for polkit (`pmos/kwin/tests/test_polkit_rules.py`).

* `50-taos-session.rules` (from `pmos/kiosk/etc`, installed by both installers) lets the taOS service user start the
  three session units without sudo. The `subject.local && subject.active` arm is gone (tsk-f3kbea): an active local
  session of another account no longer gets YES for those units, so starting the kiosk from Plasma's icon asks for the
  password. That is accepted. The taos service user keeps what the kiosk needs.
* `40-taos-status.rules` refuses every power action (reboot, power-off, suspend, hibernate, halt, and their
  -multiple-sessions and -ignore-inhibit variants), the four set-reboot-* actions (set-reboot-parameter,
  set-reboot-to-firmware-setup, set-reboot-to-boot-loader-menu, set-reboot-to-boot-loader-entry) and every
  unit-management action (manage-units, manage-unit-files, reload-daemon) for the status page's account,
  `taos-status`. It is display-only: it shows the phone's state, it does not change it. Root and every other
  account are not handled here. `inhibit-block-sleep` is not handled: it is an inhibit action, not a power one.
* `60-taos-session-lock.rules` refuses the same actions for the phone's own session while it is LOCKED, and lets
  the default stand after the PIN. It asks logind through `polkit.spawn` for the session's LockedHint
  (`loginctl show-session <id> -p LockedHint --value`, full path, session id checked against `^[A-Za-z0-9]+$` first).
  Only the exact answer `no` lets the default stand; `yes`, an empty answer or an error
  mean NO. A process the launcher starts through `systemd-run --user --scope` lives under `user@UID.service`, not in the
  login session, so polkit gives it an empty `subject.session`; the rule then asks logind for the account's OWN seat0
  session (`loginctl show-user <name> -p Sessions --value`, then `show-session <id> -p Seat -p LockedHint` per id,
  parsed by key) and uses its LockedHint. It is the seat0 session that decides, NOT the Display
  session. A tty ssh login can no longer be the Display session, because `taos-mobile.service`
  opens its login as type wayland and logind ranks a graphical session above a tty one; another
  graphical session (an ssh login that also sets `XDG_SESSION_TYPE=wayland`) can be, and on a tie
  logind keeps the older one, so the seat0 rule stays needed: the Display session's `no` must never
  unlock a locked phone. The default stands only when
  at least one session is on seat0 AND every seat0 session says `no`; no seat0 session, an error, an odd id, a missing
  or doubled key, or more than 16 ids all mean NO. A process in an ssh login keeps the system's default, which asks
  for the password; the rule closes the phone's own screen. It fires ONLY for the phone's session account, the one
  `taos-mobile.service` runs as; the repo file holds the
  placeholder `USER_NAME` and `install-native-session.sh` substitutes the real account name, checked by
  `valid_polkit_name` (first character a-z or `_`, every character a-z, 0-9, `_` or `-`, at most 32, under
  `LC_ALL=C`; refused before anything changes when it does not match), so an installed file that still
  holds the placeholder is impossible. Root, the kiosk's service account `taos` and every other account are not handled
  here, so the kiosk keeps switching the phone off. Measured on the phone (KWin and kscreenlocker 6.7.5): `yes` while
  locked, `no` within 11 s of the unlock, `yes` again at the next lock. Open: the first seconds of a session, before the
  lock is drawn. Known limit: a program that already runs in that session can change its own LockedHint. This closes
  the glass, not a hostile program. The phone does not sleep by itself today (the mobile profile leaves `taos-power`
  out, `sleep_ac` and `sleep_battery` default to 0), so `suspend` while locked is never exercised by the phone; when it
  gets a sleep timer, `suspend` while locked must be allowed for the session first, since it opens nothing and saves the
  battery, while restart, power off, halt and the set-reboot actions stay refused.

The real polkitd is the second proof, in the CI session-start job (`pmos/kwin/tests/systemd_session_start.sh`, part 6):
with the phone session up, `pkcheck` for a process of that session is refused for reboot, power-off and suspend while
the session's LockedHint is yes and is not refused when it is no, a control takes the lock rule away and the answer is
then not the refusal, the status rule refuses reboot and manage-units for a process of `taos-status` (the part makes
that system account and starts a sleep as it; its control takes the status rule away and reads the answer for reboot,
which is then not the refusal), and the two empty-session cases are proven too: a process started with
`systemd-run --user --scope` as the session's account (confirmed outside the session, `GetSessionByPID` fails for it)
is not refused when the seat0 session is unlocked and is refused when it is locked, and with a second seatless login
of the same account open first (hint no) and the seat0 session locked (hint yes), reboot is refused, so the seat0
session decides and not the seatless one. `pkcheck` only asks, it never runs a power action. The job runs on a
throwaway machine;
there is no silent skip: a missing polkitd or pkcheck is installed, and still missing is a failure. The process is named
to pkcheck as `pid,start-time,uid` (the bare pid is racy), the hint is read back after every set and a wrong read-back
fails, and the exit codes (0 authorized, 1 refused, 2/3 needs authentication) are printed; 126 and 127 are errors and
fail the run. What part 6 puts on the machine (the two rule files, the `taos-status` account) is removed at the end and
on failure.

# pmos/kwin: the native session (`taos-mobile.service`)

The native taOS shell on KWin, as a system unit for the phone's own account. It is never enabled: the phone boots into
the kiosk, and `taos-session-mode native` starts this by hand (`taos-session-mode kiosk` goes back).

* **The way back:** any failure of the unit starts `taos-screen-fallback.service` (`OnFailure=`, `Restart=no`), which
  reads the screen setting and decides. The kiosk comes back for a trial (`native-once`, `kiosk`) and for a missing or
  unknown setting. For `native` it starts the status page when one is installed, and when there is none it starts
  nothing, switches the panel dark and logs that the screen stays dark. It stops the hung session and the screen guard
  first, in both rows without the kiosk. After the start, `taos-kwin-session` (taOS) watches the panel, the screen guard
  and KWin, and ends as a failure when one of them is stuck.
* **`taos-mobile-pin-check`** runs first, as root. It refuses an account with no PIN or a locked password, refuses when
  `/etc/pam.d/kde` (which takes the PIN) has no login rule, and refuses
  unless `/etc/pam.d/kde-fingerprint` and `kde-smartcard` (in `etc/pam.d/`) hold only `auth required pam_deny.so`.
  Never delete those two files: without them PAM falls back to another service.
* **`taos-mobile-ready`** gives the session 30 s to have its Wayland socket, KWin on the session bus and the lock on.
  KWin can open its socket and then never draw, so the socket alone is not enough. It runs in its own unit,
  `taos-mobile-ready.service`, which every start of the session requires. Not ready in time starts the kiosk. It is not an
  `ExecStartPost=` of the session: systemd runs that at the same moment as the session, and it could take the login on tty1.

`tests/systemd_session_start.sh` starts these units on a real systemd (CI does it on every pull request, never run it on
a phone or a desktop).

## Installing it beside the kiosk

```sh
sudo pmos/kwin/install-native-session.sh --bundle <dir> [--user <name>]
sudo pmos/kwin/install-native-session.sh --uninstall
```

Run it on the phone from a checkout that has `pmos/kwin` and `pmos/kiosk`. It refuses anything that is not
postmarketOS on aarch64, and refuses unless exactly one of `taos-kiosk.service` and `taos-screen.service` is
enabled: both would start two screens, none would leave the phone without one, and it names what it found. It never
enables or starts a unit (`daemon-reload` only), and exits non-zero if `taos-mobile.service` ends up enabled.

The bundle is made by the `Phone shell bundle` CI job (`build-shell-bundle.sh`, from the taOS commit in
`shell-bundle.ref`): unpack its `taos-shell-bundle-aarch64.tar.gz` as root. Plain files only (copy with `cp -L`), no links:

```
MANIFEST            sha256sum lines for every other file in the bundle, paths relative to it
bin/                taos-shell-session (script), taos-bar, taos-launcher, taos-power-menu, taos-session (required),
                    taos-overview and the rest
bin/qt.conf         optional, not linked
lib/                the bundle's own Qt and LayerShellQt libraries
plugins/            platforms/libqwayland.so and wayland-shell-integration/liblayer-shell.so (required), others
wallpapers/         the wallpapers in the phone's size and their list, optional
qml/                optional
kwin/               the taOS native/kwin source tree, with its install.sh
```

Every ELF must be aarch64. The session unsets `LD_LIBRARY_PATH` and `QT_PLUGIN_PATH`, so the binaries must find their
Qt by themselves from `/opt/taos/shell` (RUNPATH `$ORIGIN/../lib`, and `bin/qt.conf` or a matching built-in prefix).
The installer does not check that they load.

| What | Where |
|---|---|
| `bin/`, `lib/`, `plugins/`, `qml/`, `MANIFEST` | `/opt/taos/shell` (the old one stays in `shell.previous`) |
| `kwin/`, through its `install.sh` | `/opt/taos/kwin` |
| a link for each program in `bin/` (the session finds them by name), except `taos-session` | `/usr/local/bin` |
| `taos-mobile-pin-check`, `taos-mobile-ready`, `taos-screen-guard`, `taos-session-mode` | `/usr/local/bin` |
| `taos-screen-set`, `taos-screen-boot`, `taos-screen-start`, `taos-screen-fallback` | `/usr/local/bin` |
| `taos-mobile.service` and `taos-mobile-ready.service`, `taos-screen-guard.service` (user unit), `taos-screen.service`, `taos-screen-fallback.service` | `/etc/systemd/system`, `/etc/systemd/user` |
| `logind-taos-phone.conf` (the drop-in), the `ctrl-alt-del.target` mask | `/etc/systemd/logind.conf.d/50-taos-phone.conf`, `/etc/systemd/system` |
| the two `kde-*` PAM files, the polkit rules (`50-taos-session`, `40-taos-status`, `60-taos-session-lock`) | `/etc/pam.d`, `/etc/polkit-1/rules.d` |

* Files written and backups made are listed in `/var/lib/taos-native-session/installed.list`; `--uninstall` removes
  those and puts the originals back, including every shared file (PAM, polkit, `taos-session-mode`, the screen guard
  and its unit). A file added later by hand is left alone by uninstall; one added inside `/opt/taos/shell` moves to
  `shell.previous` at the next install and is dropped by the one after. `--uninstall` refuses, and changes nothing,
  while that list is present and `taos-kiosk.service` is not enabled, because removing the screen step would leave
  the phone without a screen; enable the kiosk first.
* A run that fails is undone. One that was killed or lost power is undone by the next run, install or uninstall. If
  something cannot be put back, it says what, keeps the saved originals in `/var/lib/taos-native-session/txn`, and the
  next run tries again. An interrupted uninstall is finished the same way.
* Only one install or uninstall runs at a time, and neither runs while `taos-mobile.service` is up.
* A copy of `org.taos.mobileshell` in the account's `~/.local/share/plasma/shells` would win over `/opt`: it is moved to
  `/var/lib/taos-native-session/moved/`.
* Plasma Mobile is what the kiosk falls back to, and it does not start when its settings name a package that is not there.
  So if `[Shell] ShellPackage=` in the account's `~/.config/plasmashellrc` names `org.taos.mobileshell`, that one key is taken
  out before the package is moved, and Plasma Mobile uses its own shell. `--uninstall` puts the key back once the package is
  back; anything else written to that file since then stays. A settings file that is a link is refused.
* It warns, and carries on, when the PIN check fails or `~/.config/taos/sway.d/20-display.conf` saves a scale of 1.
* The power keys of the phone are left to the session, and a stopped session leaves nothing of its
  processes behind. The installer puts a drop-in,
  `etc/logind-taos-phone.conf`, at `/etc/systemd/logind.conf.d/50-taos-phone.conf`: a drop-in is merged with the
  image's own `/usr/lib/systemd/logind.conf`, so it names `HandlePowerKey=ignore` and `HandlePowerKeyLongPress=ignore`
  and hides nothing. It also names `KillUserProcesses=yes`, so logind ends what the stopped session left running
  (shell parts, apps): `PAMName=login` moves the session into its own scope, so `KillMode=` of the unit does not reach
  KWin's children, and on the phone this setting is on today only as a built-in default, nothing of ours says so. It
  also ends things somebody left running after an ssh logout. The person's user manager
  (`taos-screen-guard`, `taos-power-key`) is not in that scope: those units go on for as long as any login of the
  account exists, for example a repair over ssh. It never writes a whole `/etc/systemd/logind.conf`: a file of that name in `/etc` hides the
  image's setting completely, and systemd's built-in default then switches the phone off on a short press (the note in
  `pmos/kiosk/etc/sway-kiosk.conf` records a config that did just that). It also masks `ctrl-alt-del.target` with a link
  to `/dev/null`, recorded like every other file, so `--uninstall` brings back exactly what was there. logind is never
  restarted, reloaded or killed, because that can end the running session: the drop-in counts from the next boot, and the
  installer says so. The mask counts at once, from the installer's own `daemon-reload`. Stage 0:
  nothing here is installed, enabled or started on a phone; it is tested against a fake root only.
* The account must have uid 10000, the one `taos-mobile.service` runs as.
* A running user manager of the account is told to reload its units. A `taos-screen-guard.service` in the account's
  `~/.config/systemd/user` would win over the installed one: the same unit stays, a different one is moved to
  `/var/lib/taos-native-session/moved/` and comes back with `--uninstall`.
* The installer also installs the screen step's files (`taos-screen-set`, `taos-screen-start`, `taos-screen.service`)
  so `--uninstall` takes them away again. It makes `/var/lib/taos` (root, mode 755) when the folder is missing, and
  writes the default screen setting `kiosk` through the installed `taos-screen-set`, only when no setting exists. A
  pre-existing `/var/lib/taos` that is a link, owned by another account, or writable by group or others is refused
  and nothing is changed, because another account could swap the setting. The setting and its lock file are journaled
  with the rest, so `--uninstall` removes them; a setting that pre-existed is left alone.

## Updating

A new version is put aside while the session runs and installed at the next start, so an update no longer needs the
session to be down. Everything lives under `/var/lib/taos-native-session` (`$STATE`), one copy per version:

| folder | what it is |
|---|---|
| `next` | the version waiting for the next start (`--stage` puts it here) |
| `applying` | the version being installed right now (the boot step moves `next` here) |
| `current` | the version that is installed |
| `previous` | the one before `current`, the way back |
| `refused` | a version that did not work |
| `next.partial`, `incoming` | an unfinished copy, or one a plain install is using |

Each copy is a folder with this layout, because the installer reads `$HERE/../kiosk`:

```
kwin/      the pmos/kwin folder without tests, __pycache__ and *.pyc
kiosk/bin/taos-session-mode and kiosk/etc/50-taos-session.rules   exactly what the installer reads outside kwin/
bundle/    the bundle
SUMS       sha256sum lines for every file of the copy except SUMS itself, paths sorted with LC_ALL=C
```

The id of a copy is the sha256 of its `SUMS` file. `$STATE/installed.id` holds the id of the version that is
installed; it is written inside the transaction with the files, so it changes and goes back together with them. A
folder counts as installed when its id equals `installed.id`, never because of an exit code.

```sh
sudo pmos/kwin/install-native-session.sh --stage --bundle <dir>   # put a version aside, the session may run
sudo pmos/kwin/install-native-session.sh --recover                # finish a run that was killed or lost power
```

`--stage` is allowed while the session runs; it touches nothing outside `$STATE` and reloads or starts nothing. It
refuses when nothing is installed, when a bundle fails its checks, when there is not twice the version's size free
plus 100 MB, or when an unfinished run left a journal. A plain install (`--bundle`) leaves its own copy too, and
installs from the copy, never from the source folder. `--recover` finishes or undoes an unfinished run, then rotates;
it refuses while the session runs. Only one run goes at a time; a held lock ends every mode with exit 75, so a
caller can tell "busy" from "bad".

Until a signature check exists, only root puts a version aside, by hand: there is no trust check on what is staged,
so anyone who can write `$STATE` could stage anything. `--uninstall` removes all these folders, `trial` and
`installed.id`.

## What happens at the start (card tsk-gzy3xj)

`taos-screen.service` runs `taos-screen-start`, which runs `taos-native-apply` at the start, after the
kiosk-enabled question and only when the answer is no; a version put aside with `--stage` is installed
there, without the session down. `taos-screen-start` holds the installer's lock and writes the trial
`tried <ID>` before the session starts (apply itself never starts or stops a unit). When the run ends
with the journal `txn/undo` there, native is not
started: the fallback unit is started instead (or the kiosk for `native-once`). A hanging or crashing
apply is logged in one line and a screen starts anyway.

A person who switches the phone off in the first half minute after an update gets the old version back at
the next start: the new version never came up, so `taos-native-apply` refuses `current` into `refused` and
installs `previous` again. It cannot be told from a freeze, and the same happens to a phone that was
switched off or ran empty DURING the install: `--recover` finishes or undoes the unfinished run first.
`--stage` puts a version aside again, while the session runs. Files that only the newer version brought
stay after going back (they are in `installed.list`; `--uninstall` removes them). A changed logind
setting counts one start later, because the session that reads it is the one that was just replaced.
