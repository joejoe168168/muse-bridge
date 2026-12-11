# Many Muse accounts, one Telegram bot each, on one Linux server

This folder sets up Mode 2 (the on-demand gateway) for several Muse accounts
on one server, locked down so that:

- every Muse account has **its own Telegram bot**;
- every bot answers **only the numeric Telegram IDs you allow**: yours, plus
  any others you designate for that bot. Messages from anyone else are
  dropped without a reply and recorded for you to review;
- the Muse accounts can **chat but not touch the server**. Each runs as its
  own gadget that refuses shell commands and file writes, and can read only
  the files sent to its own bot.

```
@alpha_muse_bot ─┐                         ┌─ musegadget@alpha ── Muse account A
@beta_muse_bot  ─┼── tg-muse-gateway ──────┼─ musegadget@beta  ── Muse account B
@gamma_muse_bot ─┘   (one process,         └─ musegadget@gamma ── Muse account C
                      user tg-muse)            (chat-only, started on demand)
```

The gadgets are Meta's [muse-gadget-sdk](https://github.com/facebookincubator/muse-gadget-sdk/tree/main/linux)
(installed at a pinned commit) with one change: `chatonly_gadget.py` narrows
the commands Muse may run through the SDK's own extension point. The gateway
starts a gadget when its bot gets a message and stops it after
`idle_timeout_sec`.

## What you need

| | |
|---|---|
| **Server** | Linux with systemd, polkit 0.106 or newer, Python 3.10+, `python3-venv`, `python3-cryptography`, `git`. Ubuntu 24.04 and Debian 12 work. Ubuntu 22.04's polkit is too old. No Bluetooth needed. |
| **Pairing machine** | Any Linux machine with Bluetooth LE, used once per account (a laptop or a Raspberry Pi 3/4/5). `bluetoothctl show` should list `Roles: peripheral`. |
| **Muse app** | On your phone. You sign in to each Muse account in turn to pair its gadget. |
| **SDK token** | From [gadgets.muse.ai → SDK tokens](https://gadgets.muse.ai/settings/sdk-tokens). Read the Gadget SDK Terms there first. Every gadget needs a token to pair. Meta's docs don't say one token can't serve several gadgets; if pairing rejects a reused token, create one per account. |
| **Your Telegram ID** | The number, not your @username. Message [@userinfobot](https://t.me/userinfobot) to see it. |
| **One bot per account** | Create each with [@BotFather](https://t.me/BotFather) (`/newbot`). Two accounts can't share a bot. |

## 1. Install on the server

```sh
git clone https://github.com/joejoe168168/muse-bridge
cd muse-bridge
sudo deploy/install.sh --owner-id 123456789      # your numeric Telegram ID
```

`--dry-run` shows every step first. The installer changes nothing outside
these paths:

| Path | What |
|---|---|
| `/opt/tg-muse-gateway/` | gateway, deploy scripts, the SDK and its venv |
| `/etc/systemd/system/musegadget@.service`, `tg-muse-gateway.service` | units (not enabled) |
| `/etc/polkit-1/rules.d/50-tg-muse-gateway.rules` | lets `tg-muse` start/stop `musegadget@NAME.service` only |
| `/etc/tg-muse-gateway/config.json` | `root:tg-muse 0640`; will hold the bot tokens |
| `/var/lib/tg-muse-inbox/` | files sent to the bots, one folder per bot |
| user `tg-muse` | runs the gateway; no login, no home |

## 2. Pair one gadget per Muse account (on the Bluetooth machine)

Each Muse account gets its own gadget identity, made in its own folder, so
nothing is shared between accounts. Install the SDK there with Meta's
installer, and stop its default gadget so it doesn't take the Bluetooth
adapter:

```sh
git clone https://github.com/facebookincubator/muse-gadget-sdk
cd muse-gadget-sdk/linux
bash install.sh --from . --no-pair --yes
sudo systemctl disable --now musegadget
```

Then, for each account (here `alpha`):

```sh
NAME=alpha
sudo install -d -m 0700 /root/muse-pairing/$NAME
# Paste the SDK token when asked; it is not echoed.
sudo bash -c "read -rsp 'SDK token: ' t; echo; umask 077; printf '%s\n' \"\$t\" > /root/muse-pairing/$NAME/sdk_token"
sudo env MUSEGADGET_STATE_DIR=/root/muse-pairing/$NAME musegadget pair
```

While the pairing window is open (ten minutes), on your phone signed in to
**that** Muse account:

1. **Settings → Devices → Developer mode**: turn on **Allow community devices**.
2. **Settings → Devices → Add Device**, pick the `MuseGadgetXXXXXX` that
   `pair` printed, and accept the community-device warning.

Check it worked, then pack the three state files and copy them to the server:

```sh
sudo env MUSEGADGET_STATE_DIR=/root/muse-pairing/$NAME musegadget info   # paired: yes
# umask 077: the archive holds credentials, so only you may read it (here and after scp)
(umask 077; sudo tar -C /root/muse-pairing/$NAME -cf - identity.json pairing.json sdk_token > $NAME.tar)
scp $NAME.tar you@server:
sudo rm -rf /root/muse-pairing/$NAME $NAME.tar
```

The tar file holds the gadget's credentials: copy it straight to the server,
and delete it from both machines once imported. A pairing must run on one
machine at a time, so never start the same pairing in two places.

## 3. Add each account on the server

```sh
sudo /opt/tg-muse-gateway/deploy/add-account.sh alpha --pairing ~/alpha.tar
shred -u ~/alpha.tar
```

It asks for the bot's token from @BotFather (input hidden). It then creates
the account `muse-alpha` and the bot's inbox, imports the pairing, and adds the
bot to the config. Finally it starts the gadget once to check that it reaches
Muse. If it doesn't, the script ends with an error (exit code 3) instead of
"Done": the bot is configured but can't answer until the pairing works. Only
one `add-account.sh` runs at a time; a second one started meanwhile stops with
an error, so rerun it when the first has finished.

Choose who each bot answers:

```sh
# You (the --owner-id given at install) only:
sudo .../add-account.sh alpha --pairing alpha.tar
# You and a designated person:
sudo .../add-account.sh beta  --pairing beta.tar  --allow-user 222333444
# Only the designated person, not you:
sudo .../add-account.sh gamma --pairing gamma.tar --allow-user 555666777 --only
```

## 4. Start the gateway

```sh
sudo systemctl enable --now tg-muse-gateway
journalctl -u tg-muse-gateway -f
```

Send each bot a message. The first one wakes that account's gadget (a few
seconds). The bot marks your message 👀 when it starts and 👌 when the answer
is delivered. Each bot's `/` menu lists `/status`, `/new`, `/sessions`,
`/use`, `/main`, `/rename`, `/sleep` and `/help`.

## Who can talk to which bot

The config is `/etc/tg-muse-gateway/config.json`. Edit it with
`sudoedit /etc/tg-muse-gateway/config.json`, then run
`sudo systemctl restart tg-muse-gateway`.

- Top-level `allowed_user_ids`: the owners. By default every bot answers them.
- An account's `allowed_user_ids`: extra people for that bot only.
- An account's `"inherit_global_allowlist": false`: that bot ignores the
  owners and answers only its own list.
- Group messages require both the sender and the group (negative ID in
  `allowed_chat_ids`) to be explicitly allowed. Leave the group list empty unless needed.
- Side chats are the default. Only an owner in their private Telegram chat can
  use `/main`, `/use 0` or `/sleep`. Specify per-account `owner_user_ids` (a subset
  of that account's allowed users) when ownership is not the single inherited
  global user. Legacy main-session preferences cannot send group or collaborator
  messages to the account's main chat. Group replies also require a confirmed
  link to the original Muse request. Older unverified group replies are not
  replayed after upgrading.
- Review approvals in Muse. Mode 2 Telegram approvals are off by default because
  legacy cards do not bind a decision to the exact action and session. Existing
  queued decisions will not be replayed unless legacy forwarding is explicitly
  enabled; review them in Muse instead.
- Replacing a bot token preserves unspecified per-account settings. Set
  `inbox_group` if the separate gadget user must read non-inline attachments.

The gateway won't start if any bot would answer nobody, if an ID isn't a
number, or if two accounts share a bot token. To see the effective lists
without starting anything:

```sh
sudo python3 -E -s /opt/tg-muse-gateway/gadget-gateway/tg_muse_ondemand_gateway.py \
    --config /etc/tg-muse-gateway/config.json --check
```

**Strangers** get no reply at all. Each attempt is logged once per 10 minutes
per person, with the ID to add if you meant to allow them, and kept (latest
100) in `/var/lib/tg-muse-gateway/unknown_senders.json`:

```sh
sudo cat /var/lib/tg-muse-gateway/unknown_senders.json
```

To also stop strangers adding your bots to groups, send @BotFather
`/setjoingroups`, pick the bot, choose **Disable**.

## What a Muse account can do on this server

| Muse asks for | Result |
|---|---|
| chat | works: this is all the bridge needs |
| `device.health` | works (uptime, load, disk) |
| `file.read` | only files sent to **its own** bot, in `/var/lib/tg-muse-inbox/NAME` |
| `system.run`, `file.write`, custom commands | refused with "chat-only device" |

Each gadget also runs in a systemd sandbox. It runs as its own user
`muse-NAME`, with a read-only system, no `/home`, `/root` or `/data`, and no
view of other bots' inboxes or of the gateway's config and tokens. The
gateway itself runs as `tg-muse` with no capabilities. `systemd-analyze
security` rates the gadget unit 3.7 and the gateway unit 2.8 (lower is safer).

If you want a Muse to run commands on a machine, use a separate machine for
that, not this server.

## Removing an account

```sh
NAME=alpha
sudo systemctl stop musegadget@$NAME
sudoedit /etc/tg-muse-gateway/config.json         # delete its entry
sudo systemctl restart tg-muse-gateway
sudo rm -rf /var/lib/musegadget-$NAME /var/lib/tg-muse-inbox/$NAME
sudo gpasswd -d tg-muse muse-$NAME && sudo userdel muse-$NAME
```

Also remove the device in that account's Muse app, and revoke the bot token in
@BotFather (`/revoke`) if you won't reuse the bot.

## Updating

```sh
cd muse-bridge && git pull
sudo deploy/install.sh            # keeps config.json, pairings and inboxes
sudo systemctl restart tg-muse-gateway
```

## Troubleshooting

| Log line | Meaning |
|---|---|
| `Telegram 409 Conflict` | Another program polls the same bot (an old Mode 1 bridge, another server, a webhook). Stop it, or give this account a new bot. |
| `Telegram rejected this account's bot_token` | Wrong or revoked token. Fix it with `add-account.sh NAME --replace --no-pairing` (repeat that account's `--allow-user` / `--only` options). |
| `Interactive authentication required` | The polkit rule isn't active (polkit older than 0.106, or the rule file is missing). |
| `musegadget@NAME` exits with status 78 | The system CA store is unreadable or unsafe; fix `/etc/ssl/certs`. |
| `musegadget@NAME` "skipped" / condition failed | No pairing was imported for NAME. Run `add-account.sh NAME --pairing FILE.tar`. |
| gadget never connects | `journalctl -u musegadget@NAME -n 50`. Often the pairing was removed in the app or is running on another machine; pair again. |

## Tests

```sh
python3 -m unittest discover -s tests                       # bridge
(cd gadget-gateway && python3 -m unittest discover -s tests) # gateway, incl. 3-bot end-to-end
python3 -m unittest discover -s deploy/tests                # chat-only gadget, polkit rule, admin helper
```

The chat-only gadget tests run against the real SDK when `musegadget` is
importable (CI installs it at the pinned commit).

`deploy/tests/container/run.sh` tests the real install end to end in a
throwaway Ubuntu 24.04 container running systemd (Docker needed; nothing else
on the host is touched). It runs `install.sh` and `add-account.sh` for real,
then checks the refusal paths, each gadget's sandbox and file access, the
polkit limits, and a full gateway round trip against a fake Telegram API (47
checks, about a minute). Pass `--sdk-src DIR` to use a local SDK checkout
instead of cloning it. The container runs `--privileged` because systemd
needs that to set up the units' sandboxing.
