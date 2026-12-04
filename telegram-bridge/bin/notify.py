#!/usr/bin/env python3
"""Proactive notification / push CLI for telegram-muse-bridge.

Lets Meta Muse background tasks, long-running main sessions, watchdogs, or
external scripts proactively push task completions, alerts, and reminders
to Telegram without manually tracking chat_id / thread_id / formatting.

Usage:
  notify.py --level info|done|warn|critical --title "Task Done" --text "Details..."
            [--chat-id <id>] [--thread-id <tid>] [--dedupe-key <key>]
            [--file <path> | --photo <path> | --video <path>]
            [--config <path>] [--helper <path>] [--force]
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))
DEFAULT_CONFIG = os.path.expanduser("~/workspace/telegram-bridge/config.json")
DEFAULT_HELPER = os.path.expanduser(
    "~/workspace/custom-connectors/custom.telegram-bot/bin/telegram_bot.py"
)

LEVEL_ICONS = {
    "info": "ℹ️",
    "done": "✅",
    "warn": "⚠️",
    "critical": "🚨",
}


def _in_quiet_hours(quiet_spec, now_dt=None):
    """Check if current local HH:MM falls inside 'HH:MM-HH:MM' (supports midnight wrap)."""
    if not quiet_spec or "-" not in str(quiet_spec):
        return False
    try:
        start_s, end_s = [p.strip() for p in str(quiet_spec).split("-", 1)]
        sh, sm = [int(x) for x in start_s.split(":")]
        eh, em = [int(x) for x in end_s.split(":")]
    except ValueError:
        return False
    now_dt = now_dt or datetime.now(CST)
    cur = now_dt.hour * 60 + now_dt.minute
    start = sh * 60 + sm
    end = eh * 60 + em
    if start == end:
        return False
    if start < end:
        return start <= cur < end
    return cur >= start or cur < end


def _load_cfg(path):
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def main():
    ap = argparse.ArgumentParser(description="Proactive Telegram push notifier for Muse")
    ap.add_argument("--level", choices=["info", "done", "warn", "critical"], default="info")
    ap.add_argument("--title", default="")
    ap.add_argument("--text", required=True)
    ap.add_argument("--chat-id", default=None)
    ap.add_argument("--thread-id", type=int, default=None)
    ap.add_argument("--dedupe-key", default=None)
    ap.add_argument("--file", dest="file_path", default=None)
    ap.add_argument("--photo", dest="photo_path", default=None)
    ap.add_argument("--video", dest="video_path", default=None)
    ap.add_argument("--force", action="store_true", help="bypass quiet_hours")
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--helper", default=DEFAULT_HELPER)
    args = ap.parse_args()

    cfg = _load_cfg(args.config)
    ncfg = cfg.get("notifications") or {}

    chat_id = args.chat_id or ncfg.get("default_chat_id")
    if not chat_id:
        print(json.dumps({"ok": False, "error": "no chat_id provided and notifications.default_chat_id is unset"}))
        return 2

    thread_id = args.thread_id
    if thread_id is None and ncfg.get("default_thread_id") not in (None, "", "null"):
        thread_id = int(ncfg["default_thread_id"])

    quiet_hours = ncfg.get("quiet_hours") or ""
    if not args.force and args.level != "critical" and _in_quiet_hours(quiet_hours):
        print(json.dumps({"ok": True, "suppressed": True, "reason": f"quiet_hours ({quiet_hours})"}))
        return 0

    icon = LEVEL_ICONS[args.level]
    prefix = (cfg.get("response_prefix") or "").strip()
    header = f"{icon} **{args.title}**" if args.title else icon
    body = f"{header}\n\n{args.text}" if args.title else f"{icon} {args.text}"
    if prefix:
        body = f"{prefix} {body}"

    cmd = ["python3", args.helper, "send-message", "--chat-id", str(chat_id), "--markdown", "--text", body]
    if thread_id is not None:
        cmd += ["--message-thread-id", str(thread_id)]
    if args.dedupe_key:
        cmd += ["--idempotency-key", f"notify:{args.dedupe_key}"]

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        print(json.dumps({"ok": False, "error": proc.stderr.strip() or proc.stdout.strip()}))
        return 1

    res = {"ok": True, "text_result": json.loads(proc.stdout)}

    # Optional media attachment push
    media_ops = [
        ("send-file", args.file_path),
        ("send-photo-file", args.photo_path),
        ("send-video-file", args.video_path),
    ]
    for subcmd, mpath in media_ops:
        if not mpath:
            continue
        mcmd = ["python3", args.helper, subcmd, "--chat-id", str(chat_id), "--path", mpath]
        if thread_id is not None:
            mcmd += ["--message-thread-id", str(thread_id)]
        if args.title:
            mcmd += ["--caption", f"{icon} {args.title}"]
        mp = subprocess.run(mcmd, capture_output=True, text=True)
        res[subcmd] = json.loads(mp.stdout) if mp.returncode == 0 else {"ok": False, "error": mp.stderr.strip()}

    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
