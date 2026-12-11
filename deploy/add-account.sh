#!/usr/bin/env bash
# Add one Muse account / Telegram bot to an installed gateway.
#
#   sudo add-account.sh alpha --pairing alpha.tar
#   sudo add-account.sh beta  --pairing beta.tar --allow-user 222333444
#   sudo add-account.sh gamma --pairing gamma.tar --allow-user 555 --only
#
# Creates the run-as account muse-NAME (no login, no home), imports the pairing
# made on the Bluetooth machine into /var/lib/musegadget-NAME, creates the
# bot's inbox folder, asks for the bot token (input hidden) and adds the bot to
# /etc/tg-muse-gateway/config.json. Then it starts musegadget@NAME once to
# check it reaches Muse, and stops it again (the gateway wakes it on demand).
#
# --dry-run prints the steps without changing the system.
set -euo pipefail

PREFIX=/opt/tg-muse-gateway
CONF=/etc/tg-muse-gateway/config.json
INBOX_DIR=/var/lib/tg-muse-inbox
GW_USER=tg-muse

usage() {
    cat <<EOF
Usage: sudo $0 NAME --pairing FILE.tar|FOLDER [options]

  NAME               account name: 1-24 of a-z 0-9 _ -  (e.g. alpha, work2)
  --pairing SRC      tar file or folder with identity.json, pairing.json and
                     sdk_token from the pairing machine
  --no-pairing       set the account up now and import the pairing later
  --allow-user ID    another Telegram user ID this bot answers (repeatable)
  --only             answer only the --allow-user IDs, not the owner IDs
  --replace          change an account that is already configured
  --force            replace a different pairing already on this server
  --no-test          don't start the gadget to check it reaches Muse
  --dry-run          print the steps, change nothing
EOF
}

NAME=""
PAIRING=""
NO_PAIRING=0
ALLOW=()
ONLY=0
REPLACE=0
FORCE=0
TEST=1
DRY_RUN=0
while [ $# -gt 0 ]; do
    case "$1" in
        --pairing) PAIRING="${2:?--pairing needs a file}"; shift 2 ;;
        --no-pairing) NO_PAIRING=1; shift ;;
        --allow-user) ALLOW+=("${2:?--allow-user needs an ID}"); shift 2 ;;
        --only) ONLY=1; shift ;;
        --replace) REPLACE=1; shift ;;
        --force) FORCE=1; shift ;;
        --no-test) TEST=0; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help) usage; exit 0 ;;
        -*) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
        *) [ -z "$NAME" ] || { echo "Only one NAME" >&2; exit 2; }; NAME="$1"; shift ;;
    esac
done

say() { printf '==> %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
run() {
    if [ "$DRY_RUN" = 1 ]; then
        printf '+ %s\n' "$*"
    else
        "$@"
    fi
}

[[ "$NAME" =~ ^[a-z0-9][a-z0-9_-]{0,23}$ ]] || { usage >&2; die "give a NAME of 1-24 characters a-z 0-9 _ -"; }
if [ -z "$PAIRING" ] && [ "$NO_PAIRING" = 0 ]; then
    die "give --pairing FILE.tar (or --no-pairing to import it later)"
fi
if [ -n "$PAIRING" ] && [ ! -e "$PAIRING" ]; then
    die "$PAIRING does not exist"
fi
for id in "${ALLOW[@]}"; do
    [[ "$id" =~ ^[0-9]{1,20}$ ]] || die "--allow-user $id is not a numeric Telegram user ID"
done
if [ "$ONLY" = 1 ] && [ "${#ALLOW[@]}" -eq 0 ]; then
    die "--only needs at least one --allow-user, or the bot would answer nobody"
fi
if [ "$DRY_RUN" = 0 ]; then
    [ "$(id -u)" -eq 0 ] || die "run as root (sudo $0 ...), or add --dry-run to preview"
    if ! id -u "$GW_USER" >/dev/null 2>&1 || [ ! -f "$CONF" ] \
            || [ ! -f /etc/systemd/system/musegadget@.service ]; then
        die "run deploy/install.sh first"
    fi
    # One add at a time: two adds that validate against the same config would
    # each replace it, and the last one would silently drop the other's bot.
    exec 9>/run/tg-muse-add-account.lock
    flock -n 9 || die "another add-account.sh is running; try again when it has finished"
fi

RUN_AS="muse-$NAME"
STATE="/var/lib/musegadget-$NAME"
ADMIN=(python3 -I "$PREFIX/deploy/tgmuse_admin.py")

# Ask for the token first, so a typo doesn't leave a half-made account.
token=""
if [ "$DRY_RUN" = 0 ]; then
    if [ -n "${TG_BOT_TOKEN:-}" ]; then
        token="$TG_BOT_TOKEN"
    elif [ -r /dev/tty ]; then
        printf 'Bot token for %s from @BotFather (input hidden): ' "$NAME" > /dev/tty
        IFS= read -rs token < /dev/tty
        printf '\n' > /dev/tty
    fi
    [[ "$token" =~ ^[0-9]{5,16}:[A-Za-z0-9_-]{30,64}$ ]] \
        || die "that does not look like a bot token (digits:letters); nothing was changed"
fi

# Validate everything that can be wrong before creating anything.
add_args=(add-account --config "$CONF" --name "$NAME")
for id in "${ALLOW[@]}"; do
    add_args+=(--allow-user "$id")
done
[ "$ONLY" = 1 ] && add_args+=(--only)
[ "$REPLACE" = 1 ] && add_args+=(--replace)
force_arg=()
[ "$FORCE" = 1 ] && force_arg=(--force)
if [ "$DRY_RUN" = 0 ]; then
    say "Checking the bot token, IDs and pairing"
    printf '%s\n' "$token" | "${ADMIN[@]}" "${add_args[@]}" --check-only \
        || die "nothing was changed"
    if [ -n "$PAIRING" ]; then
        "${ADMIN[@]}" import-pairing --from "$PAIRING" --state-dir "$STATE" "${force_arg[@]}" --check-only \
            || die "nothing was changed"
    fi
fi

say "Run-as account $RUN_AS"
if id -u "$RUN_AS" >/dev/null 2>&1; then
    echo "    exists"
else
    run useradd --system --user-group --no-create-home --home-dir /nonexistent \
        --shell /usr/sbin/nologin "$RUN_AS"
fi
# The gateway reaches this gadget's socket and inbox through the group.
run usermod -a -G "$RUN_AS" "$GW_USER"

if [ -n "$PAIRING" ]; then
    say "Pairing -> $STATE"
    run "${ADMIN[@]}" import-pairing --from "$PAIRING" --state-dir "$STATE" "${force_arg[@]}"
fi

say "Inbox $INBOX_DIR/$NAME (readable by $RUN_AS only)"
run install -d -m 0750 -o "$GW_USER" -g "$RUN_AS" "$INBOX_DIR/$NAME"

say "Bot in $CONF"
if [ "$DRY_RUN" = 1 ]; then
    printf '+ %s  (bot token on stdin)\n' "${ADMIN[*]} ${add_args[*]}"
else
    printf '%s\n' "$token" | "${ADMIN[@]}" "${add_args[@]}"
fi
token=""

probe_failed=0
if [ -n "$PAIRING" ] && [ "$TEST" = 1 ]; then
    say "Checking that musegadget@$NAME reaches Muse"
    run systemctl start "musegadget@$NAME.service"
    if [ "$DRY_RUN" = 0 ]; then
        if muse="$("${ADMIN[@]}" probe --socket "/run/musegadget-$NAME/musegadget.sock" --timeout 90)"; then
            echo "    connected to Muse: $muse"
        else
            echo "    not connected; see: journalctl -u musegadget@$NAME -n 50" >&2
            probe_failed=1
        fi
    fi
    run systemctl stop "musegadget@$NAME.service"
fi

say "Restarting the gateway if it is running"
run systemctl try-restart tg-muse-gateway.service
run python3 -E -s "$PREFIX/gadget-gateway/tg_muse_ondemand_gateway.py" --config "$CONF" --check

if [ "$probe_failed" = 1 ]; then
    cat >&2 <<EOF

The bot was added, but musegadget@$NAME did not reach Muse, so it can't answer yet.
Check the pairing (journalctl -u musegadget@$NAME -n 50), then rerun with --replace.
EOF
    exit 3
fi

cat <<EOF

Done. Send your bot a message in Telegram; the first one wakes the gadget.
If the gateway isn't running yet: sudo systemctl enable --now tg-muse-gateway
EOF
