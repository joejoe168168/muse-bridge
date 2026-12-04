import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
APPROVAL = str(REPO / "telegram-bridge/bin/approval-store.py")
MEDIA = str(REPO / "telegram-bridge/bin/media-fetch.py")


class TestPhase5MediaAndApproval(unittest.TestCase):
    def test_approval_lifecycle_tamper_protection_and_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            qdir = Path(tmp) / "queue"
            payload_orig = json.dumps({"action": "delete_file", "path": "/tmp/a.txt"})
            payload_tampered = json.dumps({"action": "delete_file", "path": "/etc/passwd"})

            c = subprocess.run([
                "python3", APPROVAL, "--queue-dir", str(qdir), "create",
                "--user-id", "12345", "--chat-id", "-100432", "--thread-id", "234",
                "--bot-id", "meelpis_bot", "--summary", "Delete temp file",
                "--payload", payload_orig, "--ttl", "1800", "--now", "10000",
            ], capture_output=True, text=True, check=True)
            rec = json.loads(c.stdout)
            aid = rec["approval_id"]
            self.assertEqual(rec["status"], "PENDING")

            unauth = subprocess.run([
                "python3", APPROVAL, "--queue-dir", str(qdir), "decide",
                "--approval-id", aid, "--decision", "approve", "--actor-id", "99999", "--now", "10010",
            ], capture_output=True, text=True)
            self.assertNotEqual(unauth.returncode, 0)
            self.assertIn("unauthorized_actor", unauth.stdout)

            ok = subprocess.run([
                "python3", APPROVAL, "--queue-dir", str(qdir), "decide",
                "--approval-id", aid, "--decision", "approve", "--actor-id", "12345", "--now", "10020",
            ], capture_output=True, text=True, check=True)
            self.assertTrue(json.loads(ok.stdout)["ok"])

            tamp = subprocess.run([
                "python3", APPROVAL, "--queue-dir", str(qdir), "verify",
                "--approval-id", aid, "--payload", payload_tampered, "--now", "10030",
            ], capture_output=True, text=True)
            self.assertNotEqual(tamp.returncode, 0)
            self.assertIn("payload_hash_mismatch", tamp.stdout)

            v1 = subprocess.run([
                "python3", APPROVAL, "--queue-dir", str(qdir), "verify",
                "--approval-id", aid, "--payload", payload_orig, "--consume", "--now", "10035",
            ], capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(v1.stdout)["status"], "CONSUMED")

            v2 = subprocess.run([
                "python3", APPROVAL, "--queue-dir", str(qdir), "verify",
                "--approval-id", aid, "--payload", payload_orig, "--now", "10040",
            ], capture_output=True, text=True)
            self.assertNotEqual(v2.returncode, 0)

            c2 = subprocess.run([
                "python3", APPROVAL, "--queue-dir", str(qdir), "create",
                "--user-id", "12345", "--chat-id", "12345", "--bot-id", "meelpis_bot",
                "--summary", "Old action", "--payload", "{}", "--ttl", "1800", "--now", "20000",
            ], capture_output=True, text=True, check=True)
            aid2 = json.loads(c2.stdout)["approval_id"]
            exp = subprocess.run([
                "python3", APPROVAL, "--queue-dir", str(qdir), "decide",
                "--approval-id", aid2, "--decision", "approve", "--actor-id", "12345", "--now", "22000",
            ], capture_output=True, text=True)
            self.assertNotEqual(exp.returncode, 0)
            self.assertIn("approval_expired", exp.stdout)

    def test_media_fetch_blocks_oversized_and_unsafe_ext_and_sanitizes_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            mh = Path(tmp) / "helper.py"
            mh.write_text(
                '#!/usr/bin/env python3\n'
                'import json, os, sys\n'
                'if "get-file" in sys.argv:\n'
                '    sz = int(os.environ.get("MOCK_FILE_SIZE", "100"))\n'
                '    print(json.dumps({"ok": True, "result": {"file_size": sz, "file_path": "docs/a.pdf"}}))\n'
                'else:\n'
                '    out = sys.argv[sys.argv.index("--out") + 1]\n'
                '    open(out, "wb").write(b"%PDF-1.4 test")\n'
                '    print(json.dumps({"ok": True, "out": out, "bytes": 13}))\n'
            )
            os.chmod(mh, 0o755)
            mdir = Path(tmp) / "media"

            bad_ext = subprocess.run([
                "python3", MEDIA, "--file-id", "f1", "--kind", "document",
                "--file-name", "evil.sh", "--media-dir", str(mdir), "--helper", str(mh),
            ], capture_output=True, text=True)
            self.assertNotEqual(bad_ext.returncode, 0)
            self.assertIn("disallowed_extension", bad_ext.stdout)

            big = subprocess.run([
                "python3", MEDIA, "--file-id", "f2", "--kind", "document",
                "--file-name", "huge.pdf", "--max-bytes", "1024",
                "--media-dir", str(mdir), "--helper", str(mh),
            ], env=dict(os.environ, MOCK_FILE_SIZE="50000"), capture_output=True, text=True)
            self.assertNotEqual(big.returncode, 0)
            self.assertIn("file_too_large", big.stdout)

            good = subprocess.run([
                "python3", MEDIA, "--file-id", "f3", "--kind", "document",
                "--message-id", "99", "--file-name", "../../report;rm -rf _x.pdf",
                "--media-dir", str(mdir), "--helper", str(mh),
            ], capture_output=True, text=True, check=True)
            res = json.loads(good.stdout)
            self.assertTrue(res["ok"])
            self.assertTrue(res["local_path"].startswith(str(mdir)))
            self.assertNotIn("..", res["local_path"])
            self.assertEqual(res["mime_type"], "application/pdf")


    def test_v201_zip_allowed_doctor_unknown_warn_and_transcript_default_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1) .zip and .patch are allowed by media-fetch.py
            mh = Path(tmp) / "helper.py"
            mh.write_text(
                '#!/usr/bin/env python3\nimport json, sys\n'
                'if "get-file" in sys.argv: print(json.dumps({"ok": True, "result": {"file_size": 50}}))\n'
                'else:\n'
                '    out = sys.argv[sys.argv.index("--out") + 1]\n'
                '    open(out, "wb").write(b"PK\\x03\\x04")\n'
                '    print(json.dumps({"ok": True, "out": out, "bytes": 4}))\n'
            )
            os.chmod(mh, 0o755)
            for fname in ("release.zip", "fix.patch"):
                r = subprocess.run([
                    "python3", MEDIA, "--file-id", "f_ok", "--kind", "document",
                    "--file-name", fname, "--media-dir", str(Path(tmp) / "media"), "--helper", str(mh),
                ], capture_output=True, text=True, check=True)
                self.assertTrue(json.loads(r.stdout)["ok"])

            # 2) doctor.sh warns when unknown_senders.json has dropped entries
            base = Path(tmp) / "tb"
            (base / "queue").mkdir(parents=True)
            (base / "config.json").write_text('{"bot_username":"demo"}')
            os.chmod(base / "config.json", 0o600)
            (base / "queue/heartbeat.json").write_text(json.dumps({"ts": int(__import__("time").time())}))
            (base / "queue/unknown_senders.json").write_text(json.dumps({"999:999": {"count": 2}}))
            doc = subprocess.run(
                ["bash", str(REPO / "telegram-bridge/bin/doctor.sh"), "--offline", "--base-dir", str(base)],
                capture_output=True, text=True,
            )
            self.assertEqual(doc.returncode, 1)
            self.assertIn("unknown_senders.json", doc.stdout)

            # 3) transcript.md is OFF by default when config.json does not enable it
            sdir = Path(tmp) / "state"
            subprocess.run([
                "python3", str(REPO / "telegram-bridge/bin/record-state.py"),
                "--record", "--chat-id", "555", "--message-id", "1", "--role", "user",
                "--text", "default off test", "--state-dir", str(sdir),
                "--config", str(base / "config.json"),
            ], check=True, capture_output=True)
            self.assertFalse((Path(tmp) / "transcripts/555.md").exists())

            # 4) Hook template explicitly wires approval-store.py
            hj = (REPO / "hooks/telegram-bridge.template.json").read_text(encoding="utf-8")
            self.assertIn("approval-store.py", hj)


if __name__ == "__main__":
    unittest.main()
