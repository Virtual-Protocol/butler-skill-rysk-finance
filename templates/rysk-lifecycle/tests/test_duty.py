"""duty.py run against scripted accounts and clocks, offline.

    python3 -m unittest discover -s tests -v
"""
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = "/skills/rysk-finance/scripts"
MAIN = "0x9999000000000000000000000000000000000009"
DUTY_WALLET = "0xAbC0000000000000000000000000000000000001"
EXPIRY = 1796976000
HOUR = 3600


class BevoError(Exception):
    pass


def put(strike=1400, size=0.5, spot=1502.0, expiry=EXPIRY):
    return {"instrument": "ETH-11DEC26-%d-P" % strike, "underlying": "ETH", "strike": strike, "size": -size,
            "expirySec": expiry, "spotUsd": spot}


def settled(strike=1400, assigned=False):
    received = ([{"amount": 0.5, "symbol": "UETH", "address": "0xbe"}] if assigned else
                [{"amount": 700, "symbol": "USDC", "address": "0xb8"}])
    return {"instrument": "ETH-11DEC26-%d-P" % strike, "assigned": assigned, "received": received}


class Fake:
    BevoError = BevoError

    def __init__(self, times, accounts, state=None, rows=(), down=False):
        self.times, self.accounts, self.state = list(times), accounts, dict(state or {})
        self.rows, self.down = list(rows), down
        self.notes, self.statuses, self.logs, self.calls = [], [], [], []
        self.now = self.times[0]

    def log(self, m):
        self.logs.append(m)

    def notify(self, text, **kw):
        self.notes.append(text)

    def status(self, name, **values):
        self.statuses.append((name, values))

    def platform_balances(self):
        return [{"siteUrl": "https://app.rysk.finance", "account": a.lower()} for a in self.rows]

    def read(self, path, params=None):
        return {"wallets": [{"walletId": "w-1", "label": "weekly-puts", "address": DUTY_WALLET}]}

    def ticks(self):
        for t in self.times:
            self.now = t
            yield {}

    def spawned(self, argv, **kw):
        assert argv[1] == SCRIPTS + "/rysk.py" and argv[2] == "account", argv
        self.calls.append(argv)
        wallet = argv[argv.index("--wallet") + 1] if "--wallet" in argv else MAIN
        if self.down:
            return subprocess.CompletedProcess(argv, 1, json.dumps({"ok": False}), "error: down")
        view = dict({"positions": [], "settled": []}, **self.accounts.get(wallet, {}))
        return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "wallet": wallet, "account": view}), "")


def run(fake, settings=None):
    sys.modules["bevo"] = fake
    spec = importlib.util.spec_from_file_location("duty_under_test", ROOT / "duty.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch("time.time", lambda: fake.now), mock.patch("subprocess.run", fake.spawned), \
            mock.patch.dict(os.environ, {"PARAMS": json.dumps({"RYSK_SCRIPTS": SCRIPTS, **(settings or {})})}):
        spec.loader.exec_module(module)
    return fake


class Lifecycle(unittest.TestCase):
    def test_watches_quietly_until_the_day_before(self):
        f = run(Fake([EXPIRY - 5 * 86400], {MAIN: {"positions": [put()]}}))
        self.assertEqual(f.notes, [])
        self.assertEqual(f.statuses[-1], ("watching", {"count": 1, "when": "11 Dec"}))

    def test_heads_up_once_leaning_to_delivery(self):
        f = run(Fake([EXPIRY - 20 * HOUR, EXPIRY - 19 * HOUR], {MAIN: {"positions": [put(spot=1350)]}}))
        self.assertEqual(len(f.notes), 1)
        self.assertIn("Rysk delivers 0.5 ETH to you at $1,400 each", f.notes[0])

    def test_outcome_is_what_rysk_paid_back(self):
        state = run(Fake([EXPIRY - 86400 * 2], {MAIN: {"positions": [put()]}})).state
        f = run(Fake([EXPIRY + HOUR], {MAIN: {"settled": [settled(assigned=True)]}}, state))
        self.assertIn("delivered 0.5 UETH", f.notes[0])
        self.assertIn("only sell it if you ask", f.notes[0])
        state = run(Fake([EXPIRY - 86400 * 2], {MAIN: {"positions": [put()]}})).state
        f = run(Fake([EXPIRY + HOUR], {MAIN: {"settled": [settled()]}}, state))
        self.assertIn("paid back 700 USDC", f.notes[0])
        self.assertEqual(f.state["held"], {})

    def test_an_expired_put_not_settled_alarms_once_after_six_hours(self):
        state = run(Fake([EXPIRY - 86400 * 2], {MAIN: {"positions": [put()]}})).state
        f = run(Fake([EXPIRY + 7 * HOUR, EXPIRY + 8 * HOUR], {MAIN: {"positions": [put()]}}, state))
        self.assertEqual(len(f.notes), 1)
        self.assertIn("has not settled it yet", f.notes[0])
        self.assertEqual(f.statuses[-1][0], "settling")

    def test_a_duty_wallets_account_is_found_by_its_rysk_row(self):
        f = run(Fake([EXPIRY - 20 * HOUR], {DUTY_WALLET: {"positions": [put(spot=1500)]}}, rows=[DUTY_WALLET, MAIN]))
        self.assertEqual(len([c for c in f.calls if "--wallet" in c]), 1)
        self.assertIn("“weekly-puts” wallet", f.notes[0])

    def test_unreadable_is_never_none_held(self):
        f = run(Fake([EXPIRY], {}, down=True))
        self.assertEqual(f.statuses[-1][0], "unreadable")
        f = run(Fake([EXPIRY], {}))
        self.assertEqual(f.statuses[-1][0], "none")


if __name__ == "__main__":
    unittest.main()
