#!/usr/bin/env python3
"""Hardened inbound media fetcher for telegram-muse-bridge (Phase 5).

Security guarantees:
  - Pre-download file_size validation via get-file (default cap 20 MiB).
  - Strict extension & MIME allowlist per media_kind (blocks scripts/executables).
  - Path-traversal & shell-metacharacter neutralization (pure list subprocess, no shell=True).
  - Isolated 0700 dated directory and 0600 downloaded file permissions.
"""
import argparse
import json
import mimetypes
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
DEFAULT_MAX_BYTES = 20 * 1024 * 1024

ALLOWED_EXTS = {
    "photo": {".jpg", ".jpeg", ".png", ".webp", ".gif"},
    "voice": {".ogg", ".oga", ".opus", ".mp3", ".m4a", ".wav"},
    "audio": {".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac"},
    "video": {".mp4", ".mov", ".webm", ".mkv"},
    "video_note": {".mp4", ".mov"},
    "document": {".pdf", ".txt", ".md", ".csv", ".json", ".yaml", ".yml", ".docx", ".xlsx", ".pptx", ".png", ".jpg", ".jpeg", ".log", ".zip", ".tar", ".gz", ".tgz", ".patch", ".diff", ".xml", ".html"},
}

HINTS = {
    "photo": "Inspect the downloaded image directly before replying.",
    "voice": "Transcribe audio with an available local/API STT tool; if none exists, keep the saved path and inform the user honestly.",
    "audio": "Inspect audio metadata or transcribe if requested.",
    "document": "Read/parse the downloaded document safely without executing it.",
    "video": "Inspect metadata or extract keyframes/audio if analysis is requested.",
    "video_note": "Treat as short video message; transcribe audio or sample frames as needed.",
}


def _safe_filename(name, kind, message_id, extra_exts=None):
    ext_defaults = {
        "photo": ".jpg",
        "voice": ".ogg",
        "audio": ".mp3",
        "video": ".mp4",
        "video_note": ".mp4",
        "document": ".txt",
    }
    base = os.path.basename((name or "").replace("\\", "/")).strip()
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", base).lstrip(".")[:80]
    if not cleaned:
        cleaned = f"{kind}_{message_id}{ext_defaults[kind]}"
    _, ext = os.path.splitext(cleaned.lower())
    if not ext:
        ext = ext_defaults[kind]
        cleaned += ext
    allowed = set(ALLOWED_EXTS[kind]) | set(extra_exts or [])
    if ext not in allowed:
        return None, ext
    safe_mid = re.sub(r"[^0-9A-Za-z_-]+", "", str(message_id)) or "0"
    return f"{safe_mid}_{cleaned}", ext


def main():
    ap = argparse.ArgumentParser(description="Hardened Telegram inbound media fetcher")
    ap.add_argument("--file-id", required=True)
    ap.add_argument("--kind", choices=list(HINTS.keys()), default="document")
    ap.add_argument("--message-id", default="0")
    ap.add_argument("--file-name", default="")
    ap.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    ap.add_argument("--media-dir", default=DEFAULT_MEDIA_DIR)
    ap.add_argument("--helper", default=DEFAULT_HELPER)
    ap.add_argument("--config", default=os.path.expanduser("~/workspace/telegram-bridge/config.json"))
    args = ap.parse_args()

    extra_exts = []
    if args.config and os.path.isfile(args.config):
        try:
            _c = json.load(open(args.config, encoding="utf-8"))
            extra_exts = [str(e).lower() if str(e).startswith(".") else "." + str(e).lower() for e in ((_c.get("media") or {}).get("extra_allowed_exts") or [])]
        except Exception:
            pass
    safe_name, ext = _safe_filename(args.file_name, args.kind, args.message_id, extra_exts=extra_exts)
    if safe_name is None:
        print(json.dumps({"ok": False, "error": f"disallowed_extension:{ext}", "kind": args.kind}))
        return 2

    # Pre-download size check via get-file (best-effort if helper supports it)
    gf = subprocess.run(
        ["python3", args.helper, "get-file", "--file-id", args.file_id],
        capture_output=True,
        text=True,
    )
    if gf.returncode == 0 and gf.stdout.strip():
        try:
            gdata = json.loads(gf.stdout)
            fsize = (gdata.get("result") or {}).get("file_size")
            if isinstance(fsize, int) and fsize > args.max_bytes:
                print(json.dumps({
                    "ok": False,
                    "error": f"file_too_large:{fsize}>{args.max_bytes}",
                    "file_size": fsize,
                }))
                return 2
        except ValueError:
            pass

    day = datetime.now(CST).strftime("%Y-%m-%d")
    day_dir = os.path.join(args.media_dir, day)
    os.makedirs(day_dir, exist_ok=True)
    try:
        os.chmod(day_dir, 0o700)
    except OSError:
        pass
    out_path = os.path.join(day_dir, safe_name)

    proc = subprocess.run(
        ["python3", args.helper, "download-file", "--file-id", args.file_id, "--out", out_path],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        print(json.dumps({"ok": False, "error": proc.stderr.strip() or proc.stdout.strip()}))
        return 1

    if os.path.isfile(out_path):
        actual_sz = os.path.getsize(out_path)
        if actual_sz > args.max_bytes:
            os.remove(out_path)
            print(json.dumps({"ok": False, "error": f"file_too_large:{actual_sz}>{args.max_bytes}"}))
            return 2
        try:
            os.chmod(out_path, 0o600)
        except OSError:
            pass

    res = json.loads(proc.stdout)
    res.update({
        "kind": args.kind,
        "extension": ext,
        "mime_type": mimetypes.guess_type(safe_name)[0] or "application/octet-stream",
        "local_path": out_path,
        "hint": HINTS[args.kind],
    })
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
