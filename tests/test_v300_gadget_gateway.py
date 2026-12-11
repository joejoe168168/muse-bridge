#!/usr/bin/env python3
"""Automated tests for v3.0.0 Gadget SDK On-Demand Telegram Gateway."""

import asyncio
import importlib.util
import json
import os
import re
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
GW_SCRIPT = REPO_ROOT / "gadget-gateway" / "tg_muse_ondemand_gateway.py"
CONFIG_TPL = REPO_ROOT / "gadget-gateway" / "config.template.json"


def _load_gw_module():
    # The gateway imports its sibling modules (muse_delivery, muse_turn_driver)
    # by name, exactly as it does when systemd runs the script directly.
    gw_dir = str(GW_SCRIPT.parent)
    if gw_dir not in sys.path:
        sys.path.insert(0, gw_dir)
    spec = importlib.util.spec_from_file_location("tg_muse_ondemand_gateway_test", GW_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["tg_muse_ondemand_gateway_test"] = mod
    spec.loader.exec_module(mod)
    return mod


class TestV300GadgetGateway(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gw = _load_gw_module()

    def test_config_template_valid_and_fail_closed(self):
        cfg = self.gw.load_config(CONFIG_TPL)
        self.assertGreaterEqual(len(cfg.accounts), 2)
        self.assertTrue(all(a.systemd_unit.startswith("musegadget@") for a in cfg.accounts))
        self.assertTrue(all(a.socket_path.endswith("/musegadget.sock") for a in cfg.accounts))
        self.assertTrue(all(a.wake_timeout_sec == 600 for a in cfg.accounts))
        # Side chats are the default: allowed users don't share the main conversation.
        self.assertTrue(all(a.use_side_chat is True for a in cfg.accounts))

        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.json"
            bad.write_text(
                json.dumps(
                    {
                        "allowed_user_ids": [],
                        "allowed_chat_ids": [],
                        "accounts": [
                            {
                                "name": "a1",
                                "bot_token": "DUMMY",
                                "socket_path": "/run/musegadget-a1/musegadget.sock",
                                "systemd_unit": "musegadget@a1.service",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                self.gw.load_config(bad)

    def test_session_id_regex_and_socket_dir_resolution(self):
        pat = re.compile(r"^[A-Za-z0-9-]{1,64}$")
        for args in [(123456, None, 0), (-1009876543210, 42, 2), (1, 999999, 10)]:
            sid = self.gw.make_session_id(*args)
            self.assertRegex(sid, pat)
            self.assertEqual(str(uuid.UUID(sid)), sid)  # Strict RFC 4122 UUID
        self.assertEqual(self.gw.make_session_id(123, 5, 0), self.gw.make_session_id(123, 5, 0))
        self.assertNotEqual(self.gw.make_session_id(123, 5, 0), self.gw.make_session_id(123, 5, 1))

        with tempfile.TemporaryDirectory() as td:
            # Directory path should auto-resolve to <dir>/musegadget.sock
            resolved = self.gw.resolve_socket_path(td)
            self.assertEqual(resolved, os.path.join(td, "musegadget.sock"))
            # Explicit file path stays unchanged
            explicit = os.path.join(td, "custom.sock")
            self.assertEqual(self.gw.resolve_socket_path(explicit), explicit)

    def test_reused_markdown_html_and_fence_split(self):
        self.assertIsNotNone(self.gw._MD_TO_HTML, "Should auto-load markdown_to_telegram_html from telegram_bot.py")
        self.assertIsNotNone(self.gw._FENCE_SPLIT_TEXT, "Should auto-load split_text from telegram_bot.py")
        rendered, mode = self.gw.render_telegram_chunk("Hello **world** `x < 1`", "HTML")
        self.assertEqual(mode, "HTML")
        self.assertIn("<b>world</b>", rendered)
        self.assertIn("<code>x &lt; 1</code>", rendered)

        code_msg = "```python\n" + ("print('line')\n" * 120) + "```"
        chunks = self.gw.split_telegram_text(code_msg, limit=500)
        self.assertGreater(len(chunks), 1)
        for ch in chunks:
            self.assertTrue(ch.count("```") % 2 == 0, f"Unbalanced code fence in chunk: {ch[:80]}")

    def test_e2e_wake_send_sleep_and_group_ambient_and_hook(self):
        # v3.1 protocol: send (ACK only) + subscribe_chat for the answer. The fake
        # gadget speaks it; settle timers are shortened so the turn ends quickly.
        sys.path.insert(0, str(REPO_ROOT / "gadget-gateway" / "tests"))
        from fake_backends import FakeGadget
        import functools

        real_driver = self.gw.TurnDriver
        self.gw.TurnDriver = functools.partial(real_driver, linger_sec=0.2, post_terminal_quiet_sec=0.5)

        async def _run():
            with tempfile.TemporaryDirectory() as td:
                sock_dir = Path(td) / "musegadget-demo"
                sock_dir.mkdir()
                sock_file = sock_dir / "musegadget.sock"
                marker = Path(td) / "active"
                hook_out = Path(td) / "hook_events.jsonl"
                hook_script = Path(td) / "hook.py"
                hook_script.write_text(
                    "import json, sys\n"
                    f"open({str(hook_out)!r}, 'a', encoding='utf-8').write(sys.stdin.read().strip() + '\\n')\n",
                    encoding="utf-8",
                )
                gadget = FakeGadget(str(sock_file), muse_name="DemoMuse", reply_text="**Done** from Muse",
                                    ready=marker.exists)
                try:
                    acc = self.gw.AccountConfig(
                        name="demo",
                        bot_token="DUMMY",
                        # Pass directory intentionally to verify auto-resolution to musegadget.sock
                        socket_path=str(sock_dir),
                        systemd_unit="musegadget@demo.service",
                        idle_timeout_sec=1,
                        use_side_chat=True,
                        notify_on_wake=False,
                        start_cmd=["sh", "-c", f"touch {marker}"],
                        stop_cmd=["sh", "-c", f"rm -f {marker}"],
                        is_active_cmd=["test", "-f", str(marker)],
                    )
                    gcfg = self.gw.GatewayConfig(
                        allowed_user_ids={1001},
                        # Groups need their own grant on top of an allowed sender.
                        allowed_chat_ids={-1001},
                        accounts=[acc],
                        state_file=str(Path(td) / "state.json"),
                        turn_db=str(Path(td) / "turns.sqlite3"),
                        on_record_script=str(hook_script),
                    )
                    gw_inst = self.gw.Gateway(gcfg)

                    sent_tg = []

                    class FakeTG(self.gw.TelegramClient):
                        async def call(self, method, payload=None, timeout=20.0):
                            if method == "sendMessage":
                                sent_tg.append({"chat_id": payload["chat_id"], "text": payload["text"],
                                                "parse_mode": payload.get("parse_mode"),
                                                "thread_id": payload.get("message_thread_id")})
                                return {"message_id": 90 + len(sent_tg)}
                            return True

                    rt = self.gw.AccountRuntime(
                        cfg=acc,
                        tg=FakeTG("DUMMY"),
                        sock=self.gw.MuseSocketClient(acc.socket_path),
                        bot_username="demo_muse_bot",
                        bot_id=777,
                    )
                    rt.hub = self.gw.SubscriptionHub(
                        account=acc.name, socket_path=rt.sock.socket_path, store=gw_inst.store,
                    )

                    # 1. Unauthorized message -> DROP (no wake)
                    await gw_inst._process_message(
                        rt, {"message_id": 1, "from": {"id": 9999}, "chat": {"id": -1001, "type": "supergroup"}, "text": "@demo_muse_bot hi"}
                    )
                    self.assertEqual(gadget.received(), [])
                    self.assertFalse(marker.exists())

                    # 1b. Allowed user in a group that is not allowed -> DROP (no wake)
                    await gw_inst._process_message(
                        rt, {"message_id": 10, "from": {"id": 1001}, "chat": {"id": -1002, "type": "supergroup"}, "text": "@demo_muse_bot hi"}
                    )
                    self.assertEqual(gadget.received(), [])
                    self.assertFalse(marker.exists())

                    # 2. Authorized group ambient message -> buffered, 0 wake
                    await gw_inst._process_message(
                        rt,
                        {
                            "message_id": 2,
                            "from": {"id": 1001, "username": "alice"},
                            "chat": {"id": -1001, "type": "supergroup"},
                            "message_thread_id": 5,
                            "text": "we should deploy tonight",
                        },
                    )
                    self.assertEqual(gadget.received(), [])
                    self.assertFalse(marker.exists())

                    # 3. Authorized group @mention -> wakes Muse with ambient context + fires on_record_script
                    await gw_inst._process_message(
                        rt,
                        {
                            "message_id": 3,
                            "from": {"id": 1001, "username": "alice"},
                            "chat": {"id": -1001, "type": "supergroup"},
                            "message_thread_id": 5,
                            "text": "@demo_muse_bot summarize this",
                        },
                    )
                    await asyncio.sleep(0.3)  # let background hook subprocess finish

                    self.assertTrue(marker.exists())
                    received = gadget.received()
                    self.assertEqual(len(received), 1)
                    self.assertIn("we should deploy tonight", received[0])
                    self.assertIn("summarize this", received[0])
                    self.assertEqual(gadget.messages[0]["session_id"], self.gw.make_session_id(-1001, 5, 0))
                    bodies = [m for m in sent_tg if "Done" in m["text"]]
                    self.assertEqual(len(bodies), 1)
                    self.assertEqual(bodies[0]["parse_mode"], "HTML")
                    self.assertIn("<b>Done</b>", bodies[0]["text"])

                    hook_lines = hook_out.read_text(encoding="utf-8").strip().splitlines()
                    self.assertEqual(len(hook_lines), 2)
                    roles = {json.loads(ln)["entry"]["role"] for ln in hook_lines}
                    self.assertEqual(roles, {"user", "assistant"})

                    # 4. Sleep stops the service
                    stopped = await rt.sleep_now("test")
                    self.assertTrue(stopped)
                    self.assertFalse(marker.exists())
                    await rt.hub.shutdown()
                    # Late-reply tails outlive the turn by design; stop them before
                    # the ledger closes so they don't log into a closed database.
                    pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
                    for task in pending:
                        task.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)
                    gw_inst.store.close()
                finally:
                    gadget.close()

        try:
            asyncio.run(_run())
        finally:
            self.gw.TurnDriver = real_driver

    def test_vps_dynamic_credentials_shim_fail_loud(self):
        # Simulate fresh VPS without Muse's sandbox dynamic_credentials module
        prev = sys.modules.pop("dynamic_credentials", None)
        try:
            self.gw._ensure_dynamic_credentials_shim()
            self.assertIn("dynamic_credentials", sys.modules)
            dc = sys.modules["dynamic_credentials"]
            with self.assertRaises(RuntimeError):
                dc.get_credential("BOT_TOKEN")
        finally:
            if prev is not None:
                sys.modules["dynamic_credentials"] = prev



class TestV304FileInbox(unittest.TestCase):
    """v3.0.4: Telegram files land on this host and are handed to Muse by path."""

    @classmethod
    def setUpClass(cls):
        cls.gw = _load_gw_module()

    def _gateway(self, inbox_dir):
        state_dir = Path(inbox_dir).parent
        cfg = self.gw.GatewayConfig(
            allowed_user_ids={1}, allowed_chat_ids=set(), accounts=[], inbox_dir=inbox_dir,
            state_file=str(state_dir / "state.json"), turn_db=str(state_dir / "turns.sqlite3"),
        )
        return self.gw.Gateway(cfg)

    def test_sanitize_inbox_filename_blocks_traversal(self):
        g = self.gw
        self.assertEqual(g.sanitize_inbox_filename("../../etc/passwd"), "passwd")
        self.assertEqual(g.sanitize_inbox_filename("/a/b/report v3.pdf"), "report v3.pdf")
        self.assertEqual(g.sanitize_inbox_filename(".."), "file.bin")
        self.assertEqual(g.sanitize_inbox_filename(""), "file.bin")
        out = g.sanitize_inbox_filename("x" * 200 + ".tar.gz")
        self.assertLessEqual(len(out), 96)
        self.assertTrue(out.endswith(".gz"))

    def test_describe_attachment_kinds(self):
        g = self.gw
        doc = g.describe_attachment(
            {"document": {"file_id": "abc", "file_name": "a.zip",
                          "mime_type": "application/zip", "file_size": 10}}
        )
        self.assertEqual(doc["kind"], "document")
        self.assertEqual(doc["file_name"], "a.zip")
        self.assertEqual(doc["size"], 10)
        voice = g.describe_attachment({"voice": {"file_id": "v", "file_size": 5}})
        self.assertEqual(voice["kind"], "voice")
        self.assertEqual(voice["file_name"], "voice.ogg")
        self.assertIsNone(g.describe_attachment({"text": "hi"}))

    def test_attachment_prompt_mentions_device_commands(self):
        with tempfile.TemporaryDirectory() as td:
            gw = self._gateway(td)
            path = Path(td) / "20261206-090000-report.pdf"
            path.write_bytes(b"hello")
            prompt = gw._build_attachment_prompt(
                path, {"kind": "document", "mime_type": "application/pdf"}, "看看这个"
            )
            self.assertIn(str(path), prompt)
            self.assertIn("file.read", prompt)
            self.assertIn("system.run", prompt)
            self.assertIn("next_offset", prompt)
            self.assertIn("看看这个", prompt)
            self.assertIn("5 B", prompt)

    def test_save_attachment_writes_private_file(self):
        payload = b"col1,col2\n1,2\n"

        class FakeTG:
            async def download_file_by_id(self, file_id, max_bytes):
                return "tmp.bin", payload

        class FakeCFG:
            name = "acct1"

        class FakeRT:
            cfg = FakeCFG()
            tg = FakeTG()

        with tempfile.TemporaryDirectory() as td:
            gw = self._gateway(td)
            path, err, inline = asyncio.run(
                gw._save_attachment(
                    FakeRT(),
                    {"kind": "document", "file_id": "f", "file_name": "../evil name.csv",
                     "mime_type": "text/csv", "size": len(payload)},
                )
            )
            self.assertEqual(err, "")
            self.assertIsNone(inline)
            self.assertTrue(path.exists())
            self.assertEqual(path.read_bytes(), payload)
            self.assertEqual(path.parent.name, "acct1")
            self.assertNotIn("..", path.name)
            # Without an inbox_group the file is private to the gateway user.
            self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")

    def test_save_attachment_rejects_oversize_without_download(self):
        class FakeTG:
            async def download_file_by_id(self, file_id, max_bytes):
                raise AssertionError("must not download an announced-oversize file")

        class FakeCFG:
            name = "acct1"

        class FakeRT:
            cfg = FakeCFG()
            tg = FakeTG()

        with tempfile.TemporaryDirectory() as td:
            gw = self._gateway(td)
            path, err, inline = asyncio.run(
                gw._save_attachment(
                    FakeRT(),
                    {"kind": "document", "file_id": "f", "file_name": "big.bin",
                     "mime_type": "", "size": 10 ** 9},
                )
            )
            self.assertIsNone(path)
            self.assertIn("太大", err)

    def test_small_image_document_is_inlined_instead_of_saved(self):
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 32

        class FakeTG:
            async def download_file_by_id(self, file_id, max_bytes):
                return "tmp.bin", png

        class FakeCFG:
            name = "acct1"

        class FakeRT:
            cfg = FakeCFG()
            tg = FakeTG()

        with tempfile.TemporaryDirectory() as td:
            gw = self._gateway(td)
            path, err, inline = asyncio.run(
                gw._save_attachment(
                    FakeRT(),
                    {"kind": "document", "file_id": "f", "file_name": "shot.png",
                     "mime_type": "image/png", "size": len(png)},
                )
            )
            self.assertIsNone(path)
            self.assertEqual(err, "")
            self.assertEqual(inline["mime_type"], "image/png")
            self.assertTrue(inline["data_base64"])
            self.assertEqual(list(Path(td).rglob("*.png")), [])


if __name__ == "__main__":

    unittest.main()
