import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
QUEUE_STORE = str(REPO / "telegram-bridge/bin/queue_store.py")


def load_tb():
    mock_dc = types.ModuleType("dynamic_credentials")
    mock_dc.dynamic_credential_entry = lambda name: {"surrogate": "hsurr:TEST"}
    mock_dc.read_json_response = lambda resp: json.loads(resp.read().decode("utf-8"))
    sys.modules["dynamic_credentials"] = mock_dc
    spec = importlib.util.spec_from_file_location(
        "telegram_bot_p2",
        str(REPO / "custom-connectors/custom.telegram-bot/bin/telegram_bot.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestPhase2Reliability(unittest.TestCase):
    def test_10_consecutive_messages_and_dedupe_by_event_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            qdir = Path(tmp) / "queue"
            batches = [
                {
                    "batch_id": f"b_{i}",
                    "chat_id": 123,
                    "messages": [{"message_id": i, "event_id": f"tg:bot:123:{i}", "text": f"msg {i}"}],
                    "callbacks": [],
                }
                for i in range(10)
            ]
            p = subprocess.run(
                ["python3", QUEUE_STORE, "--queue-dir", str(qdir), "enqueue", "--now", "1000"],
                input=json.dumps(batches), text=True, capture_output=True, check=True,
            )
            self.assertEqual(len(json.loads(p.stdout)), 10)
            # Re-enqueuing the same event_ids must be deduped to 0!
            p2 = subprocess.run(
                ["python3", QUEUE_STORE, "--queue-dir", str(qdir), "enqueue", "--now", "1001"],
                input=json.dumps(batches), text=True, capture_output=True, check=True,
            )
            self.assertEqual(len(json.loads(p2.stdout)), 0)

    def test_state_machine_retry_and_dead_letter(self):
        with tempfile.TemporaryDirectory() as tmp:
            qdir = Path(tmp) / "queue"
            b = [{"batch_id": "b_fail", "chat_id": 1, "messages": [{"event_id": "e1"}], "callbacks": []}]
            subprocess.run(
                ["python3", QUEUE_STORE, "--queue-dir", str(qdir), "enqueue", "--now", "1000", "--max-retries", "2"],
                input=json.dumps(b), text=True, check=True, capture_output=True,
            )
            # Retry 1 -> RETRY (backoff 30s)
            subprocess.run(["python3", QUEUE_STORE, "--queue-dir", str(qdir), "mark-processing", "--now", "1001", "b_fail"], check=True)
            out1 = subprocess.run(["python3", QUEUE_STORE, "--queue-dir", str(qdir), "reclaim-and-list", "--now", "1200", "--reclaim-secs", "120"], capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(out1.stdout), [])  # waiting backoff
            # After backoff (1230s) -> promoted back to PENDING
            out2 = subprocess.run(["python3", QUEUE_STORE, "--queue-dir", str(qdir), "reclaim-and-list", "--now", "1235", "--reclaim-secs", "120"], capture_output=True, text=True, check=True)
            self.assertEqual(len(json.loads(out2.stdout)), 1)
            # Retry 2 -> RETRY; Retry 3 (> max_retries=2) -> DEAD_LETTER
            subprocess.run(["python3", QUEUE_STORE, "--queue-dir", str(qdir), "mark-retry", "--now", "1240", "--reason", "err2", "b_fail"], check=True)
            subprocess.run(["python3", QUEUE_STORE, "--queue-dir", str(qdir), "mark-retry", "--now", "1300", "--reason", "err3", "b_fail"], check=True)
            insp = json.loads(subprocess.run(["python3", QUEUE_STORE, "--queue-dir", str(qdir), "inspect"], capture_output=True, text=True, check=True).stdout)
            self.assertEqual(insp["DEAD_LETTER"], 1)
            self.assertEqual(insp["PENDING"], 0)
            self.assertTrue((qdir / "dead_letter.jsonl").is_file())

    def test_send_timeout_records_unknown_and_blocks_blind_resend(self):
        tb = load_tb()
        with tempfile.TemporaryDirectory() as tmp:
            tb.LEDGER_PATH = os.path.join(tmp, "ledger.json")
            call_count = {"n": 0}

            # Fail below call() so its retry loop runs: a timed-out sendMessage
            # may already have been posted, so it must go out exactly once.
            class TimeoutOpener:
                def open(self, request, timeout=None):
                    call_count["n"] += 1
                    raise TimeoutError("simulated read timeout")

            tb.build_url = lambda method: "https://api.telegram.invalid/bot0/" + method
            with mock.patch.object(tb.urllib.request, "build_opener", lambda *h: TimeoutOpener()), \
                    mock.patch.object(tb.time, "sleep", lambda secs: None):
                r1 = tb.send_text("123", "hello", idempotency_key="k_timeout")
                self.assertFalse(r1["ok"])
                self.assertEqual(r1["status"], "UNKNOWN")
                self.assertTrue(r1["ambiguous"])
                self.assertEqual(call_count["n"], 1)

                # Second call with same key must NOT hit API again (blocks blind double-send)
                r2 = tb.send_text("123", "hello", idempotency_key="k_timeout")
                self.assertFalse(r2["ok"])
                self.assertEqual(r2["status"], "UNKNOWN")
                self.assertEqual(call_count["n"], 1)

    def test_dry_run_and_bridge_stop_and_failure_throttle(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            (home / "workspace/telegram-bridge/bin").mkdir(parents=True)
            (home / "workspace/custom-connectors/custom.telegram-bot/bin").mkdir(parents=True)
            # Symlink real queue_store.py
            os.symlink(QUEUE_STORE, home / "workspace/telegram-bridge/bin/queue_store.py")
            (home / "workspace/telegram-bridge/config.json").write_text('{"bot_username":"demo_bot"}')

            mh = home / "workspace/custom-connectors/custom.telegram-bot/bin/telegram_bot.py"
            mh.write_text('#!/usr/bin/env python3\nimport os, sys\nif os.environ.get("SIMULATE_FAIL") == "1": sys.exit(1)\nprint(open(os.environ["MOCK_UPDATES"]).read())\n')
            os.chmod(mh, 0o755)

            rt = Path(tmp) / "rt.sh"
            sf = Path(tmp) / "st.json"
            sf.write_text('{"offset": 10, "allowlist": [1]}')
            wk = Path(tmp) / "wk.txt"
            rt.write_text(f'hook_state_get() {{ cat "{sf}"; }}\nhook_state_set() {{ printf "%s" "$1" > "{sf}"; }}\nlog() {{ :; }}\nsilent() {{ exit 0; }}\nwake() {{ printf "%s" "$1" > "{wk}"; exit 0; }}\n')
            uf = Path(tmp) / "u.json"
            uf.write_text(json.dumps({"ok": True, "result": [{"update_id": 11, "message": {"message_id": 1, "date": 1000, "chat": {"id": 1}, "from": {"id": 1}, "text": "hi"}}]}))

            # 1) HATCH_HOOK_DRY_RUN=1 must NOT advance offset or wake
            env_dry = dict(os.environ, HOME=str(home), HATCH_HOOK_RUNTIME=str(rt), MOCK_UPDATES=str(uf), HATCH_HOOK_DRY_RUN="1")
            subprocess.run(["bash", str(REPO / "hooks/telegram-bridge.template.sh")], env=env_dry, check=True)
            self.assertEqual(json.loads(sf.read_text())["offset"], 10)
            self.assertFalse(wk.exists())

            # 2) Consecutive failure throttle: fails 1 & 2 stay silent, fail 3 wakes telegram-poll-error, fail 4 suppressed by 3600s cooldown
            env_fail = dict(os.environ, HOME=str(home), HATCH_HOOK_RUNTIME=str(rt), MOCK_UPDATES=str(uf), SIMULATE_FAIL="1")
            for attempt in (1, 2):
                subprocess.run(["bash", str(REPO / "hooks/telegram-bridge.template.sh")], env=env_fail, check=True)
                self.assertFalse(wk.exists())
            subprocess.run(["bash", str(REPO / "hooks/telegram-bridge.template.sh")], env=env_fail, check=True)
            self.assertEqual(wk.read_text(), "telegram-poll-error")
            wk.unlink()
            subprocess.run(["bash", str(REPO / "hooks/telegram-bridge.template.sh")], env=env_fail, check=True)
            self.assertFalse(wk.exists())

            # 3) bridge.stop exits silently without polling
            (home / "workspace/telegram-bridge/queue/bridge.stop").write_text("maintenance")
            subprocess.run(["bash", str(REPO / "hooks/telegram-bridge.template.sh")], env=env_fail, check=True)
            self.assertFalse(wk.exists())


if __name__ == "__main__":
    unittest.main()
