#!/usr/bin/env bash
# shellcheck disable=SC2317,SC2329  # helpers run via check/trap; cleanup runs via trap
# Full install test in a throwaway Ubuntu 24.04 container running systemd.
#
#   deploy/tests/container/run.sh [--sdk-src DIR] [--keep]
#
# Builds the image (Dockerfile here), starts it with systemd as PID 1, runs
# deploy/install.sh and add-account.sh for real, then checks the gadget
# sandbox, polkit limits, and a gateway round trip against a fake Telegram API
# (inside.sh, drive.py). Nothing touches the host except Docker.
#
# The container runs --privileged so that systemd can set up the units'
# sandboxing (mount namespaces, read-only paths). Needs network access for
# pip (websockets) and, without --sdk-src, GitHub.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"
IMAGE=tg-muse-install-test:24.04
NAME="tg-muse-install-test-$$"
SDK_SRC=""
KEEP=0
while [ $# -gt 0 ]; do
    case "$1" in
        --sdk-src) SDK_SRC="$(cd "${2:?}" && pwd)"; shift 2 ;;
        --keep) KEEP=1; shift ;;
        *) echo "usage: $0 [--sdk-src DIR] [--keep]" >&2; exit 2 ;;
    esac
done

cleanup() {
    if [ "$KEEP" = 1 ]; then
        echo "kept container $NAME (docker rm -f $NAME when done)"
    else
        docker rm -f "$NAME" >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT

echo "==> building $IMAGE"
docker build -q -t "$IMAGE" "$HERE" >/dev/null
mounts=(-v "$REPO:/src:ro")
install_args=(--owner-id 111)
if [ -n "$SDK_SRC" ]; then
    mounts+=(-v "$SDK_SRC:/sdk:ro")
    install_args+=(--sdk-src /sdk)
fi
docker run -d --name "$NAME" --hostname tgmuse-test --privileged --cgroupns=private \
    --tmpfs /run --tmpfs /run/lock "${mounts[@]}" "$IMAGE" >/dev/null
for _ in $(seq 1 60); do
    state="$(docker exec "$NAME" systemctl is-system-running 2>/dev/null || true)"
    case "$state" in running|degraded) break ;; esac
    sleep 1
done
echo "==> systemd in container: $state"

tokens=(-e "TOKEN_ALPHA=1000001:$(printf 'A%.0s' $(seq 35))"
        -e "TOKEN_BETA=1000002:$(printf 'B%.0s' $(seq 35))"
        -e "TOKEN_GAMMA=1000003:$(printf 'C%.0s' $(seq 35))")

echo "==> install.sh ${install_args[*]}"
docker exec "$NAME" bash /src/deploy/install.sh "${install_args[@]}" >/dev/null
echo "==> second install.sh run (must keep config and SDK)"
docker exec "$NAME" bash /src/deploy/install.sh | grep -E 'already at the pinned commit|left unchanged'

rc=0
echo "==> accounts, sandbox, polkit"
docker exec "${tokens[@]}" "$NAME" bash /src/deploy/tests/container/inside.sh || rc=1
echo "==> gateway round trip against a fake Telegram API"
docker exec "${tokens[@]}" "$NAME" python3 -u /src/deploy/tests/container/drive.py || rc=1

if [ "$rc" = 0 ]; then echo "PASS"; else echo "FAILED"; fi
exit "$rc"
