"""The Platforms row: the Butler refreshes it after every chat command and duty note; the skill refreshes
only what happens after a command returned (the background run that finishes an approved sale, a
deposit landing, a put settling)."""
import contextlib
import io
import os
import types
import unittest
from unittest import mock

import fakes
from fakes import OWNER, TAKER, World

import rail  # noqa: E402
import rysk  # noqa: E402

PUT = "ETH-11DEC26-1400-P"
OPEN = ["open", "--instrument", PUT, "--size", "0.5", "--min-premium", "9", "--max-collateral", "700",
        "--idempotency-key", "k1"]
SYNC = ["bevo-platforms", "sync", "--venue", rail.HUB_NAME, "--wallet", OWNER]


class Base(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.stack = self.w.install()
        self.stack.enter_context(mock.patch.object(rysk, "ACCOUNT_SIGNING", True))
        self.stack.enter_context(mock.patch.object(rysk, "RECONCILE_SEC", 0.01))
        self.stack.enter_context(mock.patch.object(rail, "_platforms_here", lambda: True))
        self.spawned = []
        popen = lambda argv, **kw: self.spawned.append(list(argv)) or types.SimpleNamespace(pid=os.getpid())
        self.stack.enter_context(mock.patch.object(rail.subprocess, "Popen", popen))

    def tearDown(self):
        self.stack.close()

    def syncs(self):
        """Each refresh as (delay, the sync it runs)."""
        out = []
        for a in self.spawned:
            if "watch-balance" in a:
                continue
            out.append((float(a[3]), a[4:]) if a[0] == rail.sys.executable else (0, a))
        return out

    def watchers(self):
        return [a for a in self.spawned if "watch-balance" in a]

    def run_cli(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return rysk.main(list(argv))

    def background(self, *argv):
        """The background run that finishes an approved card (rail.watch), as the Butler starts it."""
        with mock.patch.dict(os.environ, {rail.WATCH_ENV: "1"}), mock.patch.object(rail, "notify", lambda line: None):
            return self.run_cli(*argv)

    def approve(self):
        self.w.sign_card()
        self.w.approve_tx("k1:allow")


class Refresh(Base):
    @mock.patch("time.time", lambda: float(fakes.NOW))  # the fixture expiry is in the future
    def test_a_chat_command_leaves_the_refresh_to_the_butler(self):
        self.assertEqual(self.run_cli(*OPEN), 0)
        self.approve()
        self.assertEqual(self.run_cli(*OPEN), 0)
        self.assertEqual(self.syncs(), [], "the Butler syncs 8 s after a chat command itself")
        self.assertEqual(len(self.watchers()), 1, "its settlement is watched for")
        self.assertEqual(rail._read_watch(OWNER)["at"], [fakes.EXPIRY + a for a in rail.SETTLE_AFTER_SEC])

    def test_the_background_run_refreshes_once_and_never_on_a_replay(self):
        self.run_cli(*OPEN)
        self.approve()
        self.assertEqual(self.background(*OPEN), 0)
        self.assertEqual(self.syncs(), [(rail.SETTLE_SEC, SYNC)])
        self.background(*OPEN)
        self.assertEqual(len(self.syncs()), 1, "a replay refreshes nothing")

    def test_a_background_sale_that_may_have_gone_through_refreshes_too(self):
        self.w.confirm_answer = rysk.OutcomeUnknown("timeout")
        self.run_cli(*OPEN)
        self.approve()
        self.assertEqual(self.background(*OPEN), 3)
        self.assertEqual(self.syncs(), [(rail.SETTLE_SEC, SYNC)])

    def test_nothing_sold_refreshes_nothing(self):
        self.w.default_price = 1.0
        self.run_cli(*OPEN)
        self.approve()
        self.assertEqual(self.background(*OPEN), 2)
        self.assertEqual(self.syncs(), [])

    @mock.patch("time.time", lambda: float(fakes.NOW))  # the fixture expiry is in the future
    def test_an_account_read_only_registers_each_expiry(self):
        row = fakes.position_row(strike=1400, quantity=0.5, expiry=fakes.EXPIRY, status="", address=fakes.UETH,
                                 collateral_back=0)
        self.w.positions[TAKER.lower()] = [row]
        self.run_cli("account")
        self.run_cli("account")
        self.assertEqual(self.syncs(), [])
        self.assertEqual(len(self.watchers()), 1, "one watcher per wallet, however many reads")
        self.assertFalse(any(n.startswith("platforms") for n in os.listdir(rail.STATE_DIR)))

    def test_a_deposit_starts_the_watcher_from_what_the_account_held(self):
        self.run_cli("deposit", "--amount", "25", "--idempotency-key", "d1")
        self.assertEqual(self.syncs(), [])
        plan = rail._read_watch(OWNER)
        self.assertEqual((plan["deposit_from"], plan["deposit_key"]), (1000, "d1"))
        self.assertEqual(len(self.watchers()), 1)

    def test_a_dry_run_or_a_withdrawal_watches_nothing(self):
        self.run_cli("deposit", "--amount", "25", "--idempotency-key", "d1", "--dry-run")
        self.run_cli("withdraw", "--amount", "5", "--idempotency-key", "w1")
        self.assertEqual(self.spawned, [])


class Watcher(Base):
    def view(self, usdc, positions=(), settled=()):
        return {"usdc": usdc, "positions": list(positions), "settled": list(settled)}

    def watch(self, reads, plan, ledger=None):
        """Runs the watcher over `reads` (account views) from `plan`; the refreshes it made."""
        rail._write_watch(OWNER, plan)
        self.w.ledger.update(ledger or {})
        clock = [1000.0]
        reads = list(reads)
        read = lambda: reads.pop(0) if len(reads) > 1 else reads[0]
        rail.balance_watch_loop(OWNER, read, now=lambda: clock[0],
                                sleep=lambda s: clock.__setitem__(0, clock[0] + s))
        return self.syncs()

    def test_a_deposit_that_lands_refreshes_once_and_stops(self):
        syncs = self.watch([self.view(20), self.view(20), self.view(45)],
                           {"deposit_until": 1e9, "deposit_from": 20})
        self.assertEqual(syncs, [(0, SYNC)])
        self.assertFalse(os.path.exists(rail._watch_path(OWNER)))

    def test_a_deposit_credited_before_the_first_read_still_refreshes(self):
        self.assertEqual(self.watch([self.view(45)], {"deposit_until": 1e9, "deposit_from": 20}), [(0, SYNC)])

    def test_a_deposit_whose_card_was_turned_down_stops_quietly(self):
        syncs = self.watch([self.view(20)], {"deposit_until": 1e9, "deposit_from": 20, "deposit_key": "d1"},
                           {"d1": {"approvalStatus": "rejected"}})
        self.assertEqual(syncs, [])
        self.assertFalse(os.path.exists(rail._watch_path(OWNER)))

    def test_a_deposit_that_never_lands_stops_at_its_deadline(self):
        self.assertEqual(self.watch([self.view(20)], {"deposit_until": 1500, "deposit_from": 20}), [])

    def test_a_put_settling_while_a_deposit_is_followed_refreshes(self):
        held = {"instrument": PUT, "size": -0.5}
        syncs = self.watch([self.view(20, [held]), self.view(20, [], [{"instrument": PUT}]), self.view(45)],
                           {"deposit_until": 1e9, "deposit_from": 20})
        self.assertEqual(len(syncs), 2)

    def test_each_settlement_time_refreshes_once_without_reading(self):
        calls = []
        rail._write_watch(OWNER, {"at": [1010, 1050]})
        clock = [1000.0]
        rail.balance_watch_loop(OWNER, lambda: calls.append(1), now=lambda: clock[0],
                                sleep=lambda s: clock.__setitem__(0, clock[0] + s))
        self.assertEqual(len(self.syncs()), 2)
        self.assertEqual(calls, [])
        self.assertFalse(os.path.exists(rail._watch_path(OWNER)))

    def test_a_running_watcher_takes_new_work_and_no_second_is_started(self):
        rail.watch_balance(OWNER, expiries=[4102444800])
        rail.watch_balance(OWNER, deposit=True, usdc=20, deposit_key="d2")
        self.assertEqual(len(self.watchers()), 1)
        plan = rail._read_watch(OWNER)
        self.assertEqual((plan["deposit_from"], plan["at"][0]), (20, 4102444800 + rail.SETTLE_AFTER_SEC[0]))

    def test_outside_a_butler_nothing_is_run(self):
        with mock.patch.object(rail, "_platforms_here", lambda: False):
            rail.refresh_platforms(OWNER, rail.SETTLE_SEC)
            rail.watch_balance(OWNER, deposit=True, usdc=20)
        self.assertEqual(self.spawned, [])


if __name__ == "__main__":
    unittest.main()
