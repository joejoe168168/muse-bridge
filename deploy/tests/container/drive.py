"""Drives the installed gateway against a fake Telegram API (container test).

Runs as root inside the test container after install.sh and add-account.sh.
Points the installed config at a fake Bot API, restarts tg-muse-gateway (which
runs as tg-muse) and checks routing, allowlists, polkit wake/sleep and replies.
Prints ok/FAIL lines; exits 1 on any failure.
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, "/src/gadget-gateway/tests")
from fake_backends import FakeBotAPI, wait_for  # noqa: E402

CFG = "/etc/tg-muse-gateway/config.json"
UNKNOWN = "/var/lib/tg-muse-gateway/unknown_senders.json"
T = {name: os.environ[f"TOKEN_{name.upper()}"] for name in ("alpha", "beta", "gamma")}
OWNER = 111
failures = 0


def check(desc: str, ok: bool, detail: object = "") -> None:
    global failures
    print(f"{'ok  ' if ok else 'FAIL'} {desc}" + (f"  [{detail}]" if detail and not ok else ""))
    failures += 0 if ok else 1


def unit(name: str) -> str:
    return subprocess.run(["systemctl", "show", "-p", "ActiveState", "--value", name],
                          capture_output=True, text=True).stdout.strip()


api = FakeBotAPI()
for name, tok in T.items():
    api.add_bot(tok, int(tok.split(":")[0]), f"{name}_bot")


def texts(name: str) -> list:
    return [c.get("text", "") for c in api.calls(T[name], "sendMessage")]


def reactions(name: str, mid: int) -> list:
    return [c["reaction"][0]["emoji"] if c.get("reaction") else None
            for c in api.calls(T[name], "setMessageReaction") if c["message_id"] == mid]


cfg = json.load(open(CFG))
cfg["telegram_api_base"] = api.base_url
cfg["poll_timeout_sec"] = 1
for acc in cfg["accounts"]:
    if acc["name"] == "alpha":
        acc["wake_timeout_sec"] = 20
    if acc["name"] == "gamma":
        acc["idle_timeout_sec"] = 15
with open(CFG, "w") as fh:  # rewrite in place: keeps root:tg-muse 0640
    json.dump(cfg, fh, indent=2)

subprocess.run(["systemctl", "stop", "musegadget@alpha.service"], check=True)
subprocess.run(["systemctl", "enable", "--now", "tg-muse-gateway.service"], check=True, capture_output=True)
subprocess.run(["systemctl", "restart", "tg-muse-gateway.service"], check=True)
check("every bot publishes its command menu",
      wait_for(lambda: all(api.calls(t, "setMyCommands") for t in T.values()), 30))
# Checked once the gateway is serving: right after `systemctl restart` returns,
# the forked process may not have switched to its User= yet.
pid = subprocess.run(["systemctl", "show", "-p", "MainPID", "--value", "tg-muse-gateway"],
                     capture_output=True, text=True).stdout.strip()
user = subprocess.run(["ps", "-o", "user=", "-p", pid], capture_output=True, text=True).stdout.strip()
check("gateway runs as tg-muse", user == "tg-muse", user)

# Owner -> gamma: polkit start, socket through group membership, reply, reactions.
check("gamma gadget asleep before the first message", unit("musegadget@gamma.service") == "inactive")
mid = api.push(T["gamma"], OWNER, "hello gamma")
check("owner gets gamma's answer, rendered as HTML",
      wait_for(lambda: "<b>hello</b> from gamma" in texts("gamma"), 60), texts("gamma"))
check("gateway woke musegadget@gamma", unit("musegadget@gamma.service") == "active")
wait_for(lambda: len(reactions("gamma", mid)) >= 2, 10)
check("reactions 👀 then 👌", reactions("gamma", mid)[:2] == ["👀", "👌"], reactions("gamma", mid))

# Owner -> beta, which answers only user 222: silent drop, recorded, no wake.
api.push(T["beta"], OWNER, "owner on beta")
check("stranger recorded in unknown_senders.json",
      wait_for(lambda: os.path.exists(UNKNOWN) and '"beta"' in open(UNKNOWN).read(), 20))
check("no reply sent to the stranger", not api.calls(T["beta"], "sendMessage"))
check("beta gadget not woken", unit("musegadget@beta.service") == "inactive")
check("unknown_senders.json is private", oct(os.stat(UNKNOWN).st_mode & 0o777) == "0o600")

# Owner -> alpha: real chat-only SDK with a fake pairing never reaches Muse.
api.push(T["alpha"], OWNER, "hello alpha")
check("gateway starts musegadget@alpha through polkit",
      wait_for(lambda: unit("musegadget@alpha.service") == "active", 20))
check("owner is told the wake timed out", wait_for(lambda: len(texts("alpha")) >= 2, 60), texts("alpha"))

# Idle: the gateway stops gamma again through polkit.
check("gateway stops musegadget@gamma after idle_timeout_sec",
      wait_for(lambda: unit("musegadget@gamma.service") == "inactive", 90, 1))

api.close()
sys.exit(1 if failures else 0)
