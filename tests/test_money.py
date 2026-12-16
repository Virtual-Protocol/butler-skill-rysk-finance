"""Deposit, withdraw and a duty's setup: the wallet's own USDC between Base and its HyperEVM account."""
import contextlib
import io
import json
import unittest

import fakes
from fakes import OWNER, TAKER, World

import rysk  # noqa: E402


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = rysk.main(list(argv))
    return code, json.loads(out.getvalue())


class Money(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.stack = self.w.install()

    def tearDown(self):
        self.stack.close()

    def trades(self):
        return [c for c in self.w.commands if c[:2] == ["acp", "trade"] and "--dry-run" not in c]

    def flag(self, argv, name):
        return argv[argv.index(name) + 1]

    def test_deposit_is_one_bridge_to_the_wallets_own_account(self):
        code, out = run("deposit", "--amount", "25", "--idempotency-key", "rysk:dep:1")
        self.assertEqual(code, 0, out)
        trade = self.trades()[0]
        self.assertEqual(self.flag(trade, "--chain-in"), "8453")
        self.assertEqual(self.flag(trade, "--chain-out"), "999")
        self.assertEqual(self.flag(trade, "--amount-in"), "25")
        self.assertNotIn("--recipient", trade)
        self.assertEqual(out["to"], TAKER)
        self.assertEqual(out["holds_usdc"], "1000")
        self.assertIn(TAKER, out["card_line"])

    def test_a_note_after_the_json_is_not_an_unreadable_answer(self):
        answer = self.w.answer

        def noted(argv):
            out = answer(argv)
            if argv[:2] == ["bevo-read", "assets"]:
                return 0, json.dumps(out) + "\nnote: SOL sells always keep 0.0025 SOL for gas"
            return out
        self.w.answer = noted
        code, out = run("deposit", "--amount", "25", "--idempotency-key", "k", "--dry-run")
        self.assertEqual(code, 0, out)

    def test_deposit_dry_run_files_nothing(self):
        code, out = run("deposit", "--amount", "25", "--idempotency-key", "rysk:dep:1", "--dry-run")
        self.assertEqual(code, 0)
        self.assertFalse(out["filed"])
        self.assertEqual(out["lands_at_least_usd"], 24.8)
        self.assertEqual(self.trades(), [])

    def test_deposit_under_the_bridge_minimum_or_short_wallet_is_refused(self):
        code, out = run("deposit", "--amount", "1.5", "--idempotency-key", "k")
        self.assertEqual(code, 2)
        self.assertIn("no less than $2", out["error"]["message"])
        self.w.cash = 10
        code, out = run("deposit", "--amount", "25", "--idempotency-key", "k2")
        self.assertEqual(code, 2)
        self.assertIn("holds $10.00", out["error"]["message"])
        self.assertEqual(self.trades(), [])

    def test_a_repeated_key_reads_the_ledger_before_filing(self):
        code, out = run("deposit", "--amount", "25", "--idempotency-key", "rysk:dep:2")
        self.assertEqual((code, len(self.trades())), (0, 1))
        self.w.ledger["rysk:dep:2"] = {"approvalStatus": "rejected", "approvalId": 7}
        code, out = run("deposit", "--amount", "25", "--idempotency-key", "rysk:dep:2")
        self.assertEqual(code, 2)
        self.assertIn("ended rejected", out["error"]["message"])
        self.assertIn("nothing moved", out["error"]["message"])
        self.w.ledger["rysk:wd:2"] = {"approvalStatus": "expired", "approvalId": 8}
        code, out = run("withdraw", "--amount", "5", "--idempotency-key", "rysk:wd:2")
        self.assertEqual(code, 2)
        self.assertIn("withdrawal card filed under this key ended expired", out["error"]["message"])
        self.w.ledger["rysk:dep:3"] = {"approvalStatus": "pending", "approvalId": 9}
        code, out = run("deposit", "--amount", "25", "--idempotency-key", "rysk:dep:3")
        self.assertEqual(code, 0)
        self.assertEqual((out["filed"], out["already"], out["approvalId"]), (False, "pending", 9))
        self.assertEqual(len(self.trades()), 1)

    def test_withdraw_all_takes_every_unit_at_six_decimals(self):
        self.w.usdc[TAKER.lower()] = 12345678
        code, out = run("withdraw", "--all", "--idempotency-key", "rysk:wd:1")
        self.assertEqual(code, 0, out)
        trade = self.trades()[0]
        self.assertEqual(self.flag(trade, "--amount-in"), "12.345678")
        self.assertEqual(self.flag(trade, "--chain-in"), "999")
        self.assertEqual(self.flag(trade, "--chain-out"), "8453")

    def test_withdraw_takes_exactly_one_of_amount_and_all(self):
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                rysk.main(["withdraw", "--all", "--amount", "5", "--idempotency-key", "k"])
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                rysk.main(["withdraw", "--idempotency-key", "k"])

    def test_withdraw_refuses_more_than_held_too_fine_or_under_the_minimum(self):
        code, out = run("withdraw", "--amount", "1000.5", "--idempotency-key", "k")
        self.assertIn("holds 1000 USDC", out["error"]["message"])
        code, out = run("withdraw", "--amount", "1.0000001", "--idempotency-key", "k")
        self.assertIn("at most 6 decimals", out["error"]["message"])
        self.w.usdc[TAKER.lower()] = 1967598
        code, out = run("withdraw", "--all", "--idempotency-key", "k")
        self.assertEqual(code, 2)
        self.assertIn("1.967598 USDC free", out["error"]["message"])
        self.assertEqual(self.trades(), [])

    def test_a_chat_never_acts_for_another_wallet(self):
        for argv in (["deposit", "--amount", "25"], ["withdraw", "--all"], ["ready", "--collateral", "700"],
                     ["open", "--instrument", "ETH-11DEC26-1400-P", "--size", "0.5", "--min-premium", "9",
                      "--max-collateral", "700"]):
            code, out = run(*argv, "--idempotency-key", "k", "--wallet", fakes.MAKER)
            self.assertEqual(code, 2, argv)
            self.assertIn("only inside that wallet's own duty", out["error"]["message"])
        self.assertEqual(self.w.commands, [])
        code, out = run("account", "--wallet", fakes.MAKER)
        self.assertEqual(code, 0)
        self.assertEqual(out["account"]["account"], fakes.rail.smart_account(fakes.MAKER))

    def test_the_main_wallet_reads_and_acts_for_the_same_hyperevm_account_the_old_rail_used(self):
        code, out = run("account")
        # The old options rail sold from the main wallet's HyperEVM account too; bevo-read me names it.
        self.assertEqual(out["account"]["account"], TAKER)
        run("deposit", "--amount", "25", "--idempotency-key", "d")
        self.assertNotIn("--recipient", self.trades()[0])

    def test_ready_answers_ready_when_the_collateral_is_there(self):
        code, out = run("ready", "--collateral", "700", "--idempotency-key", "svc-1:setup", "--wallet", OWNER,
                        "--auto-execute")
        self.assertEqual(out["status"], "ready")
        self.assertEqual(self.trades(), [])

    def test_ready_deposits_once_then_waits_for_it(self):
        self.w.usdc[TAKER.lower()] = 100 * 10 ** 6
        code, out = run("ready", "--collateral", "700", "--idempotency-key", "svc-1:setup", "--wallet", OWNER,
                        "--auto-execute")
        self.assertEqual(out["status"], "depositing")
        self.assertEqual(out["deposit_usd"], 600)
        self.assertIn(OWNER[2:10].lower(), out["deposit_key"])
        code, out = run("ready", "--collateral", "700", "--idempotency-key", "svc-1:setup", "--wallet", OWNER,
                        "--auto-execute")
        self.assertEqual(out["status"], "depositing")
        self.assertEqual(len(self.trades()), 1)
        self.w.usdc[TAKER.lower()] = 700 * 10 ** 6
        code, out = run("ready", "--collateral", "700", "--idempotency-key", "svc-1:setup", "--wallet", OWNER,
                        "--auto-execute")
        self.assertEqual(out["status"], "ready")

    def test_ready_with_nothing_to_move_waits_for_funds(self):
        self.w.usdc[TAKER.lower()] = 0
        self.w.preview = "This trade would fail: insufficient USDC"
        code, out = run("ready", "--collateral", "700", "--idempotency-key", "svc-1:setup", "--wallet", OWNER,
                        "--auto-execute")
        self.assertEqual(code, 0)
        self.assertTrue(out["ok"])
        self.assertEqual(out["status"], "waiting_funds")
        self.assertEqual(self.trades(), [])

    def test_ready_reports_a_deposit_that_failed(self):
        self.w.usdc[TAKER.lower()] = 0
        code, out = run("ready", "--collateral", "10", "--idempotency-key", "svc-1:setup", "--wallet", OWNER,
                        "--auto-execute")
        self.w.ledger[out["deposit_key"]] = {"approvalStatus": "failed", "approvalFailureReason": "route"}
        code, out = run("ready", "--collateral", "10", "--idempotency-key", "svc-1:setup", "--wallet", OWNER,
                        "--auto-execute")
        self.assertEqual(code, 2)
        self.assertIn("route", out["error"]["message"])


if __name__ == "__main__":
    unittest.main()
