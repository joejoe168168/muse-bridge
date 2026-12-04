#!/usr/bin/env python3
"""Zero-token out-of-band stall / platform-approval hint observer (Phase 3).

Inspired by twiceyuan/muse-telegram-connector's stuck_watchdog.py:
Watches state/<chat_id>[-t<tid>].json for a specific incoming message. If the
message remains unhandled past --threshold seconds (e.g. Muse paused on a
platform-level approval prompt in the host app), posts ONE conditional hint
into the exact same chat/topic using an idempotency key, then exits cleanly
once handled or --max-secs expires. Zero LLM tokens.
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
DEFAULT_HINT = (
    "⏳ 这条处理得有点久了，我还在处理中。"
    "如果 Muse 客户端里有系统权限确认弹窗在等你，去点一下就会继续。"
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


def wait_slice(state_path, key, secs):
    end = time.time() + secs
    while time.time() < end:
        if is_handled(state_path, key):
            return True
        time.sleep(min(0.5, max(0.05, end - time.time())))
    return is_handled(state_path, key)


def main():
    ap = argparse.ArgumentParser(description="Out-of-band stall / approval hint watchdog")
    ap.add_argument("--chat-id", required=True)
    ap.add_argument("--message-id", required=True)
    ap.add_argument("--thread-id", default=None)
    ap.add_argument("--threshold", type=float, default=180.0)
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--max-secs", type=float, default=3600.0)
    ap.add_argument("--hint", default=DEFAULT_HINT)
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
    safe_key = f"stuck_{args.chat_id}_{tid or 'main'}_{args.message_id}".replace("-", "m")
    lock_path = os.path.join(keeper_dir, f"{safe_key}.lock")

    with open(lock_path, "a+", encoding="utf-8") as lfh:
        try:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0

        started = time.time()
        deadline = started + args.max_secs
        hinted = False
        while time.time() < deadline:
            if not hinted:
                remain = started + args.threshold - time.time()
                if remain > 0:
                    if wait_slice(state_path, key, min(remain, args.interval)):
                        return 0
                    continue
                if is_handled(state_path, key):
                    return 0
                cmd = [
                    "python3", args.helper, "send-message",
                    "--chat-id", str(args.chat_id),
                    "--reply-to-message-id", str(args.message_id),
                    "--idempotency-key", f"stuck:{args.chat_id}:{args.message_id}",
                    "--text", args.hint,
                ]
                if tid is not None:
                    cmd += ["--message-thread-id", str(tid)]
                try:
                    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
                except Exception:
                    pass
                hinted = True
            if wait_slice(state_path, key, args.interval):
                return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
