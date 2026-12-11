#!/usr/bin/env bash
# Install the multi-account Telegram <-> Muse gateway on a Linux server.
#
#   sudo deploy/install.sh --owner-id 123456789
#
# What it does (and nothing else):
#   * creates the system account tg-muse (runs the gateway, no login, no home);
#   * copies the gateway and deploy files to /opt/tg-muse-gateway;
#   * installs Meta's muse-gadget-sdk at a pinned commit into its own venv,
#     /opt/tg-muse-gateway/venv (websockets from Meta's hash-locked list,
#     cryptography from the distribution);
#   * installs musegadget@.service, tg-muse-gateway.service and a polkit rule
#     that lets tg-muse start/stop musegadget@NAME.service only;
#   * writes /etc/tg-muse-gateway/config.json (root:tg-muse 0640) if missing.
#
# It does not enable or start anything. Add each Muse account with
# deploy/add-account.sh, then: systemctl enable --now tg-muse-gateway
#
# --dry-run prints every step without changing the system.
set -euo pipefail

SDK_REPO="https://github.com/facebookincubator/muse-gadget-sdk"
SDK_COMMIT="83e5d88501520f8a19561782234369e4b00ef87e"
SDK_SRC=""
DRY_RUN=0
OWNER_IDS=()

PREFIX=/opt/tg-muse-gateway
CONF_DIR=/etc/tg-muse-gateway
INBOX_DIR=/var/lib/tg-muse-inbox
GW_USER=tg-muse
UNIT_DIR=/etc/systemd/system
POLKIT_DIR=/etc/polkit-1/rules.d

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(dirname "$HERE")"

usage() {
    cat <<EOF
Usage: sudo $0 --owner-id TELEGRAM_USER_ID [options]

  --owner-id ID     your numeric Telegram user ID (repeatable); every bot
                    answers these IDs unless an account opts out
  --sdk-src DIR     use a local muse-gadget-sdk checkout instead of cloning
                    (it must contain commit $SDK_COMMIT)
  --dry-run         print the steps, change nothing
  -h, --help        this help
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --owner-id) OWNER_IDS+=("${2:?--owner-id needs a value}"); shift 2 ;;
        --sdk-src) SDK_SRC="${2:?--sdk-src needs a folder}"; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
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

# --- Preflight -------------------------------------------------------------
if [ "$DRY_RUN" = 0 ] && [ "$(id -u)" -ne 0 ]; then
    die "run as root (sudo $0 ...), or add --dry-run to preview"
fi
[ "$(uname -s)" = Linux ] || die "Linux only"
command -v systemctl >/dev/null || die "systemd is required"
command -v python3 >/dev/null || die "python3 is required"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
    || die "Python 3.10 or newer is required"
python3 -c 'import venv, ensurepip' 2>/dev/null \
    || die "python3-venv is missing: apt install python3-venv"
python3 -c 'import cryptography' 2>/dev/null \
    || die "python3-cryptography is missing: apt install python3-cryptography"
if [ -z "$SDK_SRC" ]; then
    command -v git >/dev/null || die "git is required (or pass --sdk-src)"
fi
if command -v pkaction >/dev/null; then
    pk_version="$(pkaction --version 2>/dev/null | awk '{print $NF}')"
    case "$pk_version" in
        0.10[0-5]|0.10[0-5].*|0.9*)
            die "polkit $pk_version ignores .rules files; this setup needs polkit 0.106+ (Ubuntu 23.04+, Debian 12+)" ;;
    esac
else
    die "polkit is required: apt install polkitd"
fi
for f in "$REPO/gadget-gateway/tg_muse_ondemand_gateway.py" "$HERE/chatonly_gadget.py" \
         "$HERE/systemd/musegadget@.service" "$HERE/polkit/50-tg-muse-gateway.rules"; do
    [ -f "$f" ] || die "missing $f; run this from a full checkout"
done

if [ ${#OWNER_IDS[@]} -eq 0 ] && [ ! -f "$CONF_DIR/config.json" ]; then
    die "give your numeric Telegram user ID with --owner-id (message @userinfobot to see it)"
fi
for id in "${OWNER_IDS[@]}"; do
    [[ "$id" =~ ^-?[0-9]{1,20}$ ]] || die "--owner-id must be numeric, not $id"
done

# --- Service account ---------------------------------------------------------
say "Service account $GW_USER"
if id -u "$GW_USER" >/dev/null 2>&1; then
    echo "    exists"
else
    run useradd --system --user-group --no-create-home --home-dir /nonexistent \
        --shell /usr/sbin/nologin "$GW_USER"
fi

# --- Application files -------------------------------------------------------
say "Gateway files -> $PREFIX"
run install -d -m 0755 -o root -g root "$PREFIX" "$PREFIX/gadget-gateway" "$PREFIX/deploy" \
    "$PREFIX/custom-connectors/custom.telegram-bot/bin"
for f in tg_muse_ondemand_gateway.py muse_delivery.py muse_turn_driver.py config.template.json; do
    run install -m 0644 -o root -g root "$REPO/gadget-gateway/$f" "$PREFIX/gadget-gateway/$f"
done
run install -m 0644 -o root -g root "$REPO/custom-connectors/custom.telegram-bot/bin/telegram_bot.py" \
    "$PREFIX/custom-connectors/custom.telegram-bot/bin/telegram_bot.py"
for f in chatonly_gadget.py tgmuse_admin.py README.md; do
    run install -m 0644 -o root -g root "$HERE/$f" "$PREFIX/deploy/$f"
done
for f in install.sh add-account.sh; do
    run install -m 0755 -o root -g root "$HERE/$f" "$PREFIX/deploy/$f"
done
if [ -f "$REPO/LICENSE" ]; then
    run install -m 0644 -o root -g root "$REPO/LICENSE" "$PREFIX/LICENSE"
fi

# --- Muse Gadget SDK -----------------------------------------------------------
SDK_DEST="$PREFIX/vendor/muse-gadget-sdk"
SDK_MARK="$SDK_DEST/.pinned-commit"
say "Muse Gadget SDK $SDK_COMMIT -> $SDK_DEST"

# Copy exactly the pinned commit's files (git archive), never a working tree.
# A local checkout usually belongs to the invoking user, not root: trust it for
# these commands only, or git stops with "dubious ownership".
export_sdk() {  # export_sdk REPO_DIR
    local repo="$1"
    git -c safe.directory="$repo" -C "$repo" cat-file -e "$SDK_COMMIT^{commit}" 2>/dev/null \
        || die "$repo does not contain commit $SDK_COMMIT (git fetch there, or omit --sdk-src)"
    if [ "$DRY_RUN" = 1 ]; then
        printf '+ git -C %s archive %s | tar -x -C %s\n' "$repo" "$SDK_COMMIT" "$SDK_DEST"
        return
    fi
    rm -rf "$SDK_DEST"
    install -d -m 0755 "$SDK_DEST"
    git -c safe.directory="$repo" -C "$repo" archive --format=tar "$SDK_COMMIT" \
        | tar -x -C "$SDK_DEST" --no-same-owner
    printf '%s\n' "$SDK_COMMIT" > "$SDK_MARK"
}

if [ "$(cat "$SDK_MARK" 2>/dev/null || true)" = "$SDK_COMMIT" ]; then
    echo "    already at the pinned commit"
elif [ -n "$SDK_SRC" ]; then
    export_sdk "$(cd "$SDK_SRC" && pwd -P)"
else
    tmp_clone="$(mktemp -d)"
    trap 'rm -rf "$tmp_clone"' EXIT
    if [ "$DRY_RUN" = 1 ]; then
        printf '+ git clone --filter=blob:none %s %s\n' "$SDK_REPO" "$tmp_clone"
        printf '+ git -C %s archive %s | tar -x -C %s\n' "$tmp_clone" "$SDK_COMMIT" "$SDK_DEST"
    else
        git clone --quiet --filter=blob:none --no-checkout "$SDK_REPO" "$tmp_clone"
        export_sdk "$tmp_clone"
    fi
fi
if [ "$DRY_RUN" = 0 ] && [ -d "$SDK_DEST" ]; then
    chmod -R u=rwX,go=rX "$SDK_DEST"   # the gadgets run Python from here as muse-NAME
fi

say "SDK venv -> $PREFIX/venv"
if [ ! -x "$PREFIX/venv/bin/python" ]; then
    # --system-site-packages: cryptography comes from the distribution, as in
    # Meta's own installer.
    run python3 -m venv --system-site-packages "$PREFIX/venv"
fi
run "$PREFIX/venv/bin/python" -m pip install --quiet --disable-pip-version-check --require-hashes \
    -r "$SDK_DEST/linux/src/musegadget/data/requirements.lock"
run "$PREFIX/venv/bin/python" -m pip install --quiet --disable-pip-version-check --no-deps \
    --force-reinstall "$SDK_DEST/linux"
run "$PREFIX/venv/bin/python" -I "$PREFIX/deploy/chatonly_gadget.py" --check

# --- systemd units and polkit rule --------------------------------------------
say "systemd units and polkit rule"
run install -m 0644 -o root -g root "$HERE/systemd/musegadget@.service" "$UNIT_DIR/musegadget@.service"
run install -m 0644 -o root -g root "$HERE/systemd/tg-muse-gateway.service" "$UNIT_DIR/tg-muse-gateway.service"
# Leave an existing rules.d as the distribution made it (Ubuntu: root:polkitd 0750).
if [ ! -d "$POLKIT_DIR" ]; then
    run install -d -m 0755 "$POLKIT_DIR"
fi
run install -m 0644 -o root -g root "$HERE/polkit/50-tg-muse-gateway.rules" "$POLKIT_DIR/50-tg-muse-gateway.rules"
run systemctl daemon-reload

# --- Config and folders --------------------------------------------------------
say "Config $CONF_DIR/config.json and inbox $INBOX_DIR"
run install -d -m 0750 -o root -g "$GW_USER" "$CONF_DIR"
run install -d -m 0755 -o "$GW_USER" -g "$GW_USER" "$INBOX_DIR"
owner_args=()
for id in "${OWNER_IDS[@]}"; do
    owner_args+=(--owner-id "$id")
done
run python3 -I "$PREFIX/deploy/tgmuse_admin.py" init-config --config "$CONF_DIR/config.json" "${owner_args[@]}"
if [ "$DRY_RUN" = 0 ]; then
    chown root:"$GW_USER" "$CONF_DIR/config.json"
    chmod 0640 "$CONF_DIR/config.json"
fi

cat <<EOF

Installed. Nothing is running yet.

Next, for each Muse account (see $PREFIX/deploy/README.md):
  1. pair a gadget on a machine with Bluetooth and copy its three files here;
  2. create its Telegram bot with @BotFather;
  3. sudo $PREFIX/deploy/add-account.sh NAME --pairing FILE.tar

Then start the gateway:
  sudo systemctl enable --now tg-muse-gateway
  journalctl -u tg-muse-gateway -f
EOF
