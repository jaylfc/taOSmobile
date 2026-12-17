# pmos/lock-feed: lock screen data for the KWin lock

The Plasma Mobile lock screen (the greeter) cannot fetch over http, so `taos-lock-feed` writes what it
shows into local files instead. It polls the taOS controller and the phone's own sysfs, and writes JSON
into `$XDG_RUNTIME_DIR/taos-lock/`, atomically:

| File | Source | Every |
| --- | --- | --- |
| `weather.json` | `/auth/lock-weather` | 15 min |
| `agents.json` (+ `avatars/`) | `/auth/lock-widgets` | 15 s |
| `alerts.json` | `/auth/lock-notifications` | 15 min |
| `stats.json` | `/auth/lock-stats` | 10 s |
| `battery.json`, `torch.json` | sysfs | each pass |

The controller address comes from `TAOS_LOCK_FEED_BASE` and must be plain http on loopback with a
port (`127.0.0.1` or `localhost`, no user, no path); anything else is refused. Redirects are refused.
The output folder must be a real directory owned by the user, with no group or other access.
`--once` writes one pass and exits.

**Nothing to read today (2026-12-16):** the unit's default address is the phone's own controller on
`127.0.0.1:6969`, which was retired, and the loopback-only rule above means it cannot be pointed at the
controller on the network as it stands.

## Install

`systemd/taos-lock-feed.service` is a user unit, so only the binary needs root; run the rest as the
handset's login user:

```sh
sudo install -D -m 0755 pmos/lock-feed/bin/taos-lock-feed /usr/local/bin/taos-lock-feed
install -D -m 0644 pmos/lock-feed/systemd/taos-lock-feed.service \
    ~/.config/systemd/user/taos-lock-feed.service
systemctl --user enable --now taos-lock-feed
```

Tests: `python3 -m pytest pmos/lock-feed/tests/test_lock_feed.py`.
