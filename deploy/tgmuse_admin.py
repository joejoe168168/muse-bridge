#!/usr/bin/env python3
"""File-level helpers for deploy/install.sh and deploy/add-account.sh.

Kept in Python (standard library only) so they can be tested without root:

  init-config     write the first /etc/tg-muse-gateway/config.json
  import-pairing  copy identity.json, pairing.json and sdk_token from a tar
                  file or folder made on the Bluetooth pairing machine
  add-account     add one bot to the config (bot token read from stdin)
  probe           wait until a gadget socket answers `muse_name`

Secrets (bot tokens, the SDK token) are never printed or put on a command line.
"""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import socket
import sys
import tarfile
import tempfile
import time
from pathlib import Path

NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,23}")
BOT_TOKEN_RE = re.compile(r"[0-9]{5,16}:[A-Za-z0-9_-]{30,64}")
# Same check as musegadget.config._SDK_TOKEN at the pinned SDK commit.
SDK_TOKEN_RE = re.compile(r"mgst_[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]")
PAIRING_FILES = ("identity.json", "pairing.json", "sdk_token")
MAX_STATE_FILE = 64 * 1024

GATEWAY_DIR = Path(__file__).resolve().parent.parent / "gadget-gateway"

DEFAULTS = {
    "idle_timeout_sec": 600,
    "wake_timeout_sec": 600,
    "reply_timeout_sec": 300,
    "use_side_chat": True,
    "notify_on_wake": True,
    "parse_mode": "HTML",
    "ambient_max": 30,
    "ambient_window_sec": 86400,
    "chat_only": True,
    "reactions": True,
}


class AdminError(Exception):
    pass


def _ids(values: list[str] | None) -> list[int]:
    out = []
    for v in values or []:
        v = v.strip()
        if not re.fullmatch(r"-?[0-9]{1,20}", v):
            raise AdminError(f"not a numeric Telegram ID: {v!r} (use @userinfobot to find yours)")
        out.append(int(v))
    return out


def _write_atomic(path: Path, data: bytes, mode: int, like: Path | None = None) -> None:
    """Write `data` to `path` via a temp file in the same folder, then rename.

    Ownership is copied from `like` (or the existing file) when running as root,
    so a config that is root:tg-muse 0640 stays that way.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    ref = like if like is not None else (path if path.exists() else None)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        if ref is not None and os.geteuid() == 0:
            st = ref.stat()
            os.chown(tmp, st.st_uid, st.st_gid)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _load_gateway():
    sys.path.insert(0, str(GATEWAY_DIR))
    import importlib.util
    spec = importlib.util.spec_from_file_location("tg_gateway_check", GATEWAY_DIR / "tg_muse_ondemand_gateway.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["tg_gateway_check"] = mod
    spec.loader.exec_module(mod)
    return mod


# --- init-config -------------------------------------------------------------

def init_config(path: Path, owner_ids: list[int], inbox_dir: str, state_dir: str) -> bool:
    """Create the config if it does not exist. Returns False when it already did."""
    if path.exists():
        return False
    if not owner_ids:
        raise AdminError("give at least one --owner-id (your numeric Telegram user ID)")
    cfg = {
        "allowed_user_ids": owner_ids,
        "allowed_chat_ids": [],
        "state_file": f"{state_dir}/state.json",
        "turn_db": f"{state_dir}/turns.sqlite3",
        "inbox_dir": inbox_dir,
        "inbox_max_bytes": 20 * 1024 * 1024,
        "inbox_retention_sec": 86400,
        "unknown_senders_file": f"{state_dir}/unknown_senders.json",
        "hooks": {"on_record_script": ""},
        "defaults": dict(DEFAULTS),
        "accounts": [],
    }
    _write_atomic(path, (json.dumps(cfg, indent=2, ensure_ascii=False) + "\n").encode(), 0o640)
    return True


# --- import-pairing ----------------------------------------------------------

def _read_pairing_source(src: Path) -> dict[str, bytes]:
    found: dict[str, bytes] = {}
    if src.is_dir():
        for name in PAIRING_FILES:
            p = src / name
            if p.is_symlink() or not p.is_file():
                continue
            if p.stat().st_size > MAX_STATE_FILE:
                raise AdminError(f"{name} is too large to be a pairing file")
            found[name] = p.read_bytes()
        return found
    try:
        tar = tarfile.open(src, "r:*")
    except (tarfile.TarError, OSError) as exc:
        raise AdminError(f"cannot read {src}: {exc}") from exc
    with tar:
        for member in tar.getmembers():
            base = posixpath.basename(member.name.rstrip("/"))
            if base not in PAIRING_FILES:
                continue
            if not member.isfile():
                raise AdminError(f"{member.name} in the archive is not a regular file")
            if member.size > MAX_STATE_FILE:
                raise AdminError(f"{member.name} is too large to be a pairing file")
            if base in found:
                raise AdminError(f"the archive holds more than one {base}")
            fh = tar.extractfile(member)
            found[base] = fh.read() if fh else b""
    return found


def import_pairing(src: Path, state_dir: Path, force: bool = False, write: bool = True) -> str:
    """Validate and install the pairing files; returns a short description.

    With write=False only validates (add-account.sh runs that first, so a bad
    archive is refused before any account or folder is created)."""
    files = _read_pairing_source(src)
    missing = [n for n in PAIRING_FILES if n not in files]
    if missing:
        raise AdminError(
            f"{src} lacks {', '.join(missing)}. Pack all three from the pairing machine: "
            "sudo tar -C STATE_DIR -cf NAME.tar identity.json pairing.json sdk_token")
    try:
        identity = json.loads(files["identity.json"])
        pairing = json.loads(files["pairing.json"])
    except ValueError as exc:
        raise AdminError(f"identity.json or pairing.json is not valid JSON: {exc}") from exc
    if not isinstance(identity, dict) or not identity.get("mac"):
        raise AdminError("identity.json has no device identity (\"mac\")")
    if not isinstance(pairing, dict) or not pairing:
        raise AdminError("pairing.json is empty: this device was never paired")
    # Same rule as the pinned SDK's config.pairing_problem(), which otherwise
    # refuses to start the gadget only after the account has been created.
    if not all(isinstance(pairing.get(k), str) and pairing[k].strip()
               for k in ("access_token", "refresh_token")):
        raise AdminError("pairing.json lacks the device tokens: pairing did not finish; pair again")
    token = files["sdk_token"].decode("utf-8", "replace").strip()
    if not SDK_TOKEN_RE.fullmatch(token):
        raise AdminError("sdk_token is not a valid SDK token from gadgets.muse.ai")

    current = state_dir / "pairing.json"
    if current.exists() and current.read_bytes() != files["pairing.json"] and not force:
        raise AdminError(f"{state_dir} already holds a different pairing; pass --force to replace it")
    if not write:
        return f"device {identity['mac']}"
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(state_dir, 0o700)
    for name in PAIRING_FILES:
        data = files[name] if name != "sdk_token" else (token + "\n").encode()
        _write_atomic(state_dir / name, data, 0o600)
    return f"device {identity['mac']}"


# --- add-account ------------------------------------------------------------

def add_account(path: Path, name: str, token: str, allow_users: list[int], only: bool,
                replace: bool, inbox_group: str | None = None, write: bool = True) -> dict:
    if not NAME_RE.fullmatch(name):
        raise AdminError("account name: 1-24 of a-z 0-9 _ -, starting with a letter or digit")
    token = token.strip()
    if not BOT_TOKEN_RE.fullmatch(token):
        raise AdminError("that does not look like a bot token from @BotFather (digits:letters)")
    if only and not allow_users:
        raise AdminError("--only needs at least one --allow-user")
    cfg = json.loads(path.read_text(encoding="utf-8"))
    accounts = cfg.setdefault("accounts", [])
    others = [a for a in accounts if a.get("name") != name]
    if len(others) != len(accounts) and not replace:
        raise AdminError(f"account {name!r} is already in {path}; pass --replace to change it")
    for other in others:
        if other.get("bot_token") == token:
            raise AdminError(f"that bot token is already used by account {other.get('name')!r}; "
                             "every Muse account needs its own bot")
    previous = next((item for item in accounts if item.get("name") == name), None)
    entry = dict(previous) if previous is not None else {
        "name": name,
        "socket_path": f"/run/musegadget-{name}/musegadget.sock",
        "systemd_unit": f"musegadget@{name}.service",
        "inbox_group": f"muse-{name}",
    }
    entry["bot_token"] = token
    if inbox_group is not None:
        entry["inbox_group"] = inbox_group
    if allow_users:
        entry["allowed_user_ids"] = allow_users
    if only:
        entry["inherit_global_allowlist"] = False
    position = next((i for i, a in enumerate(accounts) if a.get("name") == name), len(accounts))
    new_accounts = others[:position] + [entry] + others[position:]
    cfg["accounts"] = new_accounts

    data = (json.dumps(cfg, indent=2, ensure_ascii=False) + "\n").encode()
    # Validate with the gateway's own loader before replacing the live file.
    gw = _load_gateway()
    fd, tmp = tempfile.mkstemp(prefix=".check.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        gw.load_config(tmp)
    except ValueError as exc:
        raise AdminError(f"the gateway would reject this config: {exc}") from exc
    finally:
        os.unlink(tmp)
    if write:
        _write_atomic(path, data, 0o640)
    shown = {k: v for k, v in entry.items() if k != "bot_token"}
    shown["bot_id"] = token.split(":", 1)[0]
    return shown


# --- probe ------------------------------------------------------------------

def probe(sock_path: str, timeout: float) -> str:
    deadline = time.monotonic() + timeout
    last = "socket not there yet"
    while time.monotonic() < deadline:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(5)
                s.connect(sock_path)
                s.sendall(b'{"op": "muse_name"}\n')
                buf = b""
                while not buf.endswith(b"\n"):
                    chunk = s.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
            res = json.loads(buf or b"{}")
            if res.get("ok"):
                return str(res.get("muse_name") or "(unnamed)")
            last = str(res.get("error") or "not connected to Muse yet")
        except (OSError, ValueError) as exc:
            last = str(exc)
        time.sleep(2)
    raise AdminError(f"gadget did not come up within {int(timeout)}s: {last}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init-config")
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--owner-id", action="append", default=[])
    p.add_argument("--inbox-dir", default="/var/lib/tg-muse-inbox")
    p.add_argument("--state-dir", default="/var/lib/tg-muse-gateway")

    p = sub.add_parser("import-pairing")
    p.add_argument("--from", dest="src", type=Path, required=True)
    p.add_argument("--state-dir", type=Path, required=True)
    p.add_argument("--force", action="store_true")
    p.add_argument("--check-only", action="store_true", help="validate, change nothing")

    p = sub.add_parser("add-account")
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--allow-user", action="append", default=[])
    p.add_argument("--only", action="store_true")
    p.add_argument("--replace", action="store_true")
    p.add_argument("--check-only", action="store_true", help="validate, change nothing")

    p = sub.add_parser("probe")
    p.add_argument("--socket", required=True)
    p.add_argument("--timeout", type=float, default=90)

    args = ap.parse_args(argv)
    try:
        if args.cmd == "init-config":
            made = init_config(args.config, _ids(args.owner_id), args.inbox_dir, args.state_dir)
            print(f"wrote {args.config}" if made else f"{args.config} exists; left unchanged")
        elif args.cmd == "import-pairing":
            what = import_pairing(args.src, args.state_dir, args.force, write=not args.check_only)
            if args.check_only:
                print(f"pairing for {what} looks good")
            else:
                print(f"imported pairing for {what} into {args.state_dir}")
        elif args.cmd == "add-account":
            token = sys.stdin.readline()
            shown = add_account(args.config, args.name, token, _ids(args.allow_user), args.only,
                                args.replace, write=not args.check_only)
            if not args.check_only:
                print(json.dumps(shown, indent=2))
        elif args.cmd == "probe":
            print(probe(args.socket, args.timeout))
    except AdminError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
