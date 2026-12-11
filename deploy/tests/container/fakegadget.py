"""Test-only stand-in for the Muse SDK in musegadget@gamma (container test).

It listens on the same socket path, with the same owner and mode, as the real
chat-only gadget, and answers every message with a fixed Markdown reply.
"""
import grp
import os
import sys
import time

sys.path.insert(0, "/src/gadget-gateway/tests")
from fake_backends import FakeGadget  # noqa: E402

sock = os.environ["MUSEGADGET_SOCKET"]
gadget = FakeGadget(sock, muse_name="Gamma", reply_text="**hello** from gamma")
os.chown(sock, 0, grp.getgrnam(os.environ["MUSEGADGET_RUN_AS"]).gr_gid)
os.chmod(sock, 0o660)
print("fake gadget listening on", sock, flush=True)
while True:
    time.sleep(3600)
