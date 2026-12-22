# pmos/kwin: taos-screen-guard

OLED safety for the Plasma Mobile KWin session: turns the panel off after an
idle/cap window and re-anchors on wake. A panel whose state cannot be read may be lit,
so it is turned off after the cap too, then at most once per cap. See `bin/taos-screen-guard`.

## Install

`taos-screen-guard.service` is a systemd **user** unit (graphical-session.target),
so install it into the per-user unit dir and enable it with `--user`:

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
