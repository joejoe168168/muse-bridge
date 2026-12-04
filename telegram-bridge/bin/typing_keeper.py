#!/usr/bin/env python3
"""Zero-token continuous Telegram 'typing...' keeper (Phase 3).

Inspired by twiceyuan/muse-telegram-connector's typing_keeper.py, upgraded for
telegram-muse-bridge with:
  - Full Forum Topic support (--thread-id -> --message-thread-id)
  - Reads per-chat/topic state/<chat_id>[-t<tid>].json handled_message_ids
  - Exclusive fcntl.flock per-message guard in queue/keepers/ (0700)
  - Best-effort only: never raises, exits immediately once handled or timed out.
"""
import argparse
import fcntl
import json
import os
import subprocess
import sys
import time

DEFAULT_BASE = os.path.expanduser("~/workspace/telegram-bridge")
DEFAULT_HELPER = os.path.expanduser(
    "~/workspace/custom-connectors/custom.telegram-bot/bin/telegram_bot.py"
)


def _state_file(base_dir, chat_id, thread_id):
    sdir = os.path.join(base_dir, "state")
    if thread_id is not None and str(thread_id).strip() not in ("", "null"):
        return os.path.join(sdir, f"{chat_id}-t{int(thread_id)}.json")
    return os.path.join(sdir, f"{chat_id}.json")


def is_handled(state_path, key):
    try:
        with open(state_path, encoding="utf-8") as fh:
            data = json.load(fh)
        return key in (data.get("handled_message_ids") or [])
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser(description="Continuous Telegram typing keeper")
    ap.add_argument("--chat-id", required=True)
    ap.add_argument("--message-id", required=True)
    ap.add_argument("--thread-id", default=None)
    ap.add_argument("--interval", type=float, default=4.0)
    ap.add_argument("--max-secs", type=float, default=300.0)
    ap.add_argument("--base-dir", default=os.environ.get("TELEGRAM_BRIDGE_DIR", DEFAULT_BASE))
    ap.add_argument("--helper", default=os.environ.get("TELEGRAM_BOT_HELPER", DEFAULT_HELPER))
    args = ap.parse_args()

    tid = None
    if args.thread_id is not None and str(args.thread_id).strip() not in ("", "null"):
        tid = int(args.thread_id)

    key = f"m:{args.chat_id}:{args.message_id}"
    state_path = _state_file(args.base_dir, args.chat_id, tid)

    keeper_dir = os.path.join(args.base_dir, "queue", "keepers")
    os.makedirs(keeper_dir, exist_ok=True)
    try:
        os.chmod(keeper_dir, 0o700)
    except OSError:
        pass
    safe_key = f"typing_{args.chat_id}_{tid or 'main'}_{args.message_id}".replace("-", "m")
    lock_path = os.path.join(keeper_dir, f"{safe_key}.lock")

    with open(lock_path, "a+", encoding="utf-8") as lfh:
        try:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0  # another keeper already active for this message

        cmd = ["python3", args.helper, "send-chat-action", "--chat-id", str(args.chat_id), "--action", "typing"]
        if tid is not None:
            cmd += ["--message-thread-id", str(tid)]

        deadline = time.time() + args.max_secs
        while time.time() < deadline:
            if is_handled(state_path, key):
                break
            try:
                subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            except Exception:
                pass
            end = min(deadline, time.time() + args.interval)
            while time.time() < end:
                if is_handled(state_path, key):
                    return 0
                time.sleep(min(0.4, max(0.05, end - time.time())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
