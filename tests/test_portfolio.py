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

    def test_each_sale_shows_rysks_own_apr(self):
        self.w.positions[TAKER.lower()] = [open_put()]
        p = sync("--address", OWNER)["data"]["positions"][0]
        self.assertIn({"label": "APR", "value": "20.87%"}, p["details"])
        self.assertLessEqual(len(p["details"]), 8)

    def test_without_rysks_apr_it_is_the_premium_over_the_collateral_a_year(self):
        row = fakes.position_row(status="")
        for missing in (None, "", "n/a"):
            row["apr"] = missing
            # $2.150882 on 10 x $93 = $930, from createdAt to expiry (4.0476 days): 20.86% a year.
            self.assertEqual(account.apr_of(row), 20.86)
        row.pop("apr")
        self.assertEqual(account.apr_of(dict(row, createdAt=row["expiry"])), None)
        self.assertEqual(account.apr_of(dict(row, isPut=False)), None)

    def test_no_apr_no_row(self):
        row = dict(open_put(), apr=None, createdAt=0, expiry=0)
        self.assertIsNone(account.apr_of(row))
        p = portfolio._position(dict(account.position_of(open_put(), {}, fakes.NOW), aprPct=None))
        self.assertNotIn("APR", [d["label"] for d in p["details"]])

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


def held(expiry, strike=1400.0, size=-0.5, spot=1502.0, instrument=None):
    return {"instrument": instrument or "ETH-11DEC26-%s-P" % portfolio.fmt(strike), "underlying": "ETH",
            "strike": strike, "type": "P", "expirySec": expiry, "size": size, "spotUsd": spot}


def settled_put(expiry, assigned=False, instrument="SOL-30OCT26-93-P"):
    received = [{"amount": 10.0, "symbol": "USOL", "address": fakes.USOL}] if assigned else \
        [{"amount": 930.0, "symbol": "USDC", "address": fakes.USDC}]
    return {"instrument": instrument, "expirySec": expiry, "size": 10, "received": received, "assigned": assigned}


class Notices(unittest.TestCase):
    NOW = fakes.NOW

    def notices(self, view, **kw):
        return portfolio.notices_of({"positions": [], "settled": [], **view}, self.NOW, **kw)

    def test_every_language_has_the_same_notes_and_placeholders(self):
        for lang, words in portfolio.WORDS.items():
            self.assertEqual(set(words), set(portfolio.WORDS["en"]), lang)
            for name, text in words.items():
                self.assertEqual(set(portfolio.PLACEHOLDER.findall(text)),
                                 set(portfolio.PLACEHOLDER.findall(portfolio.WORDS["en"][name])), (lang, name))
        for kind, lines in portfolio.PUSH.items():
            self.assertEqual(set(lines), set(portfolio.WORDS), kind)

    def test_a_heads_up_only_within_a_day_and_never_after_expiry(self):
        notices, _ = self.notices({"positions": [held(self.NOW + 5 * 3600), held(self.NOW + 3 * 86400, 1300),
                                                 held(self.NOW - 60, 1200)]})
        self.assertEqual([n["key"] for n in notices], ["expiring:ETH-11DEC26-1400-P"])
        n = notices[0]
        self.assertEqual(n["text"]["en"], "ETH-11DEC26-1400-P: ETH is at $1,502, above your $1,400: if it ends there "
                                          "your 700.00 USDC comes back and you keep the premium · It expires in "
                                          "about 5 hours.")
        self.assertEqual(n["push"]["en"], "Your ETH option on Rysk expires within a day")
        self.assertEqual(n["expiresAt"], portfolio._iso(self.NOW + 5 * 3600))

    def test_under_the_strike_the_heads_up_says_what_is_delivered(self):
        notices, _ = self.notices({"positions": [held(self.NOW + 3600, spot=1350.0)]})
        self.assertIn("Rysk delivers 0.5 ETH to you at $1,400 each", notices[0]["text"]["en"])
        self.assertIn("0.5 ETH 물량을", notices[0]["text"]["ko"])

    def test_no_spot_means_no_heads_up(self):
        self.assertEqual(self.notices({"positions": [held(self.NOW + 3600, spot=None)]})[0], [])

    def test_settled_within_three_days_from_what_rysk_paid_back(self):
        notices, awake = self.notices({"settled": [settled_put(self.NOW - 86400, assigned=True),
                                                   settled_put(self.NOW - 2 * 86400, instrument="SOL-23OCT26-90-P"),
                                                   settled_put(self.NOW - 4 * 86400, instrument="SOL-16OCT26-90-P"),
                                                   settled_put(0, instrument="SOL-9OCT26-90-P")]})
        self.assertEqual({n["key"] for n in notices}, {"settled:SOL-30OCT26-93-P", "settled:SOL-23OCT26-90-P"})
        by = {n["key"]: n for n in notices}
        self.assertEqual(by["settled:SOL-30OCT26-93-P"]["text"]["en"],
                         "SOL-30OCT26-93-P: Rysk settled it below the strike · It delivered 10 USOL to your HyperEVM "
                         "account · It is yours to keep; I will only sell it if you ask.")
        self.assertIn("930 USDC", by["settled:SOL-23OCT26-90-P"]["text"]["zh"])
        self.assertEqual(by["settled:SOL-23OCT26-90-P"]["push"]["ko"], "Rysk의 SOL 옵션이 결제됐어요")
        self.assertIsNone(awake, "nothing held keeps no Butler awake")

    def test_push_lines_carry_no_figures_and_at_most_ten_notices_have_unique_keys(self):
        many = [held(self.NOW + 3600 + i, 1000 + i) for i in range(12)]
        notices, _ = self.notices({"positions": many})
        self.assertEqual(len(notices), portfolio.MAX_NOTICES)
        self.assertEqual(len({n["key"] for n in notices}), len(notices))
        for n in notices:
            self.assertRegex(n["key"], r"^[A-Za-z0-9][A-Za-z0-9:._-]*$")
            self.assertLessEqual(len(n["key"]), 80)
            for lang in ("en", "ko", "zh"):
                self.assertNotRegex(n["push"][lang], portfolio.FIGURE)
                self.assertLessEqual(len(n["push"][lang]), 120)
                self.assertLessEqual(len(n["text"][lang]), 1000)

    def test_awake_until_is_seven_hours_past_the_latest_expiry_held(self):
        _, awake = self.notices({"positions": [held(self.NOW + 3600), held(self.NOW + 9 * 86400, 1300)]})
        self.assertEqual(awake, portfolio._iso(self.NOW + 9 * 86400 + 7 * 3600))

    def test_preview_heads_up_any_unexpired_put_with_a_preview_key(self):
        view = {"positions": [held(self.NOW + 5 * 86400)], "settled": [settled_put(self.NOW - 3600)]}
        self.assertEqual([n["key"] for n in self.notices(view)[0]], ["settled:SOL-30OCT26-93-P"])
        keys = sorted(n["key"] for n in self.notices(view, preview=True)[0])
        self.assertEqual(keys, ["preview:expiring:ETH-11DEC26-1400-P", "preview:settled:SOL-30OCT26-93-P"])

    def test_a_notice_carries_placed_from_when_known_and_not_otherwise(self):
        source = {"dutyId": "6f1b8c1e-1111-4222-8333-444455556666"}
        placed = lambda subject: source if subject == "ETH-11DEC26-1400-P" else None
        notices, _ = self.notices({"positions": [held(self.NOW + 3600)], "settled": [settled_put(self.NOW - 60)]},
                                  placed=placed)
        by = {n["subject"]: n for n in notices}
        self.assertEqual(by["ETH-11DEC26-1400-P"]["placedFrom"], source)
        self.assertNotIn("placedFrom", by["SOL-30OCT26-93-P"])


class PlacedFrom(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def env(self, **extra):
        return mock.patch.dict(os.environ, {"BEVO_SKILL_DATA_DIR": self.dir.name, **extra}, clear=False)

    def test_a_duty_run_is_kept_by_duty_and_a_chat_by_session(self):
        duty = "agent:main:bevo:duty:6F1B8C1E-1111-4222-8333-444455556666"
        with self.env(BEVO_SESSION_ID=duty, BEVO_TURN_SESSION_KEY=""):
            rail.remember_placed_from(OWNER, "ETH-11DEC26-1400-P", time.time() + 3600)
            self.assertEqual(rail.placed_from_of(OWNER.lower(), "ETH-11DEC26-1400-P"),
                             {"dutyId": "6f1b8c1e-1111-4222-8333-444455556666"})
        with self.env(BEVO_SESSION_ID="", BEVO_TURN_SESSION_KEY="agent:main:bevo:chat:abc"):
            rail.remember_placed_from(OWNER, "ETH-11DEC26-1300-P", time.time() + 3600)
            self.assertEqual(rail.placed_from_of(OWNER, "ETH-11DEC26-1300-P"),
                             {"sessionKey": "agent:main:bevo:chat:abc"})
            rail.remember_placed_from(OWNER, "ETH-11DEC26-1200-P", time.time() - 1)
            self.assertIsNone(rail.placed_from_of(OWNER, "ETH-11DEC26-1200-P"), "expired")
        with mock.patch.dict(os.environ, {"BEVO_SKILL_DATA_DIR": ""}):
            self.assertIsNone(rail.placed_from_of(OWNER, "ETH-11DEC26-1400-P"))


class NoticesInTheReport(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.stack = self.w.install()

    def tearDown(self):
        self.stack.close()

    @mock.patch("time.time", lambda: float(fakes.EXPIRY - 6 * 3600))
    def test_a_done_report_carries_notices_and_awake_until(self):
        self.w.positions[TAKER.lower()] = [open_put(), fakes.position_row(expiry=fakes.EXPIRY - 86400)]
        out = sync("--address", OWNER)
        self.assertEqual(out["status"], "done")
        keys = sorted(n["key"] for n in out["notices"])
        self.assertEqual(keys, ["expiring:ETH-11DEC26-1400-P", "settled:SOL-10DEC26-93-P"])
        self.assertEqual(out["awakeUntil"], portfolio._iso(fakes.EXPIRY + 7 * 3600))

    @mock.patch("time.time", lambda: float(fakes.EXPIRY - 6 * 3600))
    def test_a_sale_records_where_it_came_from(self):
        with tempfile.TemporaryDirectory() as data, mock.patch.dict(
                os.environ, {"BEVO_SKILL_DATA_DIR": data, "BEVO_SESSION_ID": "",
                             "BEVO_TURN_SESSION_KEY": "agent:main:bevo:chat:abc"}):
            rail.remember_placed_from(OWNER, "ETH-11DEC26-1400-P", fakes.EXPIRY + 3600)
            self.w.positions[TAKER.lower()] = [open_put()]
            out = sync("--address", OWNER)
        self.assertEqual(out["notices"][0]["placedFrom"], {"sessionKey": "agent:main:bevo:chat:abc"})
