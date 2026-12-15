"""`rysk.py open`: the owner's card for the bounds, then a fresh quote inside them, signed and confirmed."""
import contextlib
import io
import json
import time
import unittest
from unittest import mock

import fakes
from fakes import OWNER, TAKER, World

import client  # noqa: E402
import rail  # noqa: E402
import rysk  # noqa: E402

PUT = "ETH-11DEC26-1400-P"
KEY = "rysk:eth:1400:1"


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = rysk.main(list(argv))
    return code, json.loads(out.getvalue()), err.getvalue()


def sell(*extra, key=KEY, size="0.5", floor="9", cap="700"):
    return run("open", "--instrument", PUT, "--size", size, "--min-premium", floor, "--max-collateral", cap,
               "--idempotency-key", key, *extra)


class Base(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.stack = self.w.install()
        self.stack.enter_context(mock.patch.object(rysk, "RECONCILE_SEC", 0.05))
        self.stack.enter_context(mock.patch.object(rysk, "RECONCILE_POLL", 0.01))

    def tearDown(self):
        self.stack.close()

    def commands(self, *head):
        return [c for c in self.w.commands if c[:len(head)] == list(head)]

    def confirmations_signed(self):
        return [t for t in self.w.account_signs if t["primaryType"] == "Confirmation"]


class Gate(Base):
    def test_a_butler_that_cannot_sign_as_the_account_is_refused_before_any_card(self):
        for mode, said in (("unknown_flag", "unknown option: --smart-account"), ("off", "SIGN_TYPE_REFUSED"),
                           ("unknown_hands_free", "unknown option: --hands-free-only"),
                           ("smart_account_off", "SMART_ACCOUNT_SIGNING_OFF"), ("fields", "17 fields")):
            with self.subTest(mode):
                self.w.smart_account = {"*": mode}
                self.w.cards = []
                code, out, err = sell(key="k:" + mode)
                self.assertEqual(code, 2)
                self.assertFalse(out["ok"])
                self.assertEqual(out["error"]["code"], "refused")
                self.assertIn("isn't available on this Butler yet", out["error"]["message"])
                self.assertIn(said, out["error"]["message"])
                self.assertIn("nothing was filed", out["error"]["message"])
                self.assertEqual(self.w.cards, [])
                self.assertEqual(self.commands("bevo-wallet", "send-transaction"), [])
                self.assertEqual(self.w.requests, [], "no quote is asked for")
                self.assertEqual([t["primaryType"] for t in self.w.account_signs][-1], "SigningCheck")

    def test_the_check_approves_nothing_anywhere(self):
        self.w.allowance[TAKER.lower()] = 700 * 10 ** 6
        sell()
        check = self.w.account_signs[0]
        self.assertEqual(check["primaryType"], "SigningCheck")
        self.assertEqual(check["domain"]["verifyingContract"], rail.APPROVAL_ADDRESS)
        self.assertEqual(check["domain"]["chainId"], 999)
        self.assertEqual(check["message"]["account"], TAKER)
        self.assertTrue(check["message"]["key"].startswith(KEY + ":signcheck:"))
        argv = next(c for c in self.commands("bevo-wallet", "sign-typed-data") if rail.SMART_ACCOUNT_FLAG in c)
        self.assertIn("--auto-execute", argv)
        self.assertIn(rail.HANDS_FREE_FLAG, argv)

    def test_a_check_that_would_ask_from_chat_files_nothing(self):
        self.w.smart_account = {"*": "would_ask"}
        code, out, _ = sell()
        self.assertEqual(code, 2)
        message = out["error"]["message"]
        self.assertIn("selling on Rysk from chat isn't available on this Butler yet", message)
        self.assertIn("signatureAsks", message)
        self.assertIn("A duty can sell from its own wallet", message)
        self.assertIn("nothing was filed", message)
        self.assertNotIn("reject", message)
        self.assertEqual(self.w.cards, [])
        self.assertEqual(self.commands("bevo-wallet", "send-transaction"), [])
        self.assertEqual(self.w.requests, [])
        code, out, _ = run("account")
        self.assertIs(out["selling"]["available"], False)
        self.assertIn("from chat", out["selling"]["why"])

    def test_the_reason_code_is_read_from_the_error_text_when_the_answer_has_no_field(self):
        self.w.smart_account = {"*": "would_ask_no_reason_code"}
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("from chat isn't available", out["error"]["message"])
        self.assertIn("signatureAsks", out["error"]["message"])
        self.assertEqual(self.w.cards, [])

    def test_a_check_filed_as_a_card_stops_the_sale(self):
        self.w.smart_account = {"*": "card"}
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("would ask on a card", out["error"]["message"])
        self.assertIn("reject it", out["error"]["message"])
        self.assertEqual(self.w.cards, [])

    def test_a_server_that_cannot_be_reached_is_unread_not_refused(self):
        self.w.smart_account = {"*": "down"}
        code, out, _ = sell()
        self.assertEqual(code, 1)
        self.assertEqual(out["error"]["code"], "unreadable")
        self.assertEqual(self.w.cards, [])

    def test_the_account_says_selling_is_unavailable_once_a_sale_found_it(self):
        code, out, _ = run("account")
        self.assertIsNone(out["selling"]["available"])
        self.w.smart_account = {"*": "off"}
        sell()
        code, out, _ = run("account")
        self.assertIs(out["selling"]["available"], False)
        self.assertIn("isn't available on this Butler yet", out["selling"]["why"])
        self.w.smart_account = {"*": "signed"}
        self.assertEqual(sell(key="k:again")[0], 0, "a sale always asks again")
        code, out, _ = run("account")
        self.assertIs(out["selling"]["available"], True)
        self.assertIsNone(out["selling"]["why"])

    def test_a_wallet_that_would_ask_on_a_card_is_refused_before_filing(self):
        self.w.signer = {"approval": "card", "reasonCode": "butlerSendsAsk"}
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("butlerSendsAsk", out["error"]["message"])
        self.assertEqual(self.commands("bevo-wallet", "sign-typed-data"), [])


class FilesTheCard(Base):
    def test_files_the_allowance_then_the_approval_with_the_bounds(self):
        code, out, _ = sell()
        self.assertEqual(code, 0, out)
        self.assertEqual(out["waiting_for"], "approval")
        self.assertIn("second card", out["card_line"])
        send = self.commands("bevo-wallet", "send-transaction")[0]
        self.assertEqual(send[send.index("--chain-id") + 1], "999")
        self.assertEqual(send[send.index("--to") + 1], rail.USDC_HYPEREVM)
        # approve(marginPool, 700 USDC): exactly the collateral
        self.assertEqual(send[send.index("--data") + 1], rail.approve_data(client.MARGIN_POOL, 700 * 10 ** 6))
        self.assertIn("--main-wallet", send)
        _, typed, argv = self.w.cards[-1]
        self.assertEqual(typed["domain"]["verifyingContract"], "0x" + "0" * 32 + "7279736b")
        self.assertEqual(typed["domain"]["name"], "Rysk")
        m = typed["message"]
        self.assertIn("0.5 ETH", m["summary"])
        self.assertNotIn("$9.00", m["summary"])
        self.assertEqual(m["leastPremium"], "$9.00 after Rysk's fee, or nothing is sold")
        self.assertEqual(m["collateral"], "700.00 USDC, locked until expiry")
        self.assertIn(TAKER, m["from"])
        self.assertEqual(len(typed["types"]["VenueAction"]), 11)
        self.assertEqual(self.w.requests, [], "no quote is asked for before the owner's yes")

    def test_no_allowance_card_when_the_account_already_allows_it(self):
        self.w.allowance[TAKER.lower()] = 700 * 10 ** 6
        code, out, _ = sell()
        self.assertEqual(code, 0)
        self.assertEqual(self.commands("bevo-wallet", "send-transaction"), [])
        self.assertNotIn("second card", out["card_line"])

    def test_refuses_an_account_short_of_the_collateral_naming_the_deposit(self):
        self.w.usdc[TAKER.lower()] = 650 * 10 ** 6
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("deposit at least 50", out["error"]["message"])
        self.assertEqual(self.commands("bevo-wallet", "sign-typed-data"), [])

    def test_refuses_collateral_over_the_cap(self):
        code, out, _ = sell(cap="650")
        self.assertEqual(code, 2)
        self.assertIn("over --max-collateral", out["error"]["message"])

    def test_refuses_a_put_rysk_does_not_list_and_a_call(self):
        code, out, _ = run("open", "--instrument", "ETH-11DEC26-1450-P", "--size", "0.5", "--min-premium", "1",
                           "--max-collateral", "800", "--idempotency-key", "k2")
        self.assertEqual(code, 2)
        self.assertIn("not listing", out["error"]["message"])
        code, out, _ = run("open", "--instrument", "ETH-11DEC26-1400-C", "--size", "0.5", "--min-premium", "1",
                           "--max-collateral", "800", "--idempotency-key", "k3")
        self.assertEqual(code, 2)
        self.assertIn("puts only", out["error"]["message"])

    def test_a_put_past_the_delta_safeguard_needs_its_waiver(self):
        code, out, _ = run("open", "--instrument", "ETH-11DEC26-1480-P", "--size", "0.5", "--min-premium", "1",
                           "--max-collateral", "800", "--idempotency-key", "k4")
        self.assertEqual(code, 2)
        self.assertIn("probably be exercised", out["error"]["message"])
        code, out, _ = run("open", "--instrument", "ETH-11DEC26-1480-P", "--size", "0.5", "--min-premium", "1",
                           "--max-collateral", "800", "--waive", "exercise", "--idempotency-key", "k5")
        self.assertEqual(code, 0, out)

    def test_the_same_key_for_another_sale_is_refused(self):
        sell()
        code, out, _ = sell(floor="8")
        self.assertEqual(code, 2)
        self.assertIn("used for another sale", out["error"]["message"])

    def test_running_again_before_approval_waits_and_files_nothing_new(self):
        sell()
        cards = len(self.w.cards)
        code, out, _ = sell()
        self.assertEqual(code, 0)
        self.assertEqual(out["waiting_for"], "approval")
        self.assertEqual(len(self.w.cards), cards)


class CarriesItOut(Base):
    def approved(self, allowance=True):
        code, out, _ = sell()
        self.assertEqual(code, 0)
        self.w.sign_card()
        if allowance:
            self.w.approve_tx(KEY + ":allow")

    def test_sells_a_fresh_quote_inside_the_bounds(self):
        self.w.gas = 120000
        self.approved()
        code, out, _ = sell()
        self.assertEqual(code, 0, out)
        self.assertTrue(out["ok"])
        self.assertEqual(out["filled_size"], 0.5)
        self.assertEqual(out["premium_usd"], 9.66)
        self.assertEqual(out["fee_usd"], 0.12)
        self.assertEqual(out["net_usd"], 9.54)
        self.assertEqual(out["collateral_usdc"], "700")
        sent = self.w.confirms[0]
        self.assertEqual(sent["taker"], TAKER)
        self.assertTrue(sent["isEIP1271"])
        self.assertEqual(sent["collateralAmount"], str(700 * 10 ** 6))
        self.assertEqual(sent["gasFee"], "120000")
        self.assertEqual(sent["quantity"], str(5 * 10 ** 17))
        self.assertEqual(sent["strike"], str(1400 * 10 ** 8))
        req = self.w.requests[0]
        self.assertEqual(req["taker"], TAKER)
        self.assertEqual(req["collateralAsset"].lower(), fakes.USDC)
        sign = self.commands("bevo-wallet", "sign-typed-data")[-1]
        self.assertIn("--auto-execute", sign)
        self.assertIn(rail.SMART_ACCOUNT_FLAG, sign)
        self.assertEqual(json.loads(sign[sign.index("--data") + 1])["primaryType"], "Confirmation",
                         "the typed data goes as it is: the Butler wraps it for the account, never the skill")
        self.assertEqual(sign[sign.index("--chain-id") + 1], "999")
        # Once done, the same command answers the same fill and sends nothing again.
        code, again, _ = sell()
        self.assertEqual(code, 0)
        self.assertTrue(again["already_done"])
        self.assertEqual(len(self.w.confirms), 1)

    def test_waits_for_the_allowance_card(self):
        self.approved(allowance=False)
        code, out, _ = sell()
        self.assertEqual(code, 0)
        self.assertEqual(out["waiting_for"], "allowance")
        self.assertEqual(self.w.confirms, [])

    def test_an_allowance_card_turned_down_ends_it_quietly(self):
        self.approved(allowance=False)
        self.w.ledger[KEY + ":allow"] = {"approvalStatus": "rejected"}
        code, out, err = sell()
        self.assertEqual(code, 2)
        self.assertIn("not approved", out["error"]["message"])
        code, out, _ = sell()
        self.assertIn("never filed again", out["error"]["message"])

    def test_a_quote_under_the_floor_is_asked_again_then_nothing_is_sold(self):
        self.w.default_price = 17.0  # 8.50 for 0.5, under the $9 floor
        self.approved()
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("in 3 tries", out["error"]["message"])
        self.assertIn("under the approved $9.00", out["error"]["message"])
        self.assertEqual(len(self.w.requests), 3)
        self.assertEqual(self.w.confirms, [])
        code, out, _ = sell()
        self.assertIn("never filed again", out["error"]["message"])

    def test_a_quote_for_another_strike_size_or_asset_is_never_signed(self):
        self.w.quotes = [{"strike": str(1300 * 10 ** 8)}, {"quantity": str(10 ** 18)}, {"assetAddress": fakes.WETH}]
        self.approved()
        code, out, _ = sell()
        self.assertEqual(code, 2)
        msg = out["error"]["message"]
        self.assertIn("different strike", msg)
        self.assertIn("different size", msg)
        self.assertIn("different asset", msg)
        self.assertEqual(self.confirmations_signed(), [])

    def test_a_quote_about_to_die_is_asked_again(self):
        self.w.quotes = [{"validUntil": int(time.time()) + 3}]
        self.approved()
        code, out, _ = sell()
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.w.requests), 2)

    def test_a_put_that_moved_toward_the_money_is_not_sold(self):
        self.approved()
        for c in self.w.inv["ETH"]["combinations"].values():
            if c["strike"] == 1400:
                c["delta"] = -0.4
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("probably be exercised", out["error"]["message"])
        self.assertEqual(self.w.requests, [])

    def test_a_confirmation_the_butler_will_not_sign_sells_nothing(self):
        self.w.smart_account = {"SigningCheck": "signed", "Confirmation": "fields"}
        self.approved()
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("isn't available on this Butler yet", out["error"]["message"])
        self.assertIn("Nothing was sold", out["error"]["message"])
        self.assertEqual(self.w.confirms, [])
        self.assertEqual(len(self.confirmations_signed()), 1, "refused once, never asked again")
        code, out, _ = sell()
        self.assertIn("never filed again", out["error"]["message"])

    def test_a_confirmation_that_would_ask_sells_nothing_and_files_nothing(self):
        self.w.smart_account = {"SigningCheck": "signed", "Confirmation": "would_ask"}
        self.approved()
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("from chat isn't available", out["error"]["message"])
        self.assertIn("Nothing was filed and nothing was sold", out["error"]["message"])
        self.assertEqual(self.w.confirms, [])
        self.assertEqual(len(self.confirmations_signed()), 1)
        confirm = [c for c in self.commands("bevo-wallet", "sign-typed-data")
                   if json.loads(c[c.index("--data") + 1])["primaryType"] == "Confirmation"]
        self.assertTrue(all(rail.HANDS_FREE_FLAG in c for c in confirm))

    def test_a_confirmation_filed_as_a_card_sells_nothing(self):
        self.w.smart_account = {"SigningCheck": "signed", "Confirmation": "card"}
        self.approved()
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("reject that card", out["error"]["message"])
        self.assertEqual(self.w.confirms, [])

    def test_a_signature_the_account_refuses_never_reaches_rysk(self):
        self.w.accept_signature = False
        self.approved()
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("did not accept the signature", out["error"]["message"])
        self.assertEqual(self.w.confirms, [])

    def test_rysk_refusing_the_confirmation_asks_again(self):
        self.w.confirm_answer = client.RyskError("quote expired")
        self.approved()
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("Rysk refused it (quote expired)", out["error"]["message"])
        self.assertEqual(len(self.w.confirms), 3)

    def test_no_answer_to_the_confirmation_is_found_in_the_positions(self):
        self.w.confirm_answer = client.OutcomeUnknown("timeout")
        self.w.positions[TAKER.lower()] = [fakes.position_row(
            strike=1400, quantity=0.5, expiry=fakes.EXPIRY, status="", address=fakes.UETH,
            created=int(time.time()), collateral_back=0)]
        self.approved()
        code, out, _ = sell()
        self.assertEqual(code, 0, out)
        self.assertEqual(out["tx"], "0x" + "16" * 32)

    def test_no_answer_and_nothing_listed_is_exit_3_and_never_sent_again(self):
        self.w.confirm_answer = client.OutcomeUnknown("timeout")
        self.approved()
        code, out, err = sell()
        self.assertEqual(code, 3)
        self.assertEqual(out["error"]["code"], "may_have_acted")
        self.assertIn("never sent again", err)
        code, out, _ = sell()
        self.assertEqual(code, 3)
        self.assertIn("never sent twice", out["error"]["message"])
        self.assertEqual(len(self.w.confirms), 1)

    def test_an_approval_signed_by_another_key_is_refused(self):
        sell()
        self.w.sign_card(signer_key=fakes.OTHER_KEY)
        self.w.approve_tx(KEY + ":allow")
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("not signed by your wallet", out["error"]["message"])
        self.assertEqual(self.w.requests, [])

    def test_an_approval_card_rejected_ends_quietly(self):
        sell()
        key = self.w.cards[-1][0]
        self.w.ledger[key] = {"approvalStatus": "rejected"}
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("not signed", out["error"]["message"])

    def test_an_expired_approval_is_never_used(self):
        sell()
        self.w.sign_card()
        self.w.approve_tx(KEY + ":allow")
        with mock.patch.object(rail.time, "time", lambda: time.monotonic() + 10 ** 10):
            code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertEqual(self.w.confirms, [])


class DutyWallet(Base):
    def test_a_duty_signs_from_its_own_wallet_hands_free(self):
        code, out, _ = run("open", "--instrument", PUT, "--size", "0.5", "--min-premium", "9", "--max-collateral",
                           "700", "--idempotency-key", "duty-1:" + KEY, "--wallet", OWNER, "--auto-execute")
        self.assertEqual(code, 0, out)
        for argv in self.commands("bevo-wallet", "sign-typed-data") + self.commands("bevo-wallet", "send-transaction"):
            self.assertIn("--sign-by-duty-wallet", argv)
            self.assertIn("--auto-execute", argv)


if __name__ == "__main__":
    unittest.main()
