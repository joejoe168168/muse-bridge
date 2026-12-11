#!/usr/bin/env python3
"""Tests for deploy/chatonly_gadget.py.

The policy tests need only the standard library. The service tests run the
real musegadget SDK classes (Service, Executor) when the SDK is importable,
and are skipped otherwise; CI installs the SDK at the pinned commit.
"""
from __future__ import annotations

import base64
import importlib.util
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("chatonly_gadget", _HERE.parent / "chatonly_gadget.py")
cg = importlib.util.module_from_spec(_spec)
sys.modules["chatonly_gadget"] = cg
_spec.loader.exec_module(cg)

try:
    import musegadget  # noqa: F401
    HAVE_SDK = True
except ImportError:
    HAVE_SDK = False


class PolicyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.inbox = base / "inbox" / "alpha"
        self.inbox.mkdir(parents=True)
        self.other = base / "inbox" / "beta"
        self.other.mkdir(parents=True)
        (self.inbox / "doc.txt").write_text("hello", encoding="utf-8")
        (self.other / "secret.txt").write_text("nope", encoding="utf-8")
        os.symlink(self.other / "secret.txt", self.inbox / "link.txt")
        self.roots = cg.parse_roots([str(self.inbox)], None)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_shell_and_writes_are_refused(self) -> None:
        for name in ("system.run", "file.write", "pump.set", "link.anything"):
            self.assertIsNotNone(cg.decide(name, {"command": "id"}, self.roots), name)
        self.assertIsNone(cg.decide("device.health", {}, self.roots))

    def test_file_read_only_inside_inbox(self) -> None:
        self.assertIsNone(cg.decide("file.read", {"path": str(self.inbox / "doc.txt")}, self.roots))
        refused = [
            str(self.other / "secret.txt"),          # another bot's inbox
            str(self.inbox / "link.txt"),            # symlink escaping the inbox
            str(self.inbox / ".." / "beta" / "secret.txt"),
            str(self.inbox),                         # the folder itself
            "/etc/shadow",
            "relative/doc.txt",
            "",
            None,
            str(self.inbox / "doc.txt") + "\x00",
        ]
        for path in refused:
            self.assertIsNotNone(cg.decide("file.read", {"path": path}, self.roots), repr(path))
        self.assertIsNotNone(cg.decide("file.read", "not-a-dict", self.roots))

    def test_no_roots_means_no_reads(self) -> None:
        self.assertIsNotNone(cg.decide("file.read", {"path": str(self.inbox / "doc.txt")}, []))

    def test_roots_from_env_and_validation(self) -> None:
        roots = cg.parse_roots(None, f"{self.inbox}{os.pathsep}{self.other}")
        self.assertEqual(len(roots), 2)
        with self.assertRaises(ValueError):
            cg.parse_roots(["relative/path"], None)

    def test_check_flag_prints_policy_without_sdk(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cg.main(["--check", "--read-root", str(self.inbox)])
        self.assertEqual(rc, 0)
        self.assertIn("refused: system.run, file.write", out.getvalue())
        self.assertIn(str(self.inbox.resolve()), out.getvalue())

    def test_guide_fits_sdk_limit(self) -> None:
        self.assertLessEqual(len(cg.GUIDE.encode("utf-8")), 4096)


@unittest.skipUnless(HAVE_SDK, "musegadget SDK not installed")
class ServiceTest(unittest.TestCase):
    """Drives the real SDK Service/Executor through the chat-only subclass."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.state = base / "state"
        self.inbox = base / "inbox"
        self.inbox.mkdir()
        (self.inbox / "note.txt").write_text("from telegram", encoding="utf-8")
        self._env = os.environ.get("MUSEGADGET_STATE_DIR")
        os.environ["MUSEGADGET_STATE_DIR"] = str(self.state)

        from musegadget import identity
        from musegadget.executor import Account, Executor
        from musegadget.service import Service

        cls = cg.make_service_class(Service, cg.parse_roots([str(self.inbox)], None))
        self.service = cls(identity=identity.load_or_create(),
                           executor=Executor(Account.current(), ()), guide=cg.GUIDE)

    def tearDown(self) -> None:
        if self._env is None:
            os.environ.pop("MUSEGADGET_STATE_DIR", None)
        else:
            os.environ["MUSEGADGET_STATE_DIR"] = self._env
        self.tmp.cleanup()

    def test_registration_still_describes_device_with_guide(self) -> None:
        desc = self.service.describe()
        self.assertEqual(desc.guide, cg.GUIDE)
        self.assertIn("device.health", desc.commands)

    def test_system_run_and_file_write_refused(self) -> None:
        res = self.service.run_command("system.run", {"command": "id"})
        self.assertFalse(res["ok"])
        self.assertIn("chat-only", res["error"])
        target = Path(self.tmp.name) / "written.txt"
        res = self.service.run_command("file.write", {
            "path": str(target), "data_b64": base64.b64encode(b"x").decode(), "offset": 0})
        self.assertFalse(res["ok"])
        self.assertFalse(target.exists())

    def test_file_read_inside_inbox_goes_through_sdk(self) -> None:
        res = self.service.run_command("file.read", {"path": str(self.inbox / "note.txt"), "offset": 0})
        self.assertTrue(res["ok"], res)
        payload = res["payload"]
        data = payload.get("data_b64") or payload.get("data")
        self.assertEqual(base64.b64decode(data), b"from telegram")

    def test_file_read_outside_inbox_refused(self) -> None:
        res = self.service.run_command("file.read", {"path": "/etc/hostname", "offset": 0})
        self.assertFalse(res["ok"])

    def test_device_health_allowed(self) -> None:
        res = self.service.run_command("device.health", {})
        self.assertTrue(res["ok"], res)


if __name__ == "__main__":
    unittest.main()
