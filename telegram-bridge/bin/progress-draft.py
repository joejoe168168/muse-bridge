#!/usr/bin/env python3
"""Editable single-message progress draft helper for Telegram bridge.

Inspired by OpenClaw progress drafts: keeps one status message in place and
edits it as steps progress (✓ done / ▸ active / ▢ pending), avoiding noisy
stacks of "still working..." messages.

Usage:
  progress-draft.py start --chat-id <id> [--thread-id <tid>] --title <text> --step <s1> [--step <s2> ...]
      Sends the initial progress message and prints {"ok": true, "message_id": ...}.
  progress-draft.py update --chat-id <id> --message-id <mid> --title <text> --done <n> --step <s1> [--step <s2> ...]
      Marks the first <n> steps as done (✓), step <n> as active (▸), rest pending (▢).
  progress-draft.py finish --chat-id <id> --message-id <mid> --title <text> [--step <s1> ...]
      Marks all steps as done (✓).
"""
import argparse
import json
import os
import subprocess
import sys

DEFAULT_HELPER = os.path.expanduser(
    "~/workspace/custom-connectors/custom.telegram-bot/bin/telegram_bot.py"
)


def render_draft(title, steps, done_count, finished=False):
    lines = [f"⏳ {title}" if not finished else f"✅ {title}"]
    for idx, step in enumerate(steps):
        if finished or idx < done_count:
            icon = "✓"
        elif idx == done_count:
            icon = "▸"
        else:
            icon = "▢"
        lines.append(f"{icon} {step}")
    return "\n".join(lines)


def run_helper(helper, cmd_args):
    proc = subprocess.run(
        ["python3", helper] + cmd_args,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def main():
    ap = argparse.ArgumentParser(description="Telegram editable progress draft helper")
    ap.add_argument("--helper", default=DEFAULT_HELPER)
    sub = ap.add_subparsers(dest="action", required=True)

    p_start = sub.add_parser("start")
    p_start.add_argument("--chat-id", required=True)
    p_start.add_argument("--thread-id", type=int, default=None)
    p_start.add_argument("--title", required=True)
    p_start.add_argument("--step", action="append", default=[])

    p_upd = sub.add_parser("update")
    p_upd.add_argument("--chat-id", required=True)
    p_upd.add_argument("--message-id", type=int, required=True)
    p_upd.add_argument("--title", required=True)
    p_upd.add_argument("--done", type=int, default=0)
    p_upd.add_argument("--step", action="append", default=[])

    p_fin = sub.add_parser("finish")
    p_fin.add_argument("--chat-id", required=True)
    p_fin.add_argument("--message-id", type=int, required=True)
    p_fin.add_argument("--title", required=True)
    p_fin.add_argument("--step", action="append", default=[])

    args = ap.parse_args()

    if args.action == "start":
        text = render_draft(args.title, args.step, done_count=0, finished=False)
        cmd = ["send-message", "--chat-id", str(args.chat_id), "--text", text]
        if args.thread_id is not None:
            cmd += ["--message-thread-id", str(args.thread_id)]
        res = run_helper(args.helper, cmd)
        mid = (res.get("result") or {}).get("message_id") or res.get("message_id")
        print(json.dumps({"ok": bool(res.get("ok")), "message_id": mid}, ensure_ascii=False))
        return 0

    if args.action == "update":
        text = render_draft(args.title, args.step, done_count=args.done, finished=False)
        cmd = [
            "edit-message",
            "--chat-id", str(args.chat_id),
            "--message-id", str(args.message_id),
            "--text", text,
        ]
        res = run_helper(args.helper, cmd)
        print(json.dumps({"ok": bool(res.get("ok")), "message_id": args.message_id}, ensure_ascii=False))
        return 0

    if args.action == "finish":
        text = render_draft(args.title, args.step, done_count=len(args.step), finished=True)
        cmd = [
            "edit-message",
            "--chat-id", str(args.chat_id),
            "--message-id", str(args.message_id),
            "--text", text,
        ]
        res = run_helper(args.helper, cmd)
        print(json.dumps({"ok": bool(res.get("ok")), "message_id": args.message_id}, ensure_ascii=False))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
