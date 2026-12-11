"""Offline regression checks for the gateway's access and account boundaries."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent.parent))
sys.path.insert(0, str(HERE.parents[2] / "deploy"))
import tg_muse_ondemand_gateway as gw
import tgmuse_admin as admin


class AccessPolicyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "config.json"
        self.cfg = gw.GatewayConfig({11}, {-77}, [], state_file=str(self.path),
                                    turn_db=str(self.path.with_suffix(".sqlite3")))
        self.acc = gw.AccountConfig("bot", "unused", "unused", "unused",
                                    allowed_user_ids={22})
        self.g = gw.Gateway(self.cfg)
        self.addCleanup(self.g.store.close)
        self.rt = gw.AccountRuntime(self.acc, SimpleNamespace(), SimpleNamespace())

    @staticmethod
    def msg(sender, chat, kind):
        return {"from": {"id": sender}, "chat": {"id": chat, "type": kind}}

    def test_group_needs_both_grants(self):
        self.assertTrue(self.g._is_authorized(self.rt, self.msg(22, -77, "supergroup")))
        self.assertFalse(self.g._is_authorized(self.rt, self.msg(22, -78, "supergroup")))
        self.assertFalse(self.g._is_authorized(self.rt, self.msg(33, -77, "supergroup")))
        self.assertTrue(self.g._is_authorized(self.rt, self.msg(22, 22, "private")))

    def test_main_is_private_to_owner_and_side_is_default(self):
        self.assertIsNotNone(self.rt.resolve_session_id(11, None))
        self.assertTrue(self.g._is_owner_dm(self.rt, self.msg(11, 11, "private")))
        self.assertFalse(self.g._is_owner_dm(self.rt, self.msg(11, -77, "supergroup")))
        self.assertFalse(self.g._is_owner_dm(self.rt, self.msg(22, 22, "private")))
        self.rt.use_main_session(22, None)
        self.assertIsNotNone(self.rt.resolve_session_id(22, None, allow_main=False))
        self.rt.use_main_session(11, None)
        self.assertIsNone(self.rt.resolve_session_id(11, None, allow_main=True))

    def test_group_output_requires_a_reply_link(self):
        view = gw.TurnView("isolated", require_reply_link=True)
        view.acknowledge({"message_id":"sent-message"})
        def event(mid, parent=None):
            return {"type":"event", "event":"delta.message_done",
                    "payload":{"message_id":mid, "parent_message_id":parent,
                               "display_text":"Synthetic reply"}}
        self.assertEqual(view.feed(event("unmatched")), [])
        view.feed(event("linked", "sent-message"))
        self.assertEqual(set(view.replies), {"linked"})

    def test_duplicate_gadget_socket_is_rejected(self):
        base = dict(name="one", bot_token="one", socket_path="/run/shared/g.sock",
                    systemd_unit="one.service")
        other = dict(base, name="two", bot_token="two", systemd_unit="two.service")
        self.path.write_text(json.dumps({"allowed_user_ids":[11], "accounts":[base, other]}),
                             encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "own gadget socket"):
            gw.load_config(self.path)

    def test_token_rotation_preserves_unspecified_access_settings(self):
        old_token = "1234567:" + "A" * 35
        new_token = "7654321:" + "B" * 35
        existing = dict(name="bot", bot_token=old_token, allowed_user_ids=[22],
                        owner_user_ids=[22], allowed_chat_ids=[-77],
                        inherit_global_allowlist=False, use_side_chat=True,
                        socket_path="/run/custom.sock", systemd_unit="custom.service",
                        inbox_group="custom")
        self.path.write_text(json.dumps({"allowed_user_ids":[11], "accounts":[existing]}),
                             encoding="utf-8")
        # Pure configuration validation. No writes to live system or services.
        shown = admin.add_account(self.path, "bot", new_token, [], False, True, write=False)
        self.assertEqual(shown, {**{k:v for k,v in existing.items() if k != "bot_token"},
                                 "bot_id":"7654321"})
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["accounts"], [existing])


if __name__ == "__main__":
    unittest.main()
