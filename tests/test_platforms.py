"""The Platforms row is refreshed after each change at Rysk, in the background, never on a replay."""
import contextlib
import io
import json
import os
import time
import unittest
from unittest import mock

import fakes
from fakes import OWNER, TAKER, World

import rail  # noqa: E402
import rysk  # noqa: E402

PUT = "ETH-11DEC26-1400-P"


class Refresh(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.stack = self.w.install()
        self.stack.enter_context(mock.patch.object(rysk, "ACCOUNT_SIGNING", True))
        self.stack.enter_context(mock.patch.object(rail, "_platforms_here", lambda: True))
        self.syncs, self.watches = [], []
        self.stack.enter_context(mock.patch.object(rail, "refresh_platforms",
                                                   lambda wallet, delay=0: self.syncs.append((wallet, delay))))
        self.stack.enter_context(mock.patch.object(rail, "watch_balance",
                                                   lambda wallet, expiries=(): self.watches.append(list(expiries))))

    def tearDown(self):
        self.stack.close()

    def run_cmd(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return rysk.main(list(argv))

    def sell(self):
        return self.run_cmd("open", "--instrument", PUT, "--size", "0.5", "--min-premium", "9", "--max-collateral",
                            "700", "--idempotency-key", "k1")

    def test_a_sale_refreshes_once_after_it_settles_and_never_on_a_replay(self):
        self.assertEqual(self.sell(), 0)
        self.assertEqual(self.syncs, [], "a card waiting changes nothing")
        self.w.sign_card()
        self.w.approve_tx("k1:allow")
        self.assertEqual(self.sell(), 0)
        self.assertEqual(self.syncs, [(OWNER, rail.SETTLE_SEC)])
        self.assertIn([fakes.EXPIRY], self.watches)
        self.assertEqual(self.sell(), 0)
        self.assertEqual(len(self.syncs), 1, "a replay of the same key refreshes nothing")

    def test_a_sale_that_may_have_gone_through_refreshes_too(self):
        self.w.confirm_answer = rysk.OutcomeUnknown("timeout")
        with mock.patch.object(rysk, "RECONCILE_SEC", 0.01):
            self.sell()
            self.w.sign_card()
            self.w.approve_tx("k1:allow")
            self.assertEqual(self.sell(), 3)
        self.assertEqual(len(self.syncs), 1)

    def test_nothing_sold_refreshes_nothing(self):
        self.w.default_price = 1.0
        self.sell()
        self.w.sign_card()
        self.w.approve_tx("k1:allow")
        self.assertEqual(self.sell(), 2)
        self.assertEqual(self.syncs, [])

    def test_an_account_read_refreshes_when_a_put_settled_and_only_records_the_first_time(self):
        open_row = fakes.position_row(strike=1400, quantity=0.5, expiry=fakes.EXPIRY, status="", address=fakes.UETH,
                                      collateral_back=0)
        self.w.positions[TAKER.lower()] = [open_row]
        self.run_cmd("account")
        self.assertEqual(self.syncs, [])
        self.run_cmd("account")
        self.assertEqual(self.syncs, [])
        settled = dict(open_row, status="SETTLED", expiry=int(time.time()) - 3600, settlementCollateralPayout="700000000")
        self.w.positions[TAKER.lower()] = [settled]
        self.run_cmd("account")
        self.assertEqual(len(self.syncs), 1)

    def test_deposits_and_withdrawals_move_the_wallets_own_usdc_and_refresh_nothing(self):
        self.run_cmd("deposit", "--amount", "25", "--idempotency-key", "d1")
        self.run_cmd("withdraw", "--amount", "5", "--idempotency-key", "w1")
        self.assertEqual(self.syncs, [])


class StateAgesOut(unittest.TestCase):
    def test_platform_entries_unused_for_90_days_are_dropped(self):
        w = World()
        with w.install(), mock.patch.object(rail, "_platforms_here", lambda: True):
            rail._platforms_entry("0x" + "1" * 40, lambda e: {"mark": "a"})
            path = os.path.join(rail.STATE_DIR, rail.PLATFORMS_FILE)
            with open(path) as fh:
                book = json.load(fh)
            book["0x" + "1" * 40]["at"] -= rail.PLATFORMS_KEEP_SEC + 1
            with open(path, "w") as fh:
                json.dump(book, fh)
            rail._platforms_entry(OWNER, lambda e: {"mark": "b"})
            with open(path) as fh:
                self.assertEqual(set(json.load(fh)), {OWNER.lower()})

    def test_the_watcher_refreshes_at_each_due_time_then_stops(self):
        w = World()
        clock = [1000.0]
        syncs = []
        with w.install(), mock.patch.object(rail, "refresh_platforms", lambda wallet, delay=0: syncs.append(wallet)):
            rail._write_watch(OWNER, {"at": [1010, 1050]})
            rail.balance_watch_loop(OWNER, now=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0] + s))
            self.assertEqual(len(syncs), 2)
            self.assertFalse(os.path.exists(rail._watch_path(OWNER)))


if __name__ == "__main__":
    unittest.main()
