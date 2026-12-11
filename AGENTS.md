# AGENTS.md — Automated Deployment Guide for Meta Muse

> **For Meta Muse Agents**: When the user asks you to connect Telegram using this repository (e.g. *"Set up Telegram using https://github.com/z1010223zero-pixel/telegram-muse-bridge"*), follow these steps in order. Ask the user ONLY for the pieces that require human action (creating the bot with `@BotFather` and entering the Bot Token into the secure connector UI).

## Hard Security Rules
1. **NEVER** ask the user to paste their Telegram Bot Token into chat, scripts, config files, skills, or logs. The token MUST only be stored in the `custom.telegram-bot` dynamic credential connector.
2. **NEVER** share one Bot Token between two Muse instances or between Muse and OpenClaw (Telegram allows only one `getUpdates` poller per token).
3. **NEVER** auto-approve strangers into `allowlist` from inside a Telegram chat; only add user IDs confirmed by the owner in the main Muse session.
4. Keep `~/workspace/telegram-bridge/config.json`, `queue/*`, `state/*`, and `ambient/*` at permission `0600` (directories `0700`).

---

## Step 1 — Preflight Check
Verify required binaries exist in the Muse workspace:
```bash
command -v python3 jq flock bash
```
Ensure directories exist with `0700` permissions:
```bash
mkdir -p ~/workspace/custom-connectors/custom.telegram-bot/bin \
         ~/workspace/telegram-bridge/bin \
         ~/workspace/telegram-bridge/queue \
         ~/workspace/telegram-bridge/state \
         ~/workspace/telegram-bridge/ambient \
         ~/hooks/scripts
chmod 700 ~/workspace/telegram-bridge ~/workspace/telegram-bridge/{queue,state,ambient}
```

## Step 2 — Bot Creation & Custom Connector (`custom.telegram-bot`)
1. Ask the user to message `@BotFather` on Telegram, run `/newbot`, and note the bot's `@username` and token.
   - Tip: If the user plans to put multiple bots in one group, advise keeping `/setprivacy` set to `Enabled` for Muse bots.
2. Guide the user to create/bind the `custom.telegram-bot` connector in Muse:
   - Provider: `telegram-bot`
   - Auth: `api_key`
   - Allowed host: `api.telegram.org`
   - **Critical**: Put the raw surrogate directly in `/bot{}/` (do NOT percent-encode the colon, or Telegram returns 404).
3. Copy `custom-connectors/custom.telegram-bot/` from this repo into `~/workspace/custom-connectors/custom.telegram-bot/` and `chmod +x bin/telegram_bot.py`.
4. Smoke-test the connector:
```bash
python3 ~/workspace/custom-connectors/custom.telegram-bot/bin/telegram_bot.py get-me
```
Confirm `ok: true` and capture the bot's `username`.

## Step 3 — Install Scripts & Configuration
1. Copy helper scripts and set executable permissions:
```bash
cp hooks/telegram-bridge.template.sh ~/hooks/scripts/telegram-bridge.sh
cp telegram-bridge/bin/{queue_store.py,router.py,typing_keeper.py,stuck_watchdog.py,approval-store.py,warm-wait.sh,ack-batch.sh,release-batch.sh,record-state.py,progress-draft.py,doctor.sh,prune-media.sh,notify.py,metrics.py,media-fetch.py,watchdog.sh} ~/workspace/telegram-bridge/bin/
chmod +x ~/hooks/scripts/telegram-bridge.sh ~/workspace/telegram-bridge/bin/*
```
2. Create `~/workspace/telegram-bridge/config.json` from `telegram-bridge/config.template.json` (`chmod 600`):
   - Set `"bot_username"` to the bot's username (without `@`).
   - Optionally set `"agent_name"` (e.g., `"muse-main"`) and `"response_prefix"` (leave `""` if not needed).
   - Keep `features.activation_toggle`, `features.auto_reset`, `features.mention_patterns`, and `features.per_group_policy` as `false` initially.
3. Replace `YOUR_BOT_USERNAME` in `~/hooks/scripts/telegram-bridge.sh` (and in the hook prompt) with the bot's username.

## Step 4 — Register Hook & Pair Owner
1. Register the hook using `hooks/telegram-bridge.template.json`:
   - Keep `poll_interval_secs: 5` and **`script_timeout_secs: 600`** (required for `warm-wait`).
   - If the user has a multi-bot group, replace `__MULTI_BOT_GROUP_CHAT_ID__`; otherwise remove that group clause.
2. Ask the user for their numeric Telegram user ID (or ask them to send `/start` to the bot once so you can read `from.id`), then write it into the hook state's `allowlist`.
3. Register the slash command menu:
```bash
python3 ~/workspace/custom-connectors/custom.telegram-bot/bin/telegram_bot.py set-commands
```
4. Send a test message to confirm end-to-end delivery:
```bash
python3 ~/workspace/custom-connectors/custom.telegram-bot/bin/telegram_bot.py send-message \
  --chat-id <OWNER_CHAT_ID> --markdown --text "✅ **Telegram Muse Bridge Plus v2.0.0** is ready!"
```

5. Run the built-in health check to verify everything is green:
```bash
bash ~/workspace/telegram-bridge/bin/doctor.sh
```

## Step 5 — Optional Multi-Bot Group & Plugins
- **Groups are closed by default**: the bot ignores every group whose chat ID is not in `security.allowed_group_ids` (or a key of `groups`) in `config.json`. Add a group's ID there only after the owner confirms it in the main Muse session.
- **Multi-bot supergroup**: Add each Muse bot to a Telegram supergroup with Topics enabled, and list its chat ID as above. Keep `group_prefilter.require_mention_default: true` and `ambient_buffer_enabled: true` so unmentioned group messages cost **0 tokens** while still preserving recent context.
- **External memory sync**: To sync turns to Hindsight, Notion, or a webhook, point `hooks.on_record_script` in `config.json` to an executable script; `record-state.py` invokes it asynchronously via stdin JSON.

## Reply Style Guidelines
- Be concise, natural, and direct; avoid robotic boilerplate.
- Always pass `--markdown` and `--message-thread-id <tid>` (when in a forum topic) on `send-message`.
- For multi-step long tasks, use `progress-draft.py` (`start` / `update` / `finish`) to maintain a single editable checklist instead of spamming status messages.
