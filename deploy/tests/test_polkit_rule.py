#!/usr/bin/env python3
"""Evaluates deploy/polkit/50-tg-muse-gateway.rules with Node and a stub
`polkit` object, the same way polkitd's JavaScript engine calls it."""
from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

RULE = Path(__file__).resolve().parent.parent / "polkit" / "50-tg-muse-gateway.rules"

HARNESS = r"""
const fs = require("fs");
const rules = [];
const polkit = {
  Result: { YES: "yes", NO: "no", AUTH_ADMIN: "auth_admin", NOT_HANDLED: null },
  addRule: (fn) => rules.push(fn),
  log: () => {},
};
new Function("polkit", fs.readFileSync(process.argv[1], "utf8"))(polkit);
const cases = JSON.parse(process.argv[2]);
const out = cases.map(([id, user, details]) => {
  const action = { id, lookup: (k) => details[k] };
  for (const fn of rules) {
    const r = fn(action, { user });
    if (r !== null && r !== undefined) return r;
  }
  return null;
});
console.log(JSON.stringify(out));
"""

MANAGE = "org.freedesktop.systemd1.manage-units"


@unittest.skipUnless(shutil.which("node"), "node not installed")
class PolkitRuleTest(unittest.TestCase):
    def _eval(self, cases: list) -> list:
        res = subprocess.run(["node", "-e", HARNESS, str(RULE), json.dumps(cases)],
                             capture_output=True, text=True, timeout=30, check=True)
        return json.loads(res.stdout)

    def test_gateway_may_start_and_stop_only_gadget_instances(self) -> None:
        cases = [
            [MANAGE, "tg-muse", {"unit": "musegadget@alpha.service", "verb": "start"}],
            [MANAGE, "tg-muse", {"unit": "musegadget@alpha.service", "verb": "stop"}],
            [MANAGE, "tg-muse", {"unit": "musegadget@a-1_b.service", "verb": "restart"}],
        ]
        self.assertEqual(self._eval(cases), ["yes", "yes", "yes"])

    def test_everything_else_is_left_to_polkit_defaults(self) -> None:
        cases = [
            [MANAGE, "tg-muse", {"unit": "ssh.service", "verb": "stop"}],
            [MANAGE, "tg-muse", {"unit": "musegadget.service", "verb": "start"}],
            [MANAGE, "tg-muse", {"unit": "musegadget@.service", "verb": "start"}],
            [MANAGE, "tg-muse", {"unit": "musegadget@../x.service", "verb": "start"}],
            [MANAGE, "tg-muse", {"unit": "musegadget@alpha.service.d", "verb": "start"}],
            [MANAGE, "tg-muse", {"unit": "musegadget@Alpha.service", "verb": "start"}],
            [MANAGE, "tg-muse", {"unit": "musegadget@alpha.service", "verb": "reload"}],
            [MANAGE, "tg-muse", {"unit": "musegadget@alpha.service"}],
            [MANAGE, "ubuntu", {"unit": "musegadget@alpha.service", "verb": "start"}],
            ["org.freedesktop.systemd1.manage-unit-files", "tg-muse",
             {"unit": "musegadget@alpha.service", "verb": "start"}],
            ["org.freedesktop.login1.reboot", "tg-muse", {}],
        ]
        self.assertEqual(self._eval(cases), [None] * len(cases))


if __name__ == "__main__":
    unittest.main()
