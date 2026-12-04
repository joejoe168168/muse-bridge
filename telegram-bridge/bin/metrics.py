#!/usr/bin/env python3
"""End-to-end hook latency metrics recorder & reporter.

Tracks real timings per handled Telegram message:
  - poll_lag_s:  landed_at - tg_date   (Telegram -> poll script landing)
  - wake_lag_s:  woken_at  - landed_at (queue wait -> worker wake)
  - reply_lag_s: replied_at - woken_at (worker execution -> reply sent)
  - e2e_s:       replied_at - tg_date  (full user-perceived latency)

Usage:
  metrics.py record --chat-id <id> --message-id <mid> --tg-date <ts>
                    --landed-at <ts> --woken-at <ts> [--replied-at <ts>] [--mode direct|escalated|warm]
  metrics.py summary [--window 100] [--metrics-file <path>]
"""
import argparse
import fcntl
import json
import os
import sys
import time

DEFAULT_METRICS = os.path.expanduser("~/workspace/telegram-bridge/queue/metrics.jsonl")
MAX_ENTRIES = 500


def _percentile(sorted_vals, pct):
    if not sorted_vals:
        return None
    idx = min(len(sorted_vals) - 1, max(0, int(round((pct / 100.0) * (len(sorted_vals) - 1)))))
    return round(sorted_vals[idx], 2)


def record_metric(path, entry):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    lock_path = path + ".lock"
    with open(lock_path, "a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            lines = []
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as fh:
                    lines = [ln for ln in fh.read().splitlines() if ln.strip()]
            lines.append(json.dumps(entry, ensure_ascii=False))
            lines = lines[-MAX_ENTRIES:]
            tmp = f"{path}.tmp.{os.getpid()}"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)


def summarize(path, window):
    if not os.path.isfile(path):
        return {"count": 0}
    rows = []
    with open(path, encoding="utf-8") as fh:
        for ln in fh:
            ln = ln.strip()
            if not ln:
                continue
            try:
                rows.append(json.loads(ln))
            except ValueError:
                continue
    rows = rows[-window:]
    if not rows:
        return {"count": 0}

    out = {"count": len(rows)}
    for key in ("poll_lag_s", "wake_lag_s", "reply_lag_s", "e2e_s"):
        vals = sorted(r[key] for r in rows if isinstance(r.get(key), (int, float)) and r[key] >= 0)
        if vals:
            out[key] = {
                "p50": _percentile(vals, 50),
                "p95": _percentile(vals, 95),
                "max": round(vals[-1], 2),
            }
    return out


def main():
    ap = argparse.ArgumentParser(description="Telegram bridge latency metrics")
    ap.add_argument("--metrics-file", default=DEFAULT_METRICS)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_rec = sub.add_parser("record")
    p_rec.add_argument("--chat-id", required=True)
    p_rec.add_argument("--message-id", required=True)
    p_rec.add_argument("--tg-date", type=float, default=None)
    p_rec.add_argument("--landed-at", type=float, default=None)
    p_rec.add_argument("--woken-at", type=float, default=None)
    p_rec.add_argument("--replied-at", type=float, default=None)
    p_rec.add_argument("--mode", choices=["direct", "warm", "escalated"], default="direct")

    p_sum = sub.add_parser("summary")
    p_sum.add_argument("--window", type=int, default=100)

    args = ap.parse_args()
    if args.cmd == "record":
        now = args.replied_at if args.replied_at is not None else time.time()
        entry = {
            "ts": round(now, 2),
            "chat_id": str(args.chat_id),
            "message_id": str(args.message_id),
            "mode": args.mode,
        }
        if args.tg_date is not None and args.landed_at is not None:
            entry["poll_lag_s"] = round(max(0.0, args.landed_at - args.tg_date), 2)
        if args.landed_at is not None and args.woken_at is not None:
            entry["wake_lag_s"] = round(max(0.0, args.woken_at - args.landed_at), 2)
        if args.woken_at is not None:
            entry["reply_lag_s"] = round(max(0.0, now - args.woken_at), 2)
        if args.tg_date is not None:
            entry["e2e_s"] = round(max(0.0, now - args.tg_date), 2)
        record_metric(args.metrics_file, entry)
        print(json.dumps(entry, ensure_ascii=False))
        return 0

    print(json.dumps(summarize(args.metrics_file, args.window), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
