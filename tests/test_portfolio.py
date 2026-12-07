"""The Platforms sync's script, the account read and the teardown: done, not_used, each error code."""
import contextlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import fakes
from fakes import OWNER, TAKER, World

import account  # noqa: E402
import portfolio  # noqa: E402
import rail  # noqa: E402
import rysk  # noqa: E402
import venue  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent


def sync(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        portfolio.main(list(argv))
    return json.loads(out.getvalue())


def open_put(strike=1400, quantity=0.5, expiry=fakes.EXPIRY):
    return fakes.position_row(strike=strike, quantity=quantity, expiry=expiry, status="", address=fakes.UETH,
                              premium=9.66, collateral_back=0)


class Portfolio(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.stack = self.w.install()

    def tearDown(self):
        self.stack.close()

    def test_a_wallet_that_never_sold_is_not_used(self):
        self.assertEqual(sync("--address", OWNER), {"ok": True, "status": "not_used"})

    def test_an_open_put_is_worth_its_outcome_at_spot(self):
        self.w.positions[TAKER.lower()] = [open_put()]
        out = sync("--walletid", "w1", "--address", OWNER)
        self.assertEqual(out["status"], "done")
        data = out["data"]
        # 0.5 ETH x min(1400, 1502): the collateral back while spot is above the strike.
        self.assertEqual(data["valueUsd"], 700)
        self.assertIsNone(data["availableUsd"])
        self.assertIsNone(data["orders"])
        p = data["positions"][0]
        self.assertEqual(p["id"], "ETH-11DEC26-1400-P")
        self.assertEqual(p["side"], "short")
        self.assertEqual(p["size"], 0.5)
        self.assertEqual(p["markPrice"], 1502)
        self.assertIn({"label": "Received", "value": "$9.66"}, p["details"])

    def test_below_the_strike_it_is_worth_the_asset(self):
        self.w.assets["999"][0]["price"] = str(1300 * 10 ** 18)
        self.w.positions[TAKER.lower()] = [open_put()]
        self.assertEqual(sync("--address", OWNER)["data"]["valueUsd"], 650)

    def test_an_expired_put_uses_rysks_settlement_price_once_it_has_one(self):
        self.w.positions[TAKER.lower()] = [open_put(expiry=fakes.NOW - 3600)]
        self.w.expiry_prices = {str(fakes.NOW - 3600): "120000000000"}
        self.assertEqual(sync("--address", OWNER)["data"]["valueUsd"], 600)

    def test_settled_history_only_is_done_with_nothing_held(self):
        self.w.positions[TAKER.lower()] = [fakes.position_row()]
        out = sync("--address", OWNER)
        self.assertEqual(out["status"], "done")
        self.assertEqual(out["data"]["valueUsd"], 0)
        self.assertEqual(out["data"]["positions"], [])

    def test_rysk_down_and_rate_limited(self):
        self.w.down = "could not reach Rysk for positions: timeout"
        self.assertEqual(sync("--address", OWNER)["error"]["code"], "VENUE_DOWN")
        self.w.down = "Rysk /api answered HTTP 429: too many"
        self.assertEqual(sync("--address", OWNER)["error"]["code"], "RATE_LIMITED")

    def test_a_bad_address_or_argument_is_unexpected(self):
        self.assertEqual(sync("--address", "nope")["error"]["code"], "UNEXPECTED")
        self.assertEqual(sync("--address", OWNER, "--x")["error"]["code"], "UNEXPECTED")

    def test_a_crash_is_still_one_envelope(self):
        with mock.patch.object(account, "read_account", side_effect=KeyError("boom")):
            out = sync("--address", OWNER)
        self.assertEqual(out["error"]["code"], "UNEXPECTED")

    def test_it_reads_no_balance_and_runs_no_butler_command(self):
        self.w.positions[TAKER.lower()] = [open_put()]
        sync("--address", OWNER)
        self.assertEqual(self.w.commands, [])

    def test_codes_are_the_contracts(self):
        codes = {"RATE_LIMITED", "VENUE_DOWN", "NO_CREDENTIAL", "CREDENTIAL_INVALID", "UNEXPECTED"}
        text = (ROOT / "scripts" / "portfolio.py").read_text()
        for code in __import__("re").findall(r'Failure\("([A-Z_]+)"', text):
            self.assertIn(code, codes)


class EmptyEnvironment(unittest.TestCase):
    def test_runs_with_nothing_but_the_sync_variables_and_writes_nothing(self):
        before = sorted(p for p in (ROOT / "scripts").rglob("*"))
        with tempfile.TemporaryDirectory() as home:
            # A stub Rysk that refuses at once: the script must still answer one envelope, offline.
            env = {"PATH": "/usr/bin:/bin", "HOME": home, "BEVO_SKILLS_DIR": str(ROOT.parent),
                   "BEVO_SIGNER": "/nonexistent", "BEVO_VAULT_SOCKET": "/nonexistent"}
            done = subprocess.run([sys.executable, str(ROOT / "scripts" / "portfolio.py"), "--address", "nope"],
                                  env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(json.loads(done.stdout)["error"]["code"], "UNEXPECTED")
        self.assertEqual(sorted(p for p in (ROOT / "scripts").rglob("*")), before)


class Account(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.stack = self.w.install()

    def tearDown(self):
        self.stack.close()

    def test_the_account_lists_open_and_recently_settled_puts(self):
        self.w.positions[TAKER.lower()] = [
            open_put(),
            fakes.position_row(expiry=int(time.time()) - 86400, collateral_back=930000000),
            fakes.position_row(strike=60, expiry=int(time.time()) - 2 * 86400, collateral_back=0,
                               payout=10 * 10 ** 9)]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rysk.main(["account"])
        body = json.loads(out.getvalue())
        view = body["account"]
        self.assertEqual(view["account"], TAKER)
        self.assertEqual(view["usdc"], 1000)
        self.assertEqual(view["lockedForPutsUsd"], 700)
        self.assertIn("if ETH ends below $1,400 you receive the ETH", view["positions"][0]["summary"])
        settled = {s["instrument"]: s for s in view["settled"]}
        returned = settled["SOL-30OCT26-93-P"] if "SOL-30OCT26-93-P" in settled else None
        assigned = [s for s in view["settled"] if s["assigned"]]
        self.assertEqual(len(view["settled"]), 2)
        self.assertEqual(len(assigned), 1)
        self.assertEqual(assigned[0]["received"][0]["symbol"], "USOL")
        self.assertEqual(assigned[0]["received"][0]["amount"], 10)
        self.assertIsNone(returned)
        self.assertFalse(body["selling"]["available"])

    def test_a_wallet_that_names_another_account_is_refused(self):
        def me(argv, **kw):
            import subprocess as sp
            if argv[:2] == ["bevo-read", "me"]:
                return sp.CompletedProcess(argv, 0, json.dumps({"user": {
                    "agentWalletAddress": OWNER, "smartAccountAddress": "0x" + "1" * 40}}), "")
            return self.w.run(argv)
        with mock.patch.object(rail.subprocess, "run", me):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(rysk.main(["account"]), 2)


class Teardown(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.stack = self.w.install()

    def tearDown(self):
        self.stack.close()

    def call(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = venue.main(list(argv))
        return code, json.loads(out.getvalue()) if out.getvalue() else None

    def test_precheck_lists_each_open_put_as_not_closable_and_no_cash(self):
        self.w.positions[TAKER.lower()] = [open_put()]
        code, out = self.call("precheck", "--walletid", "w", "--address", OWNER, "--json")
        self.assertTrue(out["readable"])
        self.assertEqual(out["freeUsd"], 0)
        self.assertEqual(out["positions"][0]["key"], "ETH-11DEC26-1400-P")
        self.assertFalse(out["positions"][0]["closable"])
        self.assertEqual(self.w.commands, [])

    def test_precheck_unreadable_is_never_empty(self):
        self.w.down = "could not reach Rysk"
        code, out = self.call("precheck", "--walletid", "w", "--address", OWNER, "--json")
        self.assertFalse(out["readable"])

    def test_withdraw_keeps_each_put_with_its_reason_and_moves_nothing(self):
        self.w.positions[TAKER.lower()] = [open_put()]
        with mock.patch.dict(os.environ, {"BEVO_SIGNER_ADDRESS": OWNER}):
            code, out = self.call("withdraw", "--walletid", "w", "--address", OWNER, "--all", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(out["moved"], [])
        self.assertEqual(out["kept"][0]["reason"], "not_closable")
        self.assertIn("no early close", out["kept"][0]["title"])
        self.assertEqual(self.w.commands, [])

    def test_withdraw_runs_only_for_the_pinned_wallet(self):
        with mock.patch.dict(os.environ, {"BEVO_SIGNER_ADDRESS": fakes.MAKER}):
            code, out = self.call("withdraw", "--walletid", "w", "--address", OWNER, "--all", "--json")
        self.assertEqual(code, 1)

    def test_a_solana_wallet_is_empty(self):
        code, out = self.call("precheck", "--walletid", "w", "--address", "9" * 44, "--json")
        self.assertEqual(out["positions"], [])


if __name__ == "__main__":
    unittest.main()
