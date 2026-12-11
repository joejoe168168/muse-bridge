#!/usr/bin/env python3
"""Run a paired Muse gadget that can chat but not touch the machine.

The Muse Gadget SDK (facebookincubator/muse-gadget-sdk, linux/) lets a paired
Muse run shell commands and read and write files as the gadget's run-as
account. For a Telegram bridge none of that is needed: the gateway only uses
the gadget's local socket to send messages and stream replies. This runner is
the SDK's own `musegadget run`, with the documented extension point
(`Service.run_command`, see linux/AGENTS.md "Building a gadget") narrowed to:

  * device.health                      allowed (read-only status);
  * file.read                          allowed only under --read-root folders
                                       (the bot's Telegram inbox), checked
                                       after resolving symlinks;
  * system.run, file.write, drop-ins   refused.

Everything else (pairing state, reconnects, token rotation, the local socket)
is the SDK's unchanged code. Run it with the SDK's interpreter:

    /opt/tg-muse-gateway/venv/bin/python /opt/tg-muse-gateway/deploy/chatonly_gadget.py \\
        --run-as muse-alpha --read-root /var/lib/tg-muse-inbox/alpha

`--check` prints the policy and exits without connecting.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
from pathlib import Path

log = logging.getLogger("chatonly_gadget")

READ_ROOTS_ENV = "MUSE_CHATONLY_READ_ROOTS"
ALWAYS_ALLOWED = frozenset({"device.health"})

GUIDE = """# Telegram chat bridge (chat-only device)

This device relays the owner's Telegram messages to you and posts your answers
back to Telegram. It is locked down on purpose:

- `system.run` and `file.write` are refused. Do not try to run commands,
  install software or change files on this device; answer in chat instead.
- `file.read` works only for files the user sent through Telegram. Their
  message gives the absolute path, inside this device's inbox folder.
- `device.health` works.

If a task needs a real computer, say so in your reply rather than retrying a
refused command.
"""


def parse_roots(values: list[str] | None, env_value: str | None) -> list[str]:
    raw: list[str] = []
    for item in values or []:
        raw.extend(p for p in item.split(os.pathsep) if p)
    if not raw and env_value:
        raw = [p for p in env_value.split(os.pathsep) if p]
    roots = []
    for p in raw:
        if not os.path.isabs(p):
            raise ValueError(f"read root must be an absolute path: {p!r}")
        roots.append(os.path.realpath(p))
    return roots


def path_within_roots(path: object, roots: list[str]) -> bool:
    """True when `path` resolves (symlinks included) to a file under one of `roots`."""
    if not isinstance(path, str) or not path or "\x00" in path or not os.path.isabs(path):
        return False
    real = os.path.realpath(path)
    for root in roots:
        try:
            if os.path.commonpath([real, root]) == root and real != root:
                return True
        except ValueError:
            continue
    return False


def decide(name: str, params: object, roots: list[str]) -> str | None:
    """None to allow the command, else the refusal message sent to Muse."""
    if name in ALWAYS_ALLOWED:
        return None
    if name == "file.read":
        path = params.get("path") if isinstance(params, dict) else None
        if path_within_roots(path, roots):
            return None
        return ("chat-only device: file.read is limited to files the user sent via Telegram "
                "(this device's inbox folder)")
    return f"chat-only device: {name} is disabled here; answer in chat instead"


def make_service_class(base: type, roots: list[str]) -> type:
    """A subclass of musegadget.service.Service that applies `decide`."""

    class ChatOnlyService(base):  # type: ignore[misc, valid-type]
        def run_command(self, name: str, params: dict, timeout_ms: int | None = None) -> dict:
            refusal = decide(name, params, roots)
            if refusal is not None:
                log.warning("refused %s from Muse", name)
                return {"ok": False, "error": refusal}
            log.info("allowed %s", name)
            return super().run_command(name, params, timeout_ms)

    ChatOnlyService.__name__ = ChatOnlyService.__qualname__ = "ChatOnlyService"
    return ChatOnlyService


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Chat-only Muse gadget (no shell, no file writes)")
    ap.add_argument("--run-as", default=os.environ.get("MUSEGADGET_RUN_AS"),
                    help="account whose permissions file.read uses (required as root)")
    ap.add_argument("--read-root", action="append",
                    help=f"folder file.read may read (repeatable; default ${READ_ROOTS_ENV})")
    ap.add_argument("--check", action="store_true", help="print the policy and exit")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    try:
        roots = parse_roots(args.read_root, os.environ.get(READ_ROOTS_ENV))
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    if args.check:
        print("allowed: " + ", ".join(sorted(ALWAYS_ALLOWED)))
        print("file.read under: " + (", ".join(roots) if roots else "(nowhere)"))
        print("refused: system.run, file.write, drop-in commands")
        return 0

    from musegadget import __version__, config, error_report, identity, tls
    from musegadget.executor import Account, Executor
    from musegadget.service import Service

    try:
        tls.client_context()
    except tls.TrustStoreError as exc:
        # Same exit code as `musegadget run`: the unit's RestartPreventExitStatus=78
        # stops a restart loop until the system trust store is fixed.
        print(f"Unsafe or unreadable system trust store: {exc}", file=sys.stderr)
        return 78
    if os.geteuid() == 0:
        if not args.run_as:
            print("Pass --run-as ACCOUNT (or set MUSEGADGET_RUN_AS).", file=sys.stderr)
            return 1
        try:
            account = Account.lookup(args.run_as)
        except KeyError:
            print(f"Account {args.run_as!r} does not exist.", file=sys.stderr)
            return 1
        if account.uid == 0:
            print("Refusing to run commands as root; use an unprivileged account.", file=sys.stderr)
            return 1
    else:
        account = Account.current()
    try:
        sdk_token = config.sdk_token()
    except ValueError as exc:
        log.warning("running without an SDK token: %s", exc)
        sdk_token = None

    # No drop-in commands: an owner's commands.d would widen what Muse can do.
    executor = Executor(account, ())
    cls = make_service_class(Service, roots)
    log.info("chat-only musegadget %s: file.read as %s under %s", __version__, account.name,
             ", ".join(roots) or "(nowhere)")

    async def run() -> None:
        service = cls(identity=identity.load_or_create(), executor=executor,
                      sdk_token=sdk_token, guide=GUIDE)
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(signum, service.stop)
        server = await service.serve_local(config.socket_path())
        try:
            await service.run()
        finally:
            server.close()

    try:
        from musegadget import reaper
        reaper.start_child_reaper()
    except Exception as exc:  # the reaper only tidies zombie children
        log.warning("child reaper unavailable: %s", exc)
    with error_report.watch_run(__version__):
        asyncio.run(run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
