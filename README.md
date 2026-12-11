# Muse Bridge

**Talk to your Meta Muse AI accounts from Telegram.** Each Muse account gets its own Telegram bot. The bot answers only the people you allow, and Muse wakes up only when someone writes to it.

[![CI](https://github.com/joejoe168168/muse-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/joejoe168168/muse-bridge/actions/workflows/ci.yml)
![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-green.svg)

```
 Telegram                    your Linux server                          Meta Muse
┌──────────────────┐        ┌────────────────────────────────────┐
│ @alpha_muse_bot  │──┐     │ tg-muse-gateway   (one process)    │    ┌─────────────┐
│ @beta_muse_bot   │──┼────▶│  • checks who is writing           │───▶│ musegadget  │──▶ Muse account A
│ @gamma_muse_bot  │──┘     │  • wakes that account's gadget     │    │ @alpha      │
└──────────────────┘        │  • streams the answer back         │    └─────────────┘
       ▲                    │  • puts the gadget to sleep again  │    ┌─────────────┐
       └────────────────────│                                    │───▶│ @beta, ...  │──▶ Muse account B, C
            replies         └────────────────────────────────────┘    └─────────────┘
```

> **Status.** All automated tests pass, and a full scripted install passes 47
> checks in a systemd container. It has **not yet been run against a live Muse
> account** or a real Bluetooth pairing. Expect rough edges on a first real
> install, and please open an issue if you hit one.

## Why

- **One bot per Muse account, many accounts per server.** Ten or more accounts run from one small Linux box, with one gateway process.
- **Only the people you allow.** Each bot answers numeric Telegram user IDs you list for it, yours plus anyone you add for that bot. Everyone else gets no reply at all; their ID is logged so you can allow them later.
- **Muse can chat but can't touch the server.** Each account's gadget refuses shell commands and file writes, and can read only the files sent to its own bot.
- **Asleep until needed.** A gadget starts when its bot gets a message and stops again after 10 idle minutes (`idle_timeout_sec`).
- **Long answers survive.** Replies arrive over a subscription, are saved in a SQLite ledger, and are re-sent after a restart. Each Telegram update is handled once.

## Two ways to run it

| | **Mode 2: on a server** (recommended) | **Mode 1: inside Muse** |
|---|---|---|
| Where it runs | Your Linux server, next to the gadgets | Inside each Muse account's own cloud computer |
| Needs | A Linux server, a one-time Bluetooth pairing per account | Nothing extra |
| Always reachable | Yes: the gateway stays online and wakes Muse on demand | Only while Muse's cloud computer is awake |
| Several accounts | One gateway for all of them | Set up once per account |
| Code | `gadget-gateway/`, `deploy/` | `telegram-bridge/`, `hooks/`, `custom-connectors/`, `AGENTS.md` |

## Quick start

### Mode 2: many Muse accounts on one server

You need a Linux server with systemd (Ubuntu 24.04 or Debian 12), a Linux machine with Bluetooth for pairing (a laptop or a Raspberry Pi), the Muse app on your phone, and a bot from [@BotFather](https://t.me/BotFather) for each account.

```sh
git clone https://github.com/joejoe168168/muse-bridge
cd muse-bridge
sudo deploy/install.sh --owner-id 123456789          # your numeric Telegram ID
# pair each Muse account on the Bluetooth machine, copy its archive over, then:
sudo deploy/add-account.sh alpha --pairing ~/alpha.tar
sudo systemctl enable --now tg-muse-gateway
```

Both scripts take `--dry-run` to show every step first. The full guide, including pairing, choosing who each bot answers, upgrades and troubleshooting, is **[deploy/README.md](deploy/README.md)**.

### Mode 1: inside Muse, no server

Send this to your Muse:

```text
Help me connect Telegram using https://github.com/joejoe168168/muse-bridge — follow AGENTS.md.
```

Muse sets itself up from [AGENTS.md](AGENTS.md) and asks you only for the steps a person must do, such as creating the bot.

## Using a bot

Send it text, photos or files. A 👀 reaction means the message arrived, a status line shows progress on long tasks, and 👌 marks the first answer.

| Command | What it does |
|---|---|
| `/status` | Whether the account is awake, and when it will sleep |
| `/new` | Start a side chat, separate from the main Muse conversation |
| `/sessions`, `/use <n>`, `/rename <n> <name>` | List, switch to and name side chats |
| `/main` | Go back to the main conversation |
| `/sleep` | Put the account to sleep now |

**Files** up to 20 MiB are saved in that bot's private inbox on the server, and Muse reads them from there. **In groups** a bot answers only when mentioned or replied to; other messages are kept briefly as context, without waking Muse. **Approval buttons** that Muse sends work for allowed users only, and only the first tap on a card counts.

## Security model

| Boundary | How it's enforced |
|---|---|
| Who a bot answers | Per-bot allowlists of numeric IDs. The gateway refuses to start if any bot would answer nobody, if an ID isn't a number, or if two accounts share a bot. |
| Strangers | No reply, ever. Logged at most once per 10 minutes per person, newest 100 kept, in a private file. |
| Muse vs. the server | Each gadget runs a chat-only policy (`deploy/chatonly_gadget.py`): only health checks and reading files inside its own inbox. Its systemd sandbox hides `/data`, the gateway's config and state, and other accounts' inboxes. |
| The gateway | Runs as an unprivileged user with no capabilities. polkit lets it only start, stop and restart `musegadget@NAME` units. |
| Secrets | Bot tokens are read from stdin, never printed or passed as arguments. Pairing files and SDK tokens are root-only `0600`. |

## Tests

```sh
export TMPDIR=/tmp/short                                      # socket paths must stay short
python3 -m unittest discover -s tests                         # Mode 1 and shared code
(cd gadget-gateway && python3 -m unittest discover -s tests)  # gateway, incl. a 3-bot end-to-end run
python3 -m unittest discover -s deploy/tests                  # deploy (5 tests need the pinned SDK)
deploy/tests/container/run.sh                                 # full install in Docker, ~1 minute
```

CI runs all suites on Python 3.10 and 3.12, the deploy tests against Meta's SDK at a pinned commit, `shellcheck`, and `systemd-analyze verify`.

## Repository layout

```text
gadget-gateway/        Mode 2 gateway: Telegram pollers, wake/sleep, reply streaming, SQLite ledger
deploy/                Hardened many-account install: scripts, systemd units, polkit rule, chat-only gadget
telegram-bridge/       Mode 1: queue, router, approvals and helpers that run inside Muse
hooks/                 Mode 1: the poll hook and history search
custom-connectors/     Telegram Bot API helper shared by both modes (Markdown→HTML, long-message splitting)
custom-skills/         Mode 1 skill guide for Muse
docs/                  Architecture and operations runbook (Chinese)
tests/                 Mode 1 and shared tests
```

More detail: [gadget-gateway/ARCHITECTURE.md](gadget-gateway/ARCHITECTURE.md) explains the reply channel and recovery, and [CLAUDE.md](CLAUDE.md) briefs coding agents on the invariants. The earlier upstream READMEs are kept as [README_EN.md](README_EN.md) and [README_ZH.md](README_ZH.md) (简体中文).

## Credits

Built on [z1010223zero-pixel/telegram-muse-bridge](https://github.com/z1010223zero-pixel/telegram-muse-bridge), which created both modes. This repository adds the many-account server setup, per-bot allowlists and the chat-only gadget sandbox, plus fixes from a full security and reliability review. The gadgets are Meta's [muse-gadget-sdk](https://github.com/facebookincubator/muse-gadget-sdk).

Not affiliated with Meta. Using the Gadget SDK means accepting Meta's [Gadget SDK Terms](https://gadgets.muse.ai/settings/sdk-tokens).

## License

MIT, see [LICENSE](LICENSE).
