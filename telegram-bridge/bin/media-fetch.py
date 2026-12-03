#!/usr/bin/env python3
"""Standardized inbound media fetcher for telegram-muse-bridge.

Downloads photo/voice/document/video/audio attachments into a dated workspace
folder (cleaned automatically by prune-media.sh) and returns a structured JSON
descriptor with processing hints for Muse.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))
DEFAULT_MEDIA_DIR = os.path.expanduser("~/workspace/telegram-bridge/media")
DEFAULT_HELPER = os.path.expanduser(
    "~/workspace/custom-connectors/custom.telegram-bot/bin/telegram_bot.py"
)

HINTS = {
    "photo": "Inspect the downloaded image directly before replying.",
    "voice": "Transcribe audio with an available local/API STT tool; if none exists, keep the saved path and inform the user honestly.",
    "audio": "Inspect audio metadata or transcribe if requested.",
    "document": "Read/parse the downloaded document according to its extension.",
    "video": "Inspect metadata or extract keyframes/audio if analysis is requested.",
    "video_note": "Treat as short video message; transcribe audio or sample frames as needed.",
}


def _safe_name(name):
    base = os.path.basename(name or "").strip()
    return re.sub(r"[^A-Za-z0-9._-]+", "_", base)[:80]


def main():
    ap = argparse.ArgumentParser(description="Download inbound Telegram media with metadata")
    ap.add_argument("--file-id", required=True)
    ap.add_argument("--kind", choices=list(HINTS.keys()), default="document")
    ap.add_argument("--message-id", default="0")
    ap.add_argument("--file-name", default="")
    ap.add_argument("--media-dir", default=DEFAULT_MEDIA_DIR)
    ap.add_argument("--helper", default=DEFAULT_HELPER)
    args = ap.parse_args()

    day = datetime.now(CST).strftime("%Y-%m-%d")
    day_dir = os.path.join(args.media_dir, day)
    os.makedirs(day_dir, exist_ok=True)
    try:
        os.chmod(day_dir, 0o700)
    except OSError:
        pass

    ext_defaults = {
        "photo": ".jpg",
        "voice": ".ogg",
        "audio": ".mp3",
        "video": ".mp4",
        "video_note": ".mp4",
        "document": ".bin",
    }
    safe = _safe_name(args.file_name)
    if not safe:
        safe = f"{args.kind}_{args.message_id}{ext_defaults[args.kind]}"
    else:
        safe = f"{args.message_id}_{safe}"
    out_path = os.path.join(day_dir, safe)

    proc = subprocess.run(
        ["python3", args.helper, "download-file", "--file-id", args.file_id, "--out", out_path],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        print(json.dumps({"ok": False, "error": proc.stderr.strip() or proc.stdout.strip()}))
        return 1

    res = json.loads(proc.stdout)
    res.update({
        "kind": args.kind,
        "local_path": out_path,
        "hint": HINTS[args.kind],
    })
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
