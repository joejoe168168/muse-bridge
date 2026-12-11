#!/usr/bin/env python3
"""Multi-account (one bot per Muse) behaviour of the Linux gateway.

  * per-bot allowlists: global owners + per-account designated IDs, with an
    opt-out (inherit_global_allowlist=false) and fail-closed checks per account;
  * strangers are dropped silently and recorded in unknown_senders.json;
  * duplicate bot tokens / names are refused at startup;
  * chat-only attachment prompts and group-restricted inbox permissions;
  * an end-to-end run of the real gateway process against three fake bots and
    three fake musegadget sockets (reactions, command menu, routing).
"""
from __future__ import annotations

import grp
import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_GW_DIR = _HERE.parent
_GW = _GW_DIR / "tg_muse_ondemand_gateway.py"
sys.path.insert(0, str(_GW_DIR))
sys.path.insert(0, str(_HERE))

_spec = importlib.util.spec_from_file_location("gateway_multi", _GW)
gw = importlib.util.module_from_spec(_spec)
sys.modules["gateway_multi"] = gw
_spec.loader.exec_module(gw)

from fake_backends import FakeBotAPI, FakeGadget, wait_for  # noqa: E402

OWNER = 111
FRIEND = 222
OTHER = 333
STRANGER = 999


def _write(tmp: str, cfg: dict) -> Path:
    p = Path(tmp) / "config.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


def _acc(name: str, **extra) -> dict:
    base = {
        "name": name,
        "bot_token": f"tok-{name}",
        "socket_path": f"/run/musegadget-{name}/musegadget.sock",
        "systemd_unit": f"musegadget@{name}.service",
    }
    base.update(extra)
    return base


class ConfigTest(unittest.TestCase):
    def test_per_account_lists_merge_with_global_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = gw.load_config(_write(tmp, {
                "allowed_user_ids": [OWNER],
                "accounts": [
                    _acc("a"),
                    _acc("b", allowed_user_ids=[FRIEND]),
                    _acc("c", allowed_user_ids=[OTHER], inherit_global_allowlist=False),
                ],
            }))
            a, b, c = cfg.accounts
            self.assertEqual(gw.effective_allowlist(cfg, a)[0], {OWNER})
            self.assertEqual(gw.effective_allowlist(cfg, b)[0], {OWNER, FRIEND})
            self.assertEqual(gw.effective_allowlist(cfg, c)[0], {OTHER})

    def test_global_list_may_be_empty_when_every_account_has_its_own(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = gw.load_config(_write(tmp, {
                "accounts": [_acc("a", allowed_user_ids=["111"])],
            }))
            self.assertEqual(cfg.accounts[0].allowed_user_ids, {OWNER})

    def test_account_without_any_allowed_id_refuses_to_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(tmp, {
                "accounts": [_acc("a", allowed_user_ids=[OWNER]), _acc("lonely")],
            })
            with self.assertRaisesRegex(ValueError, "lonely"):
                gw.load_config(path)
            path = _write(tmp, {
                "allowed_user_ids": [OWNER],
                "accounts": [_acc("a", inherit_global_allowlist=False)],
            })
            with self.assertRaisesRegex(ValueError, "Fail-Closed"):
                gw.load_config(path)

    def test_usernames_and_bad_ids_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for bad in (["@alice"], "111", [True]):
                path = _write(tmp, {"allowed_user_ids": bad, "accounts": [_acc("a")]})
                with self.assertRaises(ValueError):
                    gw.load_config(path)

    def test_duplicate_token_or_name_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(tmp, {
                "allowed_user_ids": [OWNER],
                "accounts": [_acc("a"), _acc("b", bot_token="tok-a")],
            })
            with self.assertRaisesRegex(ValueError, "409"):
                gw.load_config(path)
            path = _write(tmp, {
                "allowed_user_ids": [OWNER],
                "accounts": [_acc("a"), _acc("a", bot_token="tok-z")],
            })
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                gw.load_config(path)

    def test_template_config_loads(self) -> None:
        cfg = gw.load_config(_GW_DIR / "config.template.json")
        self.assertTrue(all(a.chat_only for a in cfg.accounts))
        self.assertTrue(all(a.inbox_group for a in cfg.accounts))


class GatewayUnitTest(unittest.TestCase):
    def _gateway(self, tmp: str, accounts: list) -> object:
        cfg = gw.GatewayConfig(
            allowed_user_ids={OWNER}, allowed_chat_ids=set(), accounts=accounts,
            state_file=str(Path(tmp) / "state.json"), turn_db=str(Path(tmp) / "turns.sqlite3"),
            inbox_dir=str(Path(tmp) / "inbox"),
        )
        return gw.Gateway(cfg)

    def _rt(self, acc) -> object:
        return gw.AccountRuntime(cfg=acc, tg=gw.TelegramClient("x"), sock=gw.MuseSocketClient("/nonexistent"))

    def test_authorization_is_per_bot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            a = gw.AccountConfig("a", "t1", "/s", "u")
            b = gw.AccountConfig("b", "t2", "/s", "u", allowed_user_ids={FRIEND})
            g = self._gateway(tmp, [a, b])
            ra, rb = self._rt(a), self._rt(b)
            msg = lambda uid: {"from": {"id": uid}, "chat": {"id": uid, "type": "private"}}  # noqa: E731
            self.assertTrue(g._is_authorized(ra, msg(OWNER)))
            self.assertFalse(g._is_authorized(ra, msg(FRIEND)))
            self.assertTrue(g._is_authorized(rb, msg(FRIEND)))
            self.assertTrue(g._is_authorized_callback(rb, {"from": {"id": FRIEND}}))
            self.assertFalse(g._is_authorized_callback(ra, {"from": {"id": FRIEND}}))

    def test_unknown_sender_is_recorded_once_per_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            a = gw.AccountConfig("a", "t1", "/s", "u")
            g = self._gateway(tmp, [a])
            ra = self._rt(a)
            sender = {"id": STRANGER, "username": "mallory", "first_name": "M"}
            chat = {"id": STRANGER, "type": "private"}
            with self.assertLogs(gw.log, level="WARNING") as logs:
                g._note_unknown_sender(ra, sender, chat, "a message")
                g._note_unknown_sender(ra, sender, chat, "a message")
            self.assertEqual(len(logs.records), 1)
            self.assertIn(str(STRANGER), logs.output[0])
            data = json.loads((Path(tmp) / "unknown_senders.json").read_text(encoding="utf-8"))
            entry = data["senders"][0]
            self.assertEqual((entry["account"], entry["user_id"], entry["username"]), ("a", STRANGER, "mallory"))
            self.assertEqual(oct(os.stat(Path(tmp) / "unknown_senders.json").st_mode & 0o777), "0o600")

    def test_chat_only_prompt_offers_only_file_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            g = self._gateway(tmp, [])
            f = Path(tmp) / "report.pdf"
            f.write_bytes(b"x")
            att = {"kind": "document", "mime_type": "application/pdf", "size": 1}
            normal = g._build_attachment_prompt(f, att, "")
            locked = g._build_attachment_prompt(f, att, "", chat_only=True)
            self.assertIn("system.run", normal)
            self.assertIn("file.read", locked)
            self.assertNotIn("2. system.run", locked)
            self.assertIn("Chat-only", locked)

    def test_inbox_group_restricts_permissions(self) -> None:
        own_group = grp.getgrgid(os.getgid()).gr_name
        with tempfile.TemporaryDirectory() as tmp:
            acc = gw.AccountConfig("a", "t1", "/s", "u", inbox_group=own_group)
            g = self._gateway(tmp, [acc])
            folder = g._inbox_dir_for(self._rt(acc))
            self.assertEqual(oct(folder.stat().st_mode & 0o777), "0o750")
            self.assertEqual(folder.stat().st_gid, os.getgid())


@unittest.skipUnless(hasattr(os, "setsid"), "needs POSIX")
class EndToEndTest(unittest.TestCase):
    """Runs the real gateway process against three fake bots and gadgets."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="tgmm-")
        self.api = FakeBotAPI()
        self.gadgets = {}
        accounts = []
        for idx, name in enumerate(("alpha", "beta", "gamma")):
            token = f"{100 + idx}:tok-{name}"
            self.api.add_bot(token, 900 + idx, f"{name}_muse_bot")
            sock = os.path.join(self.tmp, f"{name}.sock")
            self.gadgets[name] = FakeGadget(sock, muse_name=name.title(), reply_text=f"**hi** from {name}")
            acc = {
                "name": name, "bot_token": token, "socket_path": sock,
                "systemd_unit": f"musegadget@{name}.service",
                "start_cmd": ["true"], "stop_cmd": ["true"], "is_active_cmd": ["true"],
                "notify_on_wake": False, "idle_timeout_sec": 3600, "wake_timeout_sec": 30,
                "chat_only": True,
            }
            if name == "beta":
                acc["allowed_user_ids"] = [FRIEND]
            if name == "gamma":
                acc["allowed_user_ids"] = [OTHER]
                acc["inherit_global_allowlist"] = False
            accounts.append(acc)
        self.tokens = {a["name"]: a["bot_token"] for a in accounts}
        cfg = {
            "allowed_user_ids": [OWNER],
            "poll_timeout_sec": 1,
            "state_file": os.path.join(self.tmp, "state.json"),
            "turn_db": os.path.join(self.tmp, "turns.sqlite3"),
            "inbox_dir": os.path.join(self.tmp, "inbox"),
            "telegram_api_base": self.api.base_url,
            "accounts": accounts,
        }
        self.cfg_path = os.path.join(self.tmp, "config.json")
        with open(self.cfg_path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        self.log_path = os.path.join(self.tmp, "gw.log")
        self.log_fh = open(self.log_path, "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [sys.executable, str(_GW), "--config", self.cfg_path],
            stdout=self.log_fh, stderr=subprocess.STDOUT, start_new_session=True,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )

    def tearDown(self) -> None:
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
        self.log_fh.close()
        for g in self.gadgets.values():
            g.close()
        self.api.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _log(self) -> str:
        with open(self.log_path, encoding="utf-8", errors="replace") as fh:
            return fh.read()

    def _replies(self, name: str) -> list[str]:
        return [c.get("text", "") for c in self.api.calls(self.tokens[name], "sendMessage")]

    def test_each_bot_routes_to_its_own_muse_and_obeys_its_allowlist(self) -> None:
        ok = wait_for(lambda: all(self.api.calls(t, "setMyCommands") for t in self.tokens.values()), 20)
        self.assertTrue(ok, "every bot should publish its command menu\n" + self._log())
        menu = [c["command"] for c in self.api.calls(self.tokens["alpha"], "setMyCommands")[0]["commands"]]
        self.assertIn("status", menu)

        # Owner -> alpha: answered by alpha's Muse only, with 👀 then 👌.
        mid = self.api.push(self.tokens["alpha"], OWNER, "hello alpha")
        self.assertTrue(wait_for(lambda: any("hi" in t for t in self._replies("alpha")), 20), self._log())
        self.assertEqual(self.gadgets["alpha"].received(), ["hello alpha"])
        self.assertEqual(self.gadgets["beta"].received(), [])
        reacts = [c for c in self.api.calls(self.tokens["alpha"], "setMessageReaction") if c["message_id"] == mid]
        self.assertTrue(wait_for(lambda: len([c for c in self.api.calls(self.tokens["alpha"], "setMessageReaction")
                                              if c["message_id"] == mid]) >= 2, 5))
        reacts = [c["reaction"][0]["emoji"] for c in self.api.calls(self.tokens["alpha"], "setMessageReaction")
                  if c["message_id"] == mid]
        self.assertEqual(reacts[:2], ["👀", "👌"])
        self.assertTrue(any("<b>hi</b>" in t for t in self._replies("alpha")))

        # Friend is designated for beta only.
        self.api.push(self.tokens["alpha"], FRIEND, "let me in alpha", username="friendly")
        self.api.push(self.tokens["beta"], FRIEND, "hello beta")
        self.assertTrue(wait_for(lambda: self.gadgets["beta"].received() == ["hello beta"], 20), self._log())
        self.assertTrue(wait_for(lambda: (Path(self.tmp) / "unknown_senders.json").exists(), 5))
        self.assertEqual(self.gadgets["alpha"].received(), ["hello alpha"])
        unknown = json.loads((Path(self.tmp) / "unknown_senders.json").read_text(encoding="utf-8"))
        self.assertEqual([(e["account"], e["user_id"]) for e in unknown["senders"]], [("alpha", FRIEND)])
        # Nothing at all was sent back to the stranger on alpha.
        self.assertFalse([c for c in self.api.calls(self.tokens["alpha"], "sendMessage") if c["chat_id"] == FRIEND])

        # gamma opted out of the global list: even the owner is ignored there.
        self.api.push(self.tokens["gamma"], OWNER, "owner on gamma")
        self.api.push(self.tokens["gamma"], OTHER, "other on gamma")
        self.assertTrue(wait_for(lambda: self.gadgets["gamma"].received() == ["other on gamma"], 20), self._log())
        time.sleep(0.5)
        self.assertEqual(self.gadgets["gamma"].received(), ["other on gamma"])
        self.assertIn("Ignored a message from Telegram user 111", self._log())


if __name__ == "__main__":
    unittest.main()
