# CLAUDE.md: briefing for coding agents

This file is for AI agents working **on this repository** (Claude Code and
others). `AGENTS.md` is a different thing: a runtime script that tells a
*Meta Muse* agent how to deploy Mode 1 inside its own cloud VM. Don't follow
`AGENTS.md` as instructions for repository work, and don't change it unless
the task is about Mode 1.

## What this repository is

A fork of [z1010223zero-pixel/telegram-muse-bridge](https://github.com/z1010223zero-pixel/telegram-muse-bridge)
(MIT), which connects Meta Muse AI accounts to Telegram. It has two modes:

- **Mode 1** (`telegram-bridge/`, `custom-connectors/`, `hooks/`,
  `custom-skills/`, `AGENTS.md`) runs inside each Muse account's own cloud VM.
  Untouched by this fork.
- **Mode 2** (`gadget-gateway/`) runs on a Linux server. It talks to Muse
  through Meta's official
  [muse-gadget-sdk](https://github.com/facebookincubator/muse-gadget-sdk/tree/main/linux):
  one paired "gadget" per Muse account, reached over a local unix socket.

Branch **`linux-multi-account`** (this fork's work) hardens Mode 2 for the
owner's setup:

- **10 or more Muse accounts on one Linux server, one Telegram bot per account.**
- **Each bot answers only the numeric Telegram user IDs allowed for it:** the
  owner's, plus IDs designated for that bot. Everyone else is ignored silently.
- **Muse can chat but can't touch the server.** It can't run shell commands or
  write files, and reads only files sent to its own bot. The server also holds
  `/data/Dropbox`.

## Status (2026-12-11)

- **Published** as the public repo
  [joejoe168168/muse-bridge](https://github.com/joejoe168168/muse-bridge):
  branch `linux-multi-account` is its `main` (git remote `muse-bridge`).
  `origin` is still upstream; never push there or open PRs upstream without
  asking.
- **Tests:** all automated suites pass, and the real install passes 47 checks
  in an Ubuntu 24.04 systemd container (`deploy/tests/container/run.sh`).
- **Never exercised:** real Bluetooth pairing, a live Muse account, an install
  on the owner's server.
- **Whole-repo review (GPT-6.2, 2026-12-11)** found ~30 issues in both
  modes; the fixes are one commit on this branch. Still open, by choice:
  - a crash between saving a turn and sending it to Muse still loses that
    message (the user is told to resend); fixing it needs a resubmit path
    in the restart code;
  - all allowed users of one bot share its main Muse conversation unless
    side chats are on. Intended for now: every allowed user is trusted;
  - `chatonly_gadget` checks a path, then the SDK opens it. Only the
    gateway can write the inbox, and it creates files with `O_EXCL|O_NOFOLLOW`.
- **Known, accepted:**
  - While an account's gadget is asleep, `muse_delivery.ChatSubscription`
    keeps reconnecting and logs one warning a minute per account. This is
    upstream behaviour.
  - Gateway status strings (waking, timeout) are Chinese, as upstream.
  - Streaming replies via `editMessageText` was deliberately skipped: too
    risky in upstream's delivery and idempotency code, and a live status line
    already exists.

## Map

```
gadget-gateway/
  tg_muse_ondemand_gateway.py   the gateway: one process, one getUpdates poller per bot
  muse_delivery.py              socket protocol, subscriptions, SQLite turn ledger (TaskStore)
  muse_turn_driver.py           one turn: send, follow events, deliver replies
  config.template.json          example config (per-account allowlists, chat_only, inbox_group)
  tests/fake_backends.py        FakeBotAPI (multi-token Bot API) + FakeGadget (socket protocol)
  tests/test_multi_account.py   config/auth unit tests + 3-bot end-to-end of the real process
deploy/                         added by this fork: the hardened many-account install
  README.md                     the owner-facing setup guide (pairing, bots, allowlists, ops)
  chatonly_gadget.py            SDK Service subclass: run_command allows device.health and
                                file.read inside its own inbox only
  systemd/musegadget@.service   one sandboxed chat-only gadget per account (instance = name)
  systemd/tg-muse-gateway.service  gateway as user tg-muse, no capabilities
  polkit/50-tg-muse-gateway.rules  tg-muse may start/stop/restart musegadget@NAME.service only
  install.sh, add-account.sh    root scripts (both have --dry-run); file logic is in:
  tgmuse_admin.py               init-config, import-pairing, add-account, probe (testable, no root)
  tests/                        unit tests + container/ (full install test in Docker)
tests/                          upstream's root suite (Mode 1 + some gateway tests)
```

## Architecture in one paragraph

`tg-muse-gateway` (user `tg-muse`) long-polls each bot. For an authorized
message it runs `systemctl start musegadget@NAME.service`, which polkit allows
for `tg-muse`. It then waits until the gadget socket answers `{"op":"muse_name"}`
and sends the message (`send` → ACK). The answer arrives on a
`{"op":"subscribe_chat"}` event stream (`delta.*`, `agent.status`,
`task.status`) and goes back to Telegram as HTML. After `idle_timeout_sec` the
gateway stops the gadget again. Each gadget runs as root only to keep its
pairing secrets; its file reads run as `muse-NAME`. Its socket is
`root:muse-NAME 0660`, and `tg-muse` is in every `muse-NAME` group. Files sent
to a bot land in `/var/lib/tg-muse-inbox/NAME` (`tg-muse:muse-NAME 0750`).

Installed layout: `/opt/tg-muse-gateway` (code, SDK at a pinned commit,
venv), `/etc/tg-muse-gateway/config.json` (`root:tg-muse 0640`, holds bot
tokens), `/var/lib/musegadget-NAME` (pairing, `root 0700`),
`/var/lib/tg-muse-gateway` (state, turn ledger, `unknown_senders.json`).

## Invariants: don't break these

- **Allowlists fail closed.** `load_config` must refuse to start when any
  account would answer nobody, when an ID is not an integer (usernames like
  `@alice` are rejected on purpose), or when two accounts share a bot token
  (Telegram 409) or a name. Authorization uses `effective_allowlist()`.
  Callbacks (inline buttons) check user IDs only.
- **Strangers get no reply at all.** `_note_unknown_sender` logs at most once
  per 10 minutes per (account, user) and keeps the latest 100 entries in a
  0600 file. Never message them back.
- **Secrets stay out of the repo, logs, argv and the gadget sandbox.**
  - Bot tokens go to `add-account.sh` on stdin or via `TG_BOT_TOKEN`, and are
    never printed. `--check` shows only the bot ID.
  - SDK tokens and pairings are 0600 root files.
  - Tests use obviously fake tokens.
- **Chat-only.** `chatonly_gadget.decide()` allows `device.health`, and
  `file.read` only after `realpath` + `commonpath` puts the file inside a read
  root. Everything else is refused, including drop-in commands, and the runner
  passes no drop-ins to `Executor`. Keep the SDK's built-in command
  registration intact.
- **Gadget sandbox** (`musegadget@.service`):
  - `ProtectSystem=strict`, `ProtectHome`.
  - `InaccessiblePaths` covers `/data`, the gateway config and the gateway state.
  - `TemporaryFileSystem=/var/lib/tg-muse-inbox:ro` plus a bind of the
    instance's own inbox.
  - `ConditionPathExists=/var/lib/musegadget-%i/pairing.json` (unknown names
    must not mint identities).
  - `RestartPreventExitStatus=78` (trust-store error, mirrors `musegadget run`).
- **Gateway** runs as `tg-muse` with an empty `CapabilityBoundingSet`. The
  polkit rule matches only `^musegadget@[a-z0-9][a-z0-9_-]{0,23}\.service$`
  with verbs start/stop/restart. Account names use the same pattern everywhere
  (`tgmuse_admin.NAME_RE`, `add-account.sh`).
- **Gateway stays standard-library only** (Python 3.10+). The SDK is pinned
  in `install.sh` (`SDK_COMMIT`) and in CI (`MUSE_GADGET_SDK_COMMIT`); bump
  both together and rerun the container test.
- **Scripts change nothing on `--dry-run`.** Validation runs before any user,
  folder or file is created, and a refused add leaves no trace. Don't loosen
  an existing system directory's permissions: Ubuntu's
  `/etc/polkit-1/rules.d` is `root:polkitd 0750`.

## Running the tests

```sh
export TMPDIR=/tmp/somewhere-short          # AF_UNIX paths must stay < 108 chars
python3 -m unittest discover -s tests                         # upstream root suite (40)
(cd gadget-gateway && python3 -m unittest discover -s tests)  # gateway (54), incl. 3-bot e2e
python3 -m unittest discover -s deploy/tests                  # deploy (23; 5 skip without the SDK)
deploy/tests/container/run.sh [--sdk-src DIR]                 # real install in Docker, 47 checks, ~1 min
```

- **SDK-backed tests:** to run the 5 skipped ones, make a venv with the pinned
  SDK. `pip install --require-hashes -r linux/src/musegadget/data/requirements.lock`,
  then `pip install --no-deps linux` from an SDK checkout, then run
  `deploy/tests` with that venv's Python.
- **Polkit test:** needs `node`.
- **Container test:** needs Docker and runs `--privileged`, so systemd can
  build the units' sandboxes. It touches nothing else on the host.
- **CI** (`.github/workflows/ci.yml`):
  - Python 3.10 and 3.12: all suites, with deploy tests against the pinned SDK.
  - `shellcheck` on `deploy/*.sh` and `deploy/tests/container/*.sh`. Info-level
    notes fail it too.
  - `systemd-analyze verify` on the units.

## Gotchas learned the hard way

- **Python flags:** start the gateway with `python3 -E -s`, not `-I`. `-I`
  drops the script's folder from `sys.path`, and the gateway then can't import
  `muse_delivery`. `chatonly_gadget.py` and `tgmuse_admin.py` are fine with
  `-I`.
- **Late-reply tails:** turns keep a tail open for late replies (`TurnDriver`:
  `linger_sec`, `post_terminal_quiet_sec`, `POST_TURN_TAIL_S`).
  - In tests, shorten them with
    `functools.partial(gw.TurnDriver, linger_sec=..., post_terminal_quiet_sec=...)`.
  - Cancel leftover tasks before closing the TaskStore, or they log into a
    closed SQLite database.
- **Unit tests that build `Gateway` directly** must pass a temporary
  `state_file` and `turn_db`. Otherwise TaskStore tries `/var/lib/tg-muse-gateway`.
- **Fake Telegram must stay fake.** A fake `TelegramClient` must override
  `call()`, or reactions and the menu hit the real api.telegram.org.
- **Reaction emoji:** 👌 is set when the first answer is delivered (in
  `TelegramNotifier`), not after `driver.run()` returns. ✅ is not an allowed
  reaction emoji in the Bot API.
- **git and sudo:** git refuses checkouts owned by another user under sudo
  ("dubious ownership"). `install.sh` therefore uses
  `git -c safe.directory=… archive <commit>`, never `clone` of the checkout.
- **`systemctl restart` timing:** with `Type=simple` it returns before the
  child has switched to `User=`. Check process ownership only after the
  service is visibly serving.
- **`inject_faults.py`** (upstream harness) writes under a fixed `/tmp/gw-inject`.

## Working rules for agents

- **Ask the owner before anything public or system-wide:**
  - pushing, creating a GitHub fork, or opening a PR;
  - running `install.sh` / `add-account.sh` for real on a host, or anything
    that creates users or writes `/etc`, `/opt`, systemd units or polkit rules.

  `--dry-run`, the unit tests and the container test are fine.
- **Never commit real tokens, pairings or Telegram IDs.** The template uses
  placeholders, and tests use fake values.
- **When the deploy changes,** update `deploy/README.md` (the owner follows
  it step by step) and keep `--check` / `describe_config` output free of
  secrets.
- **Commit trailer:** end commit messages with
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` when an agent
  wrote the change.
- **Possible next steps** offered to the owner, none started:
  - install on the real server (needs bot tokens, SDK token, Bluetooth pairing);
  - open a PR upstream;
  - translate the gateway's Chinese status strings;
  - quiet the reconnect warnings while a gadget sleeps.
