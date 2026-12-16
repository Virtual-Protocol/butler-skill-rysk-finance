"""The keyless reads: markets, chain, quote, minimum, screen, ticker, settlement."""
import contextlib
import io
import json
import time
import unittest

import fakes
from fakes import World

import client  # noqa: E402
import quote  # noqa: E402
import rysk  # noqa: E402


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = rysk.main(list(argv))
    return code, out.getvalue()


class Reads(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.stack = self.w.install()

    def tearDown(self):
        self.stack.close()

    def test_markets_one_row_per_line(self):
        code, text = run("markets")
        self.assertEqual(code, 0)
        body = json.loads(text)
        eth = next(r for r in body["rows"] if r["asset"] == "ETH")
        self.assertEqual(eth["usdc_puts"], 5)
        self.assertEqual(eth["expiries"], ["2026-12-11", "2026-12-25"])
        self.assertEqual(eth["spot_usd"], 1502)
        self.assertEqual(len(text.strip().splitlines()), 2 + len(body["rows"]) + 2)

    def test_chain_lists_one_expirys_usdc_puts(self):
        code, text = run("chain", "--asset", "eth", "--tenor", "weekly")
        rows = json.loads(text)["rows"]
        self.assertEqual([r["instrument"] for r in rows],
                         ["ETH-11DEC26-1200-P", "ETH-11DEC26-1300-P", "ETH-11DEC26-1400-P", "ETH-11DEC26-1480-P"])

    def test_a_quote_carries_every_figure_the_offer_needs(self):
        self.w.gas = 420000
        q = quote.build_quote("ETH", 750, "weekly")
        self.assertTrue(q["tradeable"])
        self.assertEqual(q["instrument"], "ETH-11DEC26-1400-P")
        self.assertEqual(q["size"], 0.5)
        self.assertEqual(q["premium_usd"], 9.66)
        self.assertEqual(q["fee_usd"], 0.42)
        self.assertEqual(q["net_premium_usd"], 9.24)
        self.assertEqual(q["min_premium_usd"], 8.77)
        self.assertEqual(q["collateral"]["amount"], 700)
        self.assertEqual(q["collateral"]["address"], fakes.rail.USDC_HYPEREVM)
        self.assertEqual(q["settlement"], "physical")
        self.assertIn("you receive 0.5 ETH", q["bad_case"]["line"])
        self.assertTrue(any("$700 of the $750" in n for n in q["notes"]))
        req = self.w.requests[0]
        self.assertEqual(req["quantity"], str(5 * 10 ** 17))
        self.assertEqual(req["strike"], str(1400 * 10 ** 8))
        self.assertEqual(req["collateralAsset"], fakes.USDC)

    def test_the_bad_case_says_what_a_fall_does_on_each_side_of_the_strike(self):
        above = quote.bad_case("SOL", 41.96, 40, 10, 5.38)
        self.assertEqual(above["loss_usd"], -5.38)
        self.assertIn("still above the $40.00 strike: nothing is delivered", above["line"])
        self.assertIn("Only below $40.00 do you receive 10 SOL at $40.00 each, $400.00", above["line"])
        self.assertNotIn("less than you paid", above["line"])
        covered = quote.bad_case("SOL", 39.8, 40, 10, 5.38)
        self.assertEqual(covered["loss_usd"], -3.38)
        self.assertIn("you receive 10 SOL at $40.00 each, worth $398.00, and the premium covers", covered["line"])
        below = quote.bad_case("ETH", 1050, 1400, 0.5, 9.24)
        self.assertEqual(below["loss_usd"], 165.76)
        self.assertIn("about $165.76 less than you paid after the premium", below["line"])
        self.assertNotIn("$-", above["line"] + covered["line"] + below["line"])

    def test_only_usdc_on_hyperevm_is_quoted(self):
        for c in self.w.inv["ETH"]["combinations"].values():
            c["products"] = [p for p in c["products"] if p["collateralAsset"] != fakes.USDC]
        with self.assertRaises(fakes.rail.Refused):
            quote.build_quote("ETH", 750, "weekly")

    def test_a_strike_or_day_not_listed_names_what_is(self):
        with self.assertRaises(fakes.rail.Refused) as e:
            quote.build_quote("ETH", 750, "weekly", strike=1350)
        self.assertIn("1200, 1300, 1400, 1480", str(e.exception))
        with self.assertRaises(fakes.rail.Refused) as e:
            quote.build_quote("ETH", 750, on="2026-12-18")
        self.assertIn("2026-12-11, 2026-12-25", str(e.exception))

    def test_too_small_names_the_least_rysk_prices(self):
        small = lambda: client.RyskError("trade size too small")
        # 0.1 down to 0.001 fit $500 at $1,400, and Rysk refuses each; 0.5 is priced.
        self.w.quotes = [small() for _ in range(5)]
        q = quote.build_quote("ETH", 500, "weekly")
        self.assertFalse(q["tradeable"])
        self.assertEqual(q["min_size"], 0.5)
        self.assertIn("no less than 0.5 ETH, which needs $700", q["reasons"][0])
        self.assertIn("$600 on ETH-11DEC26-1200-P", q["reasons"][0])

    def test_the_delta_safeguard_is_waivable(self):
        q = quote.build_quote("ETH", 750, "weekly", strike=1480)
        self.assertFalse(q["tradeable"])
        self.assertTrue(q["waivable"])
        self.assertEqual(q["safeguards"][0]["id"], "exercise")
        q = quote.build_quote("ETH", 750, "weekly", strike=1480, waived=("exercise",))
        self.assertTrue(q["tradeable"])

    def test_a_quote_with_seconds_left_is_for_choosing_only(self):
        self.w.quotes = [{"validUntil": int(time.time()) + 5}]
        q = quote.build_quote("ETH", 750, "weekly")
        self.assertFalse(q["tradeable"])
        self.assertIn("re-quote", q["reasons"][0])

    def test_screen_asks_every_asset_and_keeps_going_past_one_that_fails(self):
        self.w.inv["SOL"] = {"combinations": {"0": dict(fakes.combo(55, -0.1, index=62.7), products=[
            {"asset": fakes.USOL, "strikeAsset": fakes.USDC, "collateralAsset": fakes.USDC}])}}
        self.w.quotes = [client.RyskError("no maker")] * 20
        code, text = run("screen", "--collateral", "1000", "--tenor", "weekly")
        rows = json.loads(text)["rows"]
        self.assertEqual({r["asset"] for r in rows}, {"ETH", "SOL"})
        self.assertTrue(all(not r["tradeable"] for r in rows))

    def test_ticker_is_spot_and_no_book(self):
        code, text = run("ticker", "--instrument", "ETH-11DEC26-1400-P")
        t = json.loads(text)
        self.assertEqual(t["index"], 1502)
        self.assertIsNone(t["bid"])

    def test_settlement_reads_the_usdc_puts_market_token(self):
        self.w.expiry_prices = {str(fakes.EXPIRY): "140100000000", "1798185600": "0"}
        code, text = run("settlement", "--instrument", "ETH-11DEC26-1400-P")
        self.assertEqual(json.loads(text)["price"], 1401)
        self.w.expiry_prices = {str(fakes.EXPIRY): {"price": "140100000000", "verified": False}}
        code, text = run("settlement", "--instrument", "ETH-11DEC26-1400-P")
        self.assertIsNone(json.loads(text)["price"])

    def test_rysk_down_is_exit_1_with_ok_false(self):
        self.w.down = "could not reach Rysk for inventory: timeout"
        code, text = run("markets")
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(text)["ok"])


class Pace(unittest.TestCase):
    def test_a_refusal_for_pace_is_asked_again(self):
        calls = []

        def fake(method, params=None, timeout=None):
            calls.append(method)
            if len(calls) < 3:
                raise client.RyskError("Too many requests: max 1 request per 100ms")
            return {"ok": 1}

        with unittest.mock.patch.object(client, "_call", fake), \
                unittest.mock.patch.object(client.time, "sleep", lambda s: None):
            self.assertEqual(client.call("inventory"), {"ok": 1})
        self.assertEqual(len(calls), 3)

    def test_any_other_refusal_is_never_asked_again(self):
        calls = []

        def fake(method, params=None, timeout=None):
            calls.append(method)
            raise client.RyskError("trade size too small")

        with unittest.mock.patch.object(client, "_call", fake):
            with self.assertRaises(client.RyskError):
                client.call("request", {})
        self.assertEqual(len(calls), 1)


import unittest.mock  # noqa: E402

if __name__ == "__main__":
    unittest.main()
