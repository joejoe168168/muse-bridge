"""Fake Telegram Bot API (many bots) and fake musegadget sockets for tests.

FakeBotAPI serves /bot<TOKEN>/<method> for any number of bot tokens on one
local port, so a gateway with several accounts can run against it unchanged
(telegram_api_base = fake.base_url). FakeGadget speaks the subset of the
musegadget local-socket protocol the gateway uses: muse_name, subscribe_chat
and plain message requests, which it ACKs and answers with chat events in the
same shape as the real service (see inject_faults.FakeMuse).
"""
from __future__ import annotations

import json
import os
import queue
import socket
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class _Bot:
    def __init__(self, token: str, bot_id: int, username: str) -> None:
        self.token = token
        self.bot_id = bot_id
        self.username = username
        self.updates: list[dict[str, Any]] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.next_update_id = 1000
        self.next_msg_id = 5000


class FakeBotAPI:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.bots: dict[str, _Bot] = {}
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:
                pass

            def _json(self, code: int, payload: dict) -> None:
                body = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    payload = json.loads(raw or b"{}")
                except ValueError:
                    payload = {}
                parts = self.path.split("?")[0].strip("/").split("/")
                if len(parts) != 2 or not parts[0].startswith("bot"):
                    return self._json(404, {"ok": False, "description": "Not Found"})
                token, method = parts[0][3:], parts[1]
                code, body = fake._handle(token, method, payload)
                return self._json(code, body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def add_bot(self, token: str, bot_id: int, username: str) -> None:
        with self.lock:
            self.bots[token] = _Bot(token, bot_id, username)

    def push(self, token: str, from_id: int, text: str, chat_id: int | None = None,
             chat_type: str = "private", username: str = "") -> int:
        """Queue an incoming message for one bot; returns its message_id."""
        with self.lock:
            bot = self.bots[token]
            bot.next_update_id += 1
            bot.next_msg_id += 1
            sender: dict[str, Any] = {"id": from_id, "is_bot": False, "first_name": f"User{from_id}"}
            if username:
                sender["username"] = username
            bot.updates.append({
                "update_id": bot.next_update_id,
                "message": {
                    "message_id": bot.next_msg_id,
                    "date": int(time.time()),
                    "chat": {"id": chat_id if chat_id is not None else from_id, "type": chat_type},
                    "from": sender,
                    "text": text,
                },
            })
            return bot.next_msg_id

    def calls(self, token: str, method: str | None = None) -> list[dict[str, Any]]:
        with self.lock:
            return [p for m, p in self.bots[token].calls if method is None or m == method]

    def _handle(self, token: str, method: str, payload: dict[str, Any]) -> tuple[int, dict]:
        with self.lock:
            bot = self.bots.get(token)
            if bot is None:
                return 401, {"ok": False, "error_code": 401, "description": "Unauthorized"}
            if method != "getUpdates":
                bot.calls.append((method, payload))
            if method == "getMe":
                return 200, {"ok": True, "result": {"id": bot.bot_id, "is_bot": True,
                                                    "first_name": bot.username,
                                                    "username": bot.username}}
            if method == "sendMessage":
                bot.next_msg_id += 1
                return 200, {"ok": True, "result": {
                    "message_id": bot.next_msg_id, "date": int(time.time()),
                    "chat": {"id": payload.get("chat_id"), "type": "private"},
                    "text": payload.get("text") or ""}}
        if method == "getUpdates":
            return 200, {"ok": True, "result": self._take(token, payload.get("offset"))}
        return 200, {"ok": True, "result": True}

    def _take(self, token: str, offset: int | None) -> list[dict[str, Any]]:
        deadline = time.time() + 1.0
        while True:
            with self.lock:
                bot = self.bots[token]
                if offset is not None:
                    bot.updates = [u for u in bot.updates if u["update_id"] >= offset]
                if bot.updates:
                    return list(bot.updates)
            if time.time() > deadline:
                return []
            time.sleep(0.05)


class FakeGadget:
    """One musegadget local socket that answers every message with `reply_text`."""

    def __init__(self, path: str, muse_name: str = "FakeMuse", reply_text: str = "fake reply",
                 ready=None) -> None:
        self.path = path
        self.muse_name = muse_name
        # Optional callable: while it returns False, muse_name reports "not
        # connected", like a gadget whose service is up but not registered yet.
        self.ready = ready
        self.reply_text = reply_text
        self.seq = 100
        self.lock = threading.Lock()
        self.subs: list[queue.Queue] = []
        self.messages: list[dict[str, Any]] = []
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(16)
        self._closed = False
        threading.Thread(target=self._accept_loop, daemon=True).start()

    def close(self) -> None:
        self._closed = True
        for q in list(self.subs):
            q.put(None)
        try:
            self.srv.close()
        except OSError:
            pass

    def received(self) -> list[str]:
        with self.lock:
            return [m.get("message", "") for m in self.messages]

    def _accept_loop(self) -> None:
        while not self._closed:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        f = conn.makefile("rwb")
        try:
            line = f.readline()
            if not line:
                return
            req = json.loads(line)
            op = req.get("op")
            if op == "muse_name":
                if self.ready is not None and not self.ready():
                    resp = {"ok": False, "error": "not connected"}
                else:
                    resp = {"ok": True, "muse_name": self.muse_name}
                f.write((json.dumps(resp) + "\n").encode())
                f.flush()
                return
            if op == "subscribe_chat":
                f.write(b'{"type":"ready"}\n')
                f.flush()
                q: queue.Queue = queue.Queue()
                with self.lock:
                    self.subs.append(q)
                while True:
                    ev = q.get()
                    if ev is None:
                        return
                    f.write((json.dumps(ev) + "\n").encode())
                    f.flush()
            with self.lock:
                seq = self.seq
                self.seq += 1
                self.messages.append(req)
                parent = f"u{len(self.messages)}"
            ack = {"ok": True, "message_id": parent, "seq": seq, "session_id": req.get("session_id")}
            f.write((json.dumps(ack) + "\n").encode())
            f.flush()
            threading.Thread(target=self._reply, args=(parent, req.get("session_id")), daemon=True).start()
        except (OSError, ValueError):
            pass
        finally:
            for closer in (f.close, conn.close):
                try:
                    closer()
                except OSError:
                    pass

    def _event(self, name: str, payload: dict[str, Any], session_id: str | None) -> None:
        with self.lock:
            seq = self.seq
            self.seq += 1
            subs = list(self.subs)
        record: dict[str, Any] = {"type": "event", "seq": seq, "event": name, "payload": payload}
        if session_id:
            record["session_id"] = session_id
            payload.setdefault("session_id", session_id)
        for q in subs:
            q.put({"type": "chat_event", "event": record})

    def _reply(self, parent: str, session_id: str | None) -> None:
        time.sleep(0.3)
        mid = f"m-{uuid.uuid4().hex[:8]}"
        self._event("agent.status", {"status": "running", "activity_code": "working"}, session_id)
        self._event("delta.message_start", {"message_id": mid, "reply_to_message_id": parent,
                                            "role": "assistant"}, session_id)
        self._event("delta.text_append", {"message_id": mid, "reply_to_message_id": parent,
                                          "role": "assistant", "text": self.reply_text}, session_id)
        self._event("delta.message_done", {"message_id": mid, "reply_to_message_id": parent,
                                           "role": "assistant"}, session_id)
        self._event("task.status", {"status": "completed", "task_id": f"t-{uuid.uuid4().hex[:6]}",
                                    "reply_to_message_id": parent}, session_id)


def wait_for(pred, timeout: float = 20.0, step: float = 0.1) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(step)
    return bool(pred())
