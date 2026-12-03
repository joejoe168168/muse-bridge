# Telegram Muse Bridge

> **English** | [简体中文](README_ZH.md)

**Connect your Meta Muse AI agent to Telegram using a bot you own — zero webhook, no public server, long-polling, `warm-wait` low-latency replies, and zero-token multi-bot group filtering.**

[![CI](https://github.com/z1010223zero-pixel/telegram-muse-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/z1010223zero-pixel/telegram-muse-bridge/actions/workflows/ci.yml)
![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)
![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-green.svg)
![Zero Public Server](https://img.shields.io/badge/Deploy-No%20Public%20Server-orange.svg)

> This repository shares a **reusable architecture, connector, hook templates, and helper scripts** for bridging [Meta Muse](https://muse.ai) to Telegram. Create your own bot with `@BotFather`, swap in your IDs, and run everything inside Muse's workspace — no external VPS, tunnel, or webhook required.

---

## One-Sentence Deploy in Meta Muse

Send this message directly to your Meta Muse:

```text
Help me connect Telegram using https://github.com/z1010223zero-pixel/telegram-muse-bridge — follow AGENTS.md.
```

Muse reads [`AGENTS.md`](AGENTS.md) and sets up the scripts, permissions, hook, and config automatically; you only create your bot in `@BotFather` and paste the token into Muse's secure connector UI.

---

## Why Telegram Muse Bridge vs. MCP / Webhook Approaches?

| Capability | **telegram-muse-bridge (This Repo)** | Remote MCP Connectors | Traditional Webhook Bots |
| :--- | :--- | :--- | :--- |
| **Public HTTPS server / domain** | **Not required** (long-polling inside Muse) | Required (must host public MCP server) | Required (HTTPS webhook + tunnel/VPS) |
| **Proactive instant replies (1–2s)** | **Yes** (`getUpdates --timeout 25` wakes Muse on new messages) | No (request-response only; Muse must be prompted to check) | Yes |
| **Idle quota cost** | **Zero** (empty polls & unmentioned group msgs never wake the LLM) | Zero | Low |
| **Cold-start latency on follow-ups** | **Eliminated via `warm-wait`** (stays hot 180s idle / 600s total) | Cold every turn | Depends on host |
| **Multi-bot Telegram groups** | **Built-in** (0-token pre-filter + silent ambient buffer + `reply_to_text` handoff) | Manual | Manual |
| **In-chat approval buttons** | **Yes** (`✅ 同意 / ❌ 拒绝` inline keyboard with 30m expiry) | Limited | Custom |

---

## Key Features

- **Zero-server long polling**: Polls Telegram via `getUpdates --timeout 25` on a 5-second hook interval. Empty polls never wake the assistant and spend zero tokens.
- **Durable queue + `flock` concurrency safety (v1.1.0)**: Messages land in `queue/pending.json` before advancing Telegram's offset. All writers (`telegram-bridge.sh`, `warm-wait.sh`, `ack-batch.sh`) share a `flock` mutex to prevent lost updates.
- **Per-chat & per-topic isolation (v1.1.0)**: Full `--message-thread-id` support across text, typing actions, files, photos, videos, and approvals. Forum topic states are isolated in `state/<chat_id>-t<thread_id>.json`.
- **Zero-token group pre-filter + ambient ring buffer (v1.1.0)**: Unmentioned messages in multi-bot groups are buffered silently in `ambient/<chat_id>-t<thread_id>.jsonl` without waking the LLM, and attached as read-only `ambient_context` when your bot *is* mentioned.
- **Cross-bot handoff via `reply_to_text` (v1.1.0)**: Reply to another bot's message and `@mention` this bot — the quoted message text and sender are extracted automatically so your Muse picks up the handoff cleanly.
- **`warm-wait` continuous conversation**: After replying directly, the responder stays hot for up to 180s idle (600s total budget) to answer follow-ups without cold-starting a new session.
- **Rich Markdown + code-fence-aware splitting (v1.1.0)**: Converts Markdown to Telegram HTML with automatic plain-text fallback on parse errors, and never splits fenced ` ```lang ` code blocks mid-chunk.
- **Full multi-chunk idempotency & 429 retry (v1.1.0)**: 24-hour send ledger (`--idempotency-key`) checks before splitting and tracks per-chunk keys; automatic backoff on HTTP 429 `retry_after` and transient 5xx/network errors.
- **Ack reactions & editable progress drafts (v1.1.0)**: Automatically reacts with `👀` on receipt and ships `progress-draft.py` for single-message editable checklists (`✓` / `▸` / `▢`).
- **Session-level `/activation` toggle & `edited_message` support (v1.1.0)**: Switch a group topic between `/activation always` and `/activation mention` without restarting, and handle edited messages cleanly.
- **Proactive push API, latency telemetry & multimodal pipeline (v1.3.0)**: Ships `notify.py` so Muse background jobs, alerts, and completed long tasks can proactively push rich messages/media to Telegram (with quiet hours & `critical` override), `metrics.py` for end-to-end P50/P95 latency tracking (`tg_date -> landed -> woken -> replied`), `media-fetch.py` for standardized photo/voice/file ingestion, strict long-task decoupling from `warm-wait`, and `/history` + cross-session `carryover_summary` on `/new` & `/reset`.
- **Ops toolkit & instant lease release (v1.2.0)**: Ships `doctor.sh` (preflight + live health check, exit codes `0/1/2`), `prune-media.sh` (cleanup downloaded media older than N days), `release-batch.sh` (re-queue aborted batches in ~5s), first-run backlog guard (`skip_backlog_on_first_run`), and pre-send burst-merge guidance.
- **Pluggable post-record hook (v1.1.0)**: Optional, disabled-by-default `hooks.on_record_script` in `config.json` lets you sync turns asynchronously to Hindsight, Notion, Obsidian, or any webhook without modifying core scripts.

---

## Architecture

```text
Telegram ── long-poll getUpdates ──> telegram-bridge.sh (flock queue + 0-token pre-filter)
                                              │
                                    (only wakes when needed)
                                              ▼
                                     Meta Muse Responder
                                 (warm-wait 180s / escalate)
                                              │
Telegram <── telegram_bot.py (HTML + code-fence split + idempotent) ──┘
```

---

## Repository Layout

```text
.
├── README.md                                  # English overview (this file)
├── README_ZH.md                               # 简体中文完整文档
├── LICENSE                                    # MIT
├── custom-skills/telegram-muse-bridge/
│   ├── SKILL.md                               # Reusable Muse Skill guide
│   └── skill.yaml
├── custom-connectors/custom.telegram-bot/
│   ├── CONNECTOR.md                           # Full Bot API helper command docs
│   ├── connector.yaml
│   └── bin/telegram_bot.py                    # Bot API helper (HTML, code-fence split, 429 retry, thread_id, send-video)
├── hooks/
│   ├── telegram-bridge.template.sh            # Poll script (flock queue, per-topic bucketing, 0-token pre-filter, ambient buffer)
│   ├── telegram-bridge.template.json          # Hook definition + responder worker prompt
│   └── search-history.py                      # Keyword search across state & archive files (supports negative group IDs)
└── telegram-bridge/
    ├── config.template.json                   # Policy, group pre-filter, response_prefix, and optional hook config
    └── bin/
        ├── warm-wait.sh                       # Hot follow-up wait loop (180s idle / 600s total, flock-protected)
        ├── record-state.py                    # Per-chat/topic state bookkeeping (flock + --set-activation + optional on_record hook)
        ├── ack-batch.sh                       # Locked batch acknowledgement
        ├── progress-draft.py                  # OpenClaw-style editable progress checklist helper
        ├── release-batch.sh                   # Explicit inflight -> queued lease release
        ├── doctor.sh                          # One-command preflight & runtime health check
        ├── prune-media.sh                     # Cleanup old downloaded media files
        ├── notify.py                          # Proactive Telegram push API (quiet hours, levels, media)
        ├── metrics.py                         # End-to-end hook latency recorder & P50/P95 reporter
        ├── media-fetch.py                     # Standardized inbound media downloader + hints
        └── watchdog.sh                        # Heartbeat watchdog (alerts only on STALE / RECOVERED)
```

---

## Quick Start

### 1. Create Your Telegram Bot
1. Message `@BotFather` on Telegram and run `/newbot`.
2. Save the Bot Token securely (never paste it into chats, scripts, or logs).
3. Keep **Group Privacy `Enabled`** (`/setprivacy`) for multi-bot groups if you only want Telegram to deliver `@mentions` and direct replies.

### 2. Set Up the Custom Connector in Meta Muse
Create a custom connector named `custom.telegram-bot` (provider: `telegram-bot`, auth: `api_key`, host: `api.telegram.org`, placing the raw surrogate credential directly inside `/bot{}/` without percent-encoding the colon).

Copy `custom-connectors/custom.telegram-bot/` into `~/workspace/custom-connectors/custom.telegram-bot/` and verify:

```bash
python3 ~/workspace/custom-connectors/custom.telegram-bot/bin/telegram_bot.py get-me
python3 ~/workspace/custom-connectors/custom.telegram-bot/bin/telegram_bot.py send-message \
  --chat-id <YOUR_CHAT_ID> --markdown --text "**Telegram Muse Bridge** is online!"
```

### 3. Install Hook & Helper Scripts
1. Copy `hooks/telegram-bridge.template.sh` to `~/hooks/scripts/telegram-bridge.sh` (`chmod +x`).
2. Copy `telegram-bridge/bin/*` to `~/workspace/telegram-bridge/bin/` (`chmod +x`).
3. Copy `telegram-bridge/config.template.json` to `~/workspace/telegram-bridge/config.json` (`chmod 600`) and set `bot_username` (and optionally `agent_name` / `response_prefix`).
4. Configure the hook using `hooks/telegram-bridge.template.json` (keep `script_timeout_secs: 600` so `warm-wait` is not cut short) and set your Telegram user ID in the hook's `allowlist`.

### 4. Register Bot Commands
```bash
python3 ~/workspace/custom-connectors/custom.telegram-bot/bin/telegram_bot.py set-commands
```

---

## Optional Plugins (`hooks.on_record_script`)

Want to sync specific turns (e.g., GitHub links or `#archive` notes) to **Hindsight**, **Notion**, **Obsidian**, or a custom webhook? Point `hooks.on_record_script` in `config.json` to any executable script — `record-state.py` invokes it asynchronously via stdin JSON so it never blocks Telegram replies.

---

## Important Limits

- **One bot token per Muse**: Telegram allows only one active `getUpdates` poller per bot token. Never share a bot token between two Muse instances or between Muse and OpenClaw.
- **Platform-level approvals**: Workflow approvals (`send-approval`) work directly inside Telegram, while Meta Muse platform security gates (e.g., first-time high-risk connector authorization or checkout) still require confirmation in the official Muse app/web UI.

---

## License

MIT — see [LICENSE](LICENSE).
