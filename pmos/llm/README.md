# pmos/llm: the opt-in on-device model

Phone agents use the taOS host's models over the network by default. LFM3-1.7B is the one supported
on-device model, for offline use and quick replies, so nothing here is enabled or started by the
installer.

## Install

The installer reads the controller's user from `tinyagentos.service` and refuses with `tinyagentos.service is
not running` without it. The handset's local controller was retired on 2026-12-16, so this procedure does
not work on the handset as it stands.

As root on the handset:

```sh
sudo sh pmos/llm/install-llama-cpp.sh
```

It installs Alpine's `llama-server` (llama.cpp, CPU only), `llama-cpp.service` (port 7835, 3 threads
on cpu4-6, never enabled), `/usr/local/sbin/taos-llm`, a sudoers rule that lets the controller user
start and stop the model and record a licence acceptance, nothing else, the thermal guard (`taos-llm-thermal`: pause at
80 C, resume at 75 C, stop at 88 C) and the idle auto-stop (`taos-llm-idle`), and the model
description `lfm3-1.7b.json` under `/usr/share/taos/models/`. The installer is idempotent.

## Licence first, model on first start

The model file is never bundled or fetched by the installer: its licence (LFM Open License v1.0) is
restrictive. The licence is accepted before first use, then the first start downloads the file named
in `lfm3-1.7b.json` (resumable) and checks its sha256, refusing on a mismatch. This follows the taOS
rule for third-party licences: accept on first use, never bundle.

## Commands (`taos-llm`)

| Command | Who | What |
| --- | --- | --- |
| `taos-llm accept --by NAME` | root | Record that NAME accepted the licence, in `/var/lib/taos/licences/<model id>.json` |
| `taos-llm start` | root | Start the server (refuses with exit 5 until the licence is accepted), wait for `/health` |
| `taos-llm stop` | root | Stop it |
| `taos-llm status` | anyone | One JSON object: running, healthy, model, port, licence_accepted, licence_record |
| `taos-llm ask [--thinking on\|off] [--max-tokens N] [--prompt TEXT]` | anyone | One chat completion; one JSON line out |

Thinking is off by default for `ask`: LFM3 is a reasoning model and otherwise spends a small token
budget on its thinking block and returns an empty answer. `ask` exits 3 when the server is not
running and 4 when the reasoning budget ran out before an answer.

Every action above is a command, so an agent can drive it without a screen; the controller shows the
licence in Settings and calls the same commands.

Tests: `python3 -m pytest pmos/llm/test_llm.py`.
