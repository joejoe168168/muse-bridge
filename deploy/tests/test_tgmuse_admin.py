#!/usr/bin/env python3
"""Tests for deploy/tgmuse_admin.py (runs without root)."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_ADMIN = _HERE.parent / "tgmuse_admin.py"
_spec = importlib.util.spec_from_file_location("tgmuse_admin", _ADMIN)
adm = importlib.util.module_from_spec(_spec)
sys.modules["tgmuse_admin"] = adm
_spec.loader.exec_module(adm)

sys.path.insert(0, str(_HERE.parent.parent / "gadget-gateway" / "tests"))
from fake_backends import FakeGadget  # noqa: E402

SDK_TOKEN = "mgst_" + "A" * 42 + "Q"
BOT_A = "1234567:" + "a" * 35
BOT_B = "7654321:" + "b" * 35


def _tar(path: Path, files: dict[str, bytes], prefix: str = "", symlink: str | None = None) -> Path:
    with tarfile.open(path, "w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(prefix + name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        if symlink:
            info = tarfile.TarInfo(prefix + symlink)
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/shadow"
            tar.addfile(info)
    return path


GOOD = {
    "identity.json": b'{"mac": "02:11:22:33:44:55"}',
    "pairing.json": b'{"noise_host": "x", "access_token": "fake-access", "refresh_token": "fake-refresh"}',
    "sdk_token": (SDK_TOKEN + "\n").encode(),
}


class ImportPairingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.state = self.base / "state" / "musegadget-alpha"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_imports_tar_with_private_permissions(self) -> None:
        src = _tar(self.base / "alpha.tar", GOOD, prefix="./")
        what = adm.import_pairing(src, self.state)
        self.assertIn("02:11:22:33:44:55", what)
        self.assertEqual(oct(self.state.stat().st_mode & 0o777), "0o700")
        for name in adm.PAIRING_FILES:
            self.assertEqual(oct((self.state / name).stat().st_mode & 0o777), "0o600")
        self.assertEqual((self.state / "sdk_token").read_text().strip(), SDK_TOKEN)

    def test_imports_folder(self) -> None:
        src = self.base / "folder"
        src.mkdir()
        for name, data in GOOD.items():
            (src / name).write_bytes(data)
        adm.import_pairing(src, self.state)
        self.assertTrue((self.state / "pairing.json").is_file())

    def test_rejects_symlink_member_and_missing_files(self) -> None:
        bad = dict(GOOD)
        del bad["identity.json"]
        src = _tar(self.base / "link.tar", bad, symlink="identity.json")
        with self.assertRaisesRegex(adm.AdminError, "not a regular file"):
            adm.import_pairing(src, self.state)
        src = _tar(self.base / "missing.tar", bad)
        with self.assertRaisesRegex(adm.AdminError, "identity.json"):
            adm.import_pairing(src, self.state)
        self.assertFalse(self.state.exists())

    def test_rejects_unpaired_device_and_bad_token(self) -> None:
        unpaired = dict(GOOD, **{"pairing.json": b"{}"})
        with self.assertRaisesRegex(adm.AdminError, "never paired"):
            adm.import_pairing(_tar(self.base / "u.tar", unpaired), self.state)
        # What the reviewer's fixture looked like: the pinned SDK refuses it.
        no_tokens = dict(GOOD, **{"pairing.json": b'{"noise_host": "x", "access_token": " "}'})
        with self.assertRaisesRegex(adm.AdminError, "device tokens"):
            adm.import_pairing(_tar(self.base / "n.tar", no_tokens), self.state)
        badtok = dict(GOOD, sdk_token=b"mgst_short")
        with self.assertRaisesRegex(adm.AdminError, "SDK token"):
            adm.import_pairing(_tar(self.base / "t.tar", badtok), self.state)

    def test_refuses_to_replace_a_different_pairing_without_force(self) -> None:
        adm.import_pairing(_tar(self.base / "a.tar", GOOD), self.state)
        other = dict(GOOD, **{"pairing.json": b'{"noise_host": "y", "access_token": "a", "refresh_token": "r"}'})
        src = _tar(self.base / "b.tar", other)
        with self.assertRaisesRegex(adm.AdminError, "--force"):
            adm.import_pairing(src, self.state)
        adm.import_pairing(src, self.state, force=True)
        self.assertIn(b'"y"', (self.state / "pairing.json").read_bytes())
        # Re-importing the same pairing is fine.
        adm.import_pairing(src, self.state)


class ConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "etc" / "config.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_init_then_add_accounts(self) -> None:
        self.assertTrue(adm.init_config(self.cfg, [111], "/var/lib/tg-muse-inbox", "/var/lib/tg-muse-gateway"))
        self.assertFalse(adm.init_config(self.cfg, [111], "/x", "/y"))
        self.assertEqual(oct(self.cfg.stat().st_mode & 0o777), "0o640")

        shown = adm.add_account(self.cfg, "alpha", BOT_A + "\n", [], False, False)
        self.assertNotIn("bot_token", shown)
        self.assertEqual(shown["bot_id"], "1234567")
        adm.add_account(self.cfg, "beta", BOT_B, [222], True, False)
        data = json.loads(self.cfg.read_text())
        self.assertEqual([a["name"] for a in data["accounts"]], ["alpha", "beta"])
        beta = data["accounts"][1]
        self.assertEqual((beta["allowed_user_ids"], beta["inherit_global_allowlist"]), ([222], False))
        self.assertEqual(beta["socket_path"], "/run/musegadget-beta/musegadget.sock")
        self.assertEqual(oct(self.cfg.stat().st_mode & 0o777), "0o640")

        gw = adm._load_gateway()
        cfg = gw.load_config(self.cfg)
        self.assertEqual(gw.effective_allowlist(cfg, cfg.accounts[1])[0], {222})
        self.assertTrue(cfg.accounts[0].chat_only)

    def test_add_account_refusals(self) -> None:
        adm.init_config(self.cfg, [111], "/i", "/s")
        adm.add_account(self.cfg, "alpha", BOT_A, [], False, False)
        cases = [
            (("alpha", BOT_B, [], False, False), "--replace"),
            (("beta", BOT_A, [], False, False), "already used"),
            (("beta", "not-a-token", [], False, False), "BotFather"),
            (("Bad Name", BOT_B, [], False, False), "account name"),
            (("beta", BOT_B, [], True, False), "--only"),
        ]
        before = self.cfg.read_bytes()
        for args, msg in cases:
            with self.assertRaisesRegex(adm.AdminError, msg):
                adm.add_account(self.cfg, *args)
        self.assertEqual(self.cfg.read_bytes(), before)
        adm.add_account(self.cfg, "alpha", BOT_B, [333], False, True)
        data = json.loads(self.cfg.read_text())
        self.assertEqual(len(data["accounts"]), 1)
        self.assertEqual(data["accounts"][0]["allowed_user_ids"], [333])

    def test_check_only_validates_without_writing(self) -> None:
        adm.init_config(self.cfg, [111], "/i", "/s")
        before = self.cfg.read_bytes()
        adm.add_account(self.cfg, "alpha", BOT_A, [], False, False, write=False)
        self.assertEqual(self.cfg.read_bytes(), before)
        with self.assertRaises(adm.AdminError):
            adm.add_account(self.cfg, "alpha", "bad", [], False, False, write=False)
        state = Path(self.tmp.name) / "state"
        src = _tar(Path(self.tmp.name) / "a.tar", GOOD)
        adm.import_pairing(src, state, write=False)
        self.assertFalse(state.exists())

    def test_cli_reads_token_from_stdin_and_never_prints_it(self) -> None:
        subprocess.run([sys.executable, str(_ADMIN), "init-config", "--config", str(self.cfg),
                        "--owner-id", "111"], check=True, capture_output=True)
        res = subprocess.run([sys.executable, str(_ADMIN), "add-account", "--config", str(self.cfg),
                              "--name", "alpha"], input=BOT_A + "\n", text=True, capture_output=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn(BOT_A.split(":")[1], res.stdout + res.stderr)
        res = subprocess.run([sys.executable, str(_ADMIN), "init-config", "--config", str(self.cfg) + ".2",
                              "--owner-id", "@me"], capture_output=True, text=True)
        self.assertEqual(res.returncode, 1)
        self.assertIn("numeric Telegram ID", res.stderr)


class ProbeTest(unittest.TestCase):
    def test_probe_waits_for_registration(self) -> None:
        tmp = tempfile.mkdtemp(prefix="pr-")
        sock = os.path.join(tmp, "g.sock")
        state = {"ready": False}
        gadget = FakeGadget(sock, muse_name="Alpha", ready=lambda: state["ready"])
        try:
            with self.assertRaisesRegex(adm.AdminError, "not connected"):
                adm.probe(sock, timeout=0.5)
            state["ready"] = True
            self.assertEqual(adm.probe(sock, timeout=5), "Alpha")
        finally:
            gadget.close()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
