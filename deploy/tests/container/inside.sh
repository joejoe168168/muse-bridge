#!/usr/bin/env bash
# shellcheck disable=SC2016,SC2317,SC2329  # helpers run via check/trap; sh -c bodies are single-quoted on purpose
# Runs inside the test container (as root) after install.sh: adds three
# accounts with fake pairings, then checks the refusal paths, the gadget
# sandbox, file access and the polkit limits. Prints ok/FAIL lines.
set -uo pipefail

ADD=/opt/tg-muse-gateway/deploy/add-account.sh
fails=0
check() {  # check DESCRIPTION COMMAND...
    local desc="$1"; shift
    if "$@" >/dev/null 2>&1; then echo "ok   $desc"; else echo "FAIL $desc"; fails=$((fails + 1)); fi
}
fails_with() {  # fails_with DESCRIPTION COMMAND...: the command must fail
    local desc="$1"; shift
    if "$@" >/dev/null 2>&1; then echo "FAIL $desc"; fails=$((fails + 1)); else echo "ok   $desc"; fi
}

# --- Fake pairings, accounts ---------------------------------------------------
token="mgst_$(printf 'A%.0s' $(seq 42))Q"
mkdir -p /root/pairings
for n in alpha beta gamma alt; do
    mkdir -p "/root/pairings/$n"
    printf '{"mac": "02:00:00:00:00:%02x"}\n' "${#n}" > "/root/pairings/$n/identity.json"
    printf '{"noise_host": "hatch.metaaivm.com", "node_id": "gadget-%s", "access_token": "fake-access", "refresh_token": "fake-refresh"}\n' "$n" > "/root/pairings/$n/pairing.json"
    printf '%s\n' "$token" > "/root/pairings/$n/sdk_token"
    tar -C "/root/pairings/$n" -cf "/root/pairings/$n.tar" identity.json pairing.json sdk_token
done

check "add alpha (owner only)" \
    env TG_BOT_TOKEN="$TOKEN_ALPHA" "$ADD" alpha --pairing /root/pairings/alpha.tar --no-test
check "add beta (only user 222)" \
    env TG_BOT_TOKEN="$TOKEN_BETA" "$ADD" beta --pairing /root/pairings/beta.tar --allow-user 222 --only --no-test
check "add gamma (owner + 333)" \
    env TG_BOT_TOKEN="$TOKEN_GAMMA" "$ADD" gamma --pairing /root/pairings/gamma.tar --allow-user 333 --no-test

sum="$(sha256sum /etc/tg-muse-gateway/config.json)"
fails_with "duplicate bot token is refused" \
    env TG_BOT_TOKEN="$TOKEN_ALPHA" "$ADD" delta --no-pairing
fails_with "...and leaves no account behind" id muse-delta
fails_with "malformed bot token is refused" env TG_BOT_TOKEN=nope "$ADD" delta --no-pairing
fails_with "a different pairing over alpha is refused without --force" \
    env TG_BOT_TOKEN="$TOKEN_ALPHA" "$ADD" alpha --pairing /root/pairings/alt.tar --replace --no-test
check "config unchanged by refused adds" sh -c "echo '$sum' | sha256sum -c"
check "config is root:tg-muse 0640" sh -c '[ "$(stat -c %a:%U:%G /etc/tg-muse-gateway/config.json)" = 640:root:tg-muse ]'
check "pairing files are root 0600" sh -c '[ "$(stat -c %a:%U /var/lib/musegadget-alpha/pairing.json)" = 600:root ]'
check "tg-muse is in every muse-NAME group" sh -c 'id -nG tg-muse | grep -qw muse-alpha && id -nG tg-muse | grep -qw muse-gamma'

# --- Gadget sandbox ------------------------------------------------------------
mkdir -p /data /home/someone
echo "dropbox secret" > /data/secret.txt
echo "home secret" > /home/someone/secret.txt
install -m 0640 -o tg-muse -g muse-alpha /dev/null /var/lib/tg-muse-inbox/alpha/doc.txt
echo "hello from telegram" > /var/lib/tg-muse-inbox/alpha/doc.txt
install -m 0640 -o tg-muse -g muse-beta /dev/null /var/lib/tg-muse-inbox/beta/other.txt
echo "beta private" > /var/lib/tg-muse-inbox/beta/other.txt

systemctl start musegadget@alpha.service
for _ in $(seq 1 30); do [ -S /run/musegadget-alpha/musegadget.sock ] && break; sleep 1; done
PID="$(systemctl show -p MainPID --value musegadget@alpha.service)"
check "chat-only gadget runs and serves its socket" test -S /run/musegadget-alpha/musegadget.sock
check "socket is root:muse-alpha 0660" \
    sh -c '[ "$(stat -c %a:%U:%G /run/musegadget-alpha/musegadget.sock)" = 660:root:muse-alpha ]'
check "gadget log names the chat-only policy" \
    sh -c 'journalctl -u musegadget@alpha -o cat | grep -q "chat-only musegadget"'

ns() { nsenter -t "$PID" -m -- "$@"; }
empty() { [ -z "$(ns ls -A "$1" 2>/dev/null)" ]; }
check "gadget sees no /data" empty /data
check "gadget sees no /home" empty /home
check "gadget sees no gateway config (bot tokens)" empty /etc/tg-muse-gateway
check "gadget sees only its own inbox" sh -c '[ "$(nsenter -t '"$PID"' -m -- ls /var/lib/tg-muse-inbox)" = alpha ]'
fails_with "gadget cannot write the system" ns touch /etc/x
fails_with "gadget cannot write its inbox" ns touch /var/lib/tg-muse-inbox/alpha/x

read_as() {  # read_as USER PATH: the SDK's own file reader, inside the sandbox
    printf '{"op":"read","path":"%s","offset":0}' "$2" \
        | ns setpriv --reuid="$1" --regid="$1" --init-groups \
            /opt/tg-muse-gateway/venv/bin/python -I -m musegadget.fileops \
        | python3 -c 'import json,sys; sys.exit(0 if json.load(sys.stdin).get("ok") else 1)'
}
check "muse-alpha reads a file sent to its bot" read_as muse-alpha /var/lib/tg-muse-inbox/alpha/doc.txt
fails_with "muse-alpha cannot read beta's inbox" read_as muse-alpha /var/lib/tg-muse-inbox/beta/other.txt
fails_with "muse-alpha cannot read /data" read_as muse-alpha /data/secret.txt
fails_with "muse-alpha cannot read /etc/shadow" read_as muse-alpha /etc/shadow
fails_with "muse-alpha cannot read its own pairing" read_as muse-alpha /var/lib/musegadget-alpha/pairing.json

# --- polkit and account limits --------------------------------------------------
as_gw() { runuser -u tg-muse -- systemctl --no-ask-password "$@"; }
check "tg-muse may start musegadget@beta" as_gw start musegadget@beta.service
check "tg-muse may stop musegadget@beta" as_gw stop musegadget@beta.service
fails_with "tg-muse may not stop polkit" as_gw stop polkit.service
fails_with "tg-muse may not restart its own gateway" as_gw restart tg-muse-gateway.service
fails_with "tg-muse may not enable units" as_gw enable musegadget@beta.service
as_gw start musegadget@nosuch.service >/dev/null 2>&1
check "an unknown instance is skipped (no pairing)" \
    sh -c '[ "$(systemctl show -p ConditionResult --value musegadget@nosuch.service)" = no ]'
fails_with "...and gets no state folder" test -e /var/lib/musegadget-nosuch
fails_with "tg-muse cannot read pairings" runuser -u tg-muse -- cat /var/lib/musegadget-alpha/pairing.json
fails_with "muse-alpha cannot read the bot tokens" runuser -u muse-alpha -- cat /etc/tg-muse-gateway/config.json

# Gamma gets the test-only fake gadget for the round-trip test (drive.py).
mkdir -p /etc/systemd/system/musegadget@gamma.service.d
printf '[Service]\nExecStart=\nExecStart=/usr/bin/python3 -I /src/deploy/tests/container/fakegadget.py\n' \
    > /etc/systemd/system/musegadget@gamma.service.d/test-fake.conf
systemctl daemon-reload

exit $((fails > 0))
