"""`rysk.py open`. From chat: the allowance card when one is needed, then one card, Rysk's own
`Confirmation` signed as the HyperEVM account, sent only when approved while its price lives. From a
duty's own wallet: no card, a fresh quote inside the bounds signed at once."""
import contextlib
import io
import json
import os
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
OPEN = ["open", "--instrument", PUT, "--size", "0.5", "--min-premium", "9", "--max-collateral", "700",
        "--idempotency-key", KEY]


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = rysk.main(list(argv))
    return code, json.loads(out.getvalue()), err.getvalue()


def sell(*extra, key=KEY, size="0.5", floor="9", cap="700"):
    return run("open", "--instrument", PUT, "--size", size, "--min-premium", floor, "--max-collateral", cap,
               "--idempotency-key", key, *extra)


def duty(*extra, key="duty-1:" + KEY, floor="9"):
    return sell("--wallet", OWNER, "--auto-execute", *extra, key=key, floor=floor)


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

    def signs(self):
        return [(c, json.loads(c[c.index("--data") + 1])) for c in self.commands("bevo-wallet", "sign-typed-data")]

    def background(self, between=lambda: None):
        """The background run that finishes the card (rail.watch), as the Butler starts it, with `between`
        run at each of its pauses: (exit code, the notes it sent)."""
        notes = []
        with mock.patch.dict(os.environ, {rail.WATCH_ENV: "1"}), mock.patch.object(rail, "notify", notes.append), \
                mock.patch.object(rail.time, "sleep", lambda s: between()), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = rysk.main(list(OPEN))
        return code, notes


class Chat(Base):
    def setUp(self):
        super().setUp()
        self.w.allowance[TAKER.lower()] = 700 * 10 ** 6

    def filed(self, **kw):
        code, out, _ = sell(**kw)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["waiting_for"], "approval")
        return out


class OneCard(Chat):
    def test_the_card_is_the_exact_confirmation_signed_as_the_account(self):
        self.w.gas = 120000
        out = self.filed()
        self.assertEqual(len(self.w.cards), 1, "one card, nothing else")
        key, typed, argv = self.w.cards[0]
        self.assertEqual(typed["primaryType"], "Confirmation")
        self.assertEqual(typed["domain"]["verifyingContract"], rail.checksummed(client.VERIFYING_CONTRACT))
        self.assertIn(rail.SMART_ACCOUNT_FLAG, argv)
        self.assertNotIn("--hands-free-only", argv)
        self.assertNotIn("--auto-execute", argv)
        self.assertNotIn("--wallet", argv)
        self.assertEqual(argv[argv.index("--chain-id") + 1], "999")
        self.assertTrue(key.startswith(KEY + ":sale:"))
        m = typed["message"]
        q = self.w.requests[0]
        self.assertEqual(m["taker"], TAKER)
        self.assertEqual(m["quantity"], q["quantity"])
        self.assertEqual(m["strike"], q["strike"])
        self.assertEqual(m["price"], str(19320000 * 10 ** 12))
        self.assertEqual(m["collateralAmount"], str(700 * 10 ** 6))
        self.assertEqual(m["gasFee"], "120000")
        self.assertIs(m["isPut"], True)
        self.assertIs(m["isTakerBuy"], False)
        reading = json.loads(argv[argv.index("--reading") + 1])
        self.assertEqual(reading["You receive"], "$9.54 now, after Rysk's fee of $0.12")
        self.assertEqual(reading["Size"], "0.5 ETH")
        self.assertEqual(reading["Collateral"], "700.00 USDC, locked until expiry")
        self.assertRegex(reading["Price holds until"], r"^\d\d:\d\d:\d\d UTC: approve within about 4[0-8] s$")
        self.assertIn(TAKER, reading["From"])
        purpose = argv[argv.index("--purpose") + 1]
        self.assertTrue(purpose.startswith("Sell 0.5 ETH $1,400 put on Rysk for $9.54; approve by "), purpose)
        self.assertIn("approve within about", out["card_line"])
        self.assertNotIn("announce", out)
        self.assertEqual(self.commands("bevo-wallet", "send-transaction"), [])
        self.assertEqual([t["primaryType"] for t in self.w.account_signs], ["Confirmation"], "no check is signed")
        self.assertEqual(self.commands("bevo-wallet", "signer"), [])

    def test_approved_in_time_it_is_sent_once(self):
        self.w.gas = 120000
        self.filed()
        self.w.sign_card()
        code, out, _ = sell()
        self.assertEqual(code, 0, out)
        self.assertEqual(out["net_usd"], 9.54)
        self.assertEqual(out["fee_usd"], 0.12)
        self.assertEqual(out["collateral_usdc"], "700")
        self.assertEqual(len(self.w.confirms), 1)
        sent = self.w.confirms[0]
        signature = self.w.ledger[self.w.cards[0][0]]["approvalOutcome"]["signature"]
        self.assertEqual(sent["signature"], signature)
        self.assertTrue(sent["isEIP1271"])
        self.assertEqual(sent["nonce"], self.w.cards[0][1]["message"]["nonce"])
        self.assertEqual(len(self.w.requests), 1, "the price on the card is the price sent")
        code, again, _ = sell()
        self.assertTrue(again["already_done"])
        self.assertEqual(len(self.w.confirms), 1)

    def test_the_background_run_sends_it_the_moment_it_is_approved(self):
        self.filed()
        code, notes = self.background(between=self.w.sign_card)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.w.confirms), 1)
        self.assertEqual(len(notes), 1)
        self.assertTrue(notes[0].startswith("Done: sold 0.5 ETH-11DEC26-1400-P"), notes)

    def test_approved_after_the_price_died_nothing_is_sent_and_the_owner_is_told(self):
        self.filed()
        self.w.sign_card()
        valid_until = rail.load_approval(KEY)["valid_until"]
        with mock.patch.object(rail.time, "time", lambda: valid_until - rysk.MIN_QUOTE_SECONDS_LEFT + 1):
            code, notes = self.background()
        self.assertEqual(code, 2)
        self.assertEqual(self.w.confirms, [])
        self.assertEqual(notes, ["The price expired before approval; nothing sold — ask again for a new price."])
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("the price expired before approval", out["error"]["message"])
        self.assertIn("never filed again", out["error"]["message"])
        self.assertEqual(len(self.w.cards), 1, "no new card is filed")
        self.assertEqual(len(self.w.requests), 1, "and no new quote is asked for")

    def test_a_card_still_pending_when_its_price_dies_stays_watched_and_is_never_refiled(self):
        self.filed()
        valid_until = rail.load_approval(KEY)["valid_until"]
        with mock.patch.object(rail.time, "time", lambda: valid_until + 1):
            code, out, _ = sell()
        self.assertEqual(code, 0)
        self.assertTrue(out["price_expired"])
        self.assertEqual(out["approve_within_sec"], 0)
        self.assertIn("approving it now sells nothing", out["card_line"])
        self.assertEqual(len(self.w.cards), 1)
        self.assertEqual(len(self.w.requests), 1)
        self.w.sign_card()
        with mock.patch.object(rail.time, "time", lambda: valid_until + 300):
            code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("the price expired before approval", out["error"]["message"])
        self.assertEqual(self.w.confirms, [])

    def test_the_background_run_outlives_the_cards_own_life(self):
        self.assertGreater(rail.WATCH_MAX_SEC, rysk.ALLOWANCE_WAIT_SEC + rail.CARD_PENDING_SEC)

    def test_a_rejected_card_does_nothing_and_says_nothing(self):
        self.filed()
        self.w.ledger[self.w.cards[0][0]] = {"approvalStatus": "rejected"}
        code, notes = self.background()
        self.assertEqual(code, 2)
        self.assertEqual(notes, [])
        self.assertEqual(self.w.confirms, [])
        code, out, _ = sell()
        self.assertIn("not approved", out["error"]["message"])
        self.assertEqual(len(self.w.cards), 1)

    def test_a_card_the_butler_could_not_sign_sells_nothing(self):
        self.filed()
        self.w.ledger[self.w.cards[0][0]] = {"approvalStatus": "failed", "approvalFailureReason": "account said no"}
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("could not sign", out["error"]["message"])
        self.assertEqual(self.w.confirms, [])

    def test_a_signature_the_account_refuses_never_reaches_rysk(self):
        self.w.accept_signature = False
        self.filed()
        self.w.sign_card()
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("did not accept the signature", out["error"]["message"])
        self.assertEqual(self.w.confirms, [])

    def test_rysk_refusing_the_confirmation_is_never_sent_again(self):
        self.w.confirm_answer = client.RyskError("quote expired")
        self.filed()
        self.w.sign_card()
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("Rysk refused the confirmation (quote expired)", out["error"]["message"])
        sell()
        self.assertEqual(len(self.w.confirms), 1)

    def test_no_answer_to_the_confirmation_is_found_in_the_positions(self):
        self.w.confirm_answer = client.OutcomeUnknown("timeout")
        self.w.positions[TAKER.lower()] = [fakes.position_row(
            strike=1400, quantity=0.5, expiry=fakes.EXPIRY, status="", address=fakes.UETH,
            created=int(time.time()), collateral_back=0)]
        self.filed()
        self.w.sign_card()
        code, out, _ = sell()
        self.assertEqual(code, 0, out)
        self.assertEqual(out["tx"], "0x" + "16" * 32)

    def test_no_answer_and_nothing_listed_is_exit_3_and_never_sent_again(self):
        self.w.confirm_answer = client.OutcomeUnknown("timeout")
        self.filed()
        self.w.sign_card()
        code, out, err = sell()
        self.assertEqual(code, 3)
        self.assertEqual(out["error"]["code"], "may_have_acted")
        self.assertIn("never sent again", err)
        code, out, _ = sell()
        self.assertEqual(code, 3)
        self.assertIn("never sent twice", out["error"]["message"])
        self.assertEqual(len(self.w.confirms), 1)

    def test_running_again_before_approval_waits_and_files_nothing_new(self):
        self.filed()
        code, out, _ = sell()
        self.assertEqual(code, 0)
        self.assertEqual(out["waiting_for"], "approval")
        self.assertFalse(out.get("price_expired"))
        self.assertEqual(len(self.w.cards), 1)
        self.assertEqual(len(self.w.requests), 1)

    def test_the_same_key_for_another_sale_is_refused(self):
        self.filed()
        code, out, _ = sell(floor="8")
        self.assertEqual(code, 2)
        self.assertIn("used for another sale", out["error"]["message"])


class TheQuoteOnTheCard(Chat):
    def test_a_quote_with_too_little_life_is_asked_again(self):
        self.w.quotes = [{"validUntil": int(time.time()) + rysk.MIN_CARD_SECONDS_LEFT - 5}]
        self.filed()
        self.assertEqual(len(self.w.requests), 2)
        self.assertEqual(len(self.w.cards), 1)

    def test_a_quote_for_another_strike_size_or_asset_never_goes_on_a_card(self):
        self.w.quotes = [{"strike": str(1300 * 10 ** 8)}, {"quantity": str(10 ** 18)}, {"assetAddress": fakes.WETH}]
        code, out, _ = sell()
        self.assertEqual(code, 2)
        msg = out["error"]["message"]
        for what in ("different strike", "different size", "different asset", "Nothing was filed or sold"):
            self.assertIn(what, msg)
        self.assertEqual(self.w.cards, [])

    def test_a_price_under_the_agreed_floor_files_nothing(self):
        self.w.default_price = 17.0  # 8.50 for 0.5, under the $9 floor
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("Rysk now pays $8.50 after its fee, under the $9.00 agreed", out["error"]["message"])
        self.assertEqual(len(self.w.requests), 3)
        self.assertEqual(self.w.cards, [])


class Allowance(Base):
    def test_the_allowance_card_comes_before_the_quote(self):
        code, out, _ = sell()
        self.assertEqual(code, 0, out)
        self.assertEqual(out["waiting_for"], "allowance")
        self.assertIn("fresh price", out["card_line"])
        send = self.commands("bevo-wallet", "send-transaction")[0]
        self.assertEqual(send[send.index("--to") + 1], rail.USDC_HYPEREVM)
        self.assertEqual(send[send.index("--data") + 1], rail.approve_data(client.MARGIN_POOL, 700 * 10 ** 6))
        self.assertNotIn("--wallet", send)
        self.assertEqual(self.w.requests, [], "no quote is spent waiting on the allowance")
        self.assertEqual(self.w.cards, [])
        code, out, _ = sell()
        self.assertEqual(out["waiting_for"], "allowance")
        self.assertEqual(self.w.requests, [])
        self.w.approve_tx(KEY + ":allow")
        code, out, _ = sell()
        self.assertEqual(code, 0, out)
        self.assertEqual(out["waiting_for"], "approval")
        self.assertEqual(len(self.w.requests), 1)
        self.assertEqual([t["primaryType"] for _, t, _ in self.w.cards], ["Confirmation"])
        self.assertEqual(len(self.commands("bevo-wallet", "send-transaction")), 1)

    def test_the_background_run_files_the_card_once_the_allowance_lands_and_says_so(self):
        sell()

        def owner():
            if KEY + ":allow" in self.w.ledger and not self.w.cards:
                self.w.approve_tx(KEY + ":allow")
            elif self.w.cards:
                self.w.sign_card()

        code, notes = self.background(between=owner)
        self.assertEqual(code, 0)
        self.assertEqual(len(notes), 2, notes)
        self.assertTrue(notes[0].startswith("Rysk's price is on a card: sell 0.5 ETH of the $1,400 put"), notes)
        self.assertIn("later, nothing is sold", notes[0])
        self.assertTrue(notes[1].startswith("Done: sold"), notes)
        self.assertEqual(len(self.w.confirms), 1)

    def test_an_allowance_card_turned_down_ends_it_with_nothing_asked(self):
        sell()
        self.w.ledger[KEY + ":allow"] = {"approvalStatus": "rejected"}
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("not approved", out["error"]["message"])
        self.assertEqual(self.w.requests, [])
        code, out, _ = sell()
        self.assertIn("never filed again", out["error"]["message"])

    def test_an_allowance_card_left_unapproved_lapses(self):
        sell()
        with mock.patch.object(rail.time, "time", lambda: fakes.clock() + rysk.ALLOWANCE_WAIT_SEC + 1):
            code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("expired unapproved", out["error"]["message"])
        self.assertEqual(self.w.requests, [])

    def test_a_put_that_moved_toward_the_money_while_the_allowance_waited_gets_no_card(self):
        sell()
        self.w.approve_tx(KEY + ":allow")
        for c in self.w.inv["ETH"]["combinations"].values():
            if c["strike"] == 1400:
                c["delta"] = -0.4
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("probably be exercised", out["error"]["message"])
        self.assertEqual(self.w.requests, [])
        self.assertEqual(self.w.cards, [])


class WalletNaming(Base):
    """Which wallet signs is said with `--wallet <id>` (Butler names wallets by id or label, never address);
    a chat names none and the Butler signs with the main wallet."""

    def setUp(self):
        super().setUp()
        self.stack.enter_context(mock.patch.dict(rail._WALLET_IDS, clear=True))

    def test_a_duty_names_its_wallet_by_the_id_butler_lists(self):
        code, out, _ = duty()
        self.assertEqual(code, 0, out)
        for argv in self.commands("bevo-wallet", "sign-typed-data") + self.commands("bevo-wallet", "send-transaction"):
            self.assertEqual(argv[argv.index("--wallet") + 1], fakes.DUTY_WALLET_ID)
        for argv in self.commands("bevo-wallet", "signer"):
            self.assertEqual(argv[argv.index("--expect-wallet") + 1], fakes.DUTY_WALLET_ID)
        self.assertEqual(len(self.commands("bevo-wallet", "list")), 1, "looked up once a run")

    def test_a_wallet_butler_does_not_list_signs_nothing(self):
        answer = self.w.answer
        self.stack.enter_context(mock.patch.object(
            self.w, "answer", lambda argv: {"wallets": []} if argv[:2] == ["bevo-wallet", "list"] else answer(argv)))
        code, out, _ = duty()
        self.assertEqual(code, 2, out)
        self.assertIn("bevo-wallet list", out["error"]["message"])
        self.assertEqual((self.signs(), self.commands("bevo-wallet", "send-transaction")), ([], []))

    def test_in_a_duty_s_run_a_sale_that_names_no_wallet_signs_nothing(self):
        self.stack.enter_context(mock.patch.dict(os.environ, {"BEVO_SERVICE_ID": "duty-1"}))
        code, out, _ = sell()
        self.assertEqual(code, 2, out)
        self.assertIn("--wallet", out["error"]["message"])
        self.assertEqual(self.signs(), [])


class Prechecks(Base):
    def test_refuses_an_account_short_of_the_collateral_naming_the_deposit(self):
        self.w.usdc[TAKER.lower()] = 650 * 10 ** 6
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("deposit at least 50", out["error"]["message"])
        self.assertEqual(self.commands("bevo-wallet", "sign-typed-data"), [])
        self.assertEqual(self.commands("bevo-wallet", "send-transaction"), [])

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
        self.w.allowance[TAKER.lower()] = 800 * 10 ** 6
        args = ["open", "--instrument", "ETH-11DEC26-1480-P", "--size", "0.5", "--min-premium", "1",
                "--max-collateral", "800"]
        code, out, _ = run(*args, "--idempotency-key", "k4")
        self.assertEqual(code, 2)
        self.assertIn("probably be exercised", out["error"]["message"])
        code, out, _ = run(*args, "--waive", "exercise", "--idempotency-key", "k5")
        self.assertEqual(code, 0, out)


class Unavailable(Chat):
    def test_a_butler_that_cannot_sign_as_the_account_files_nothing(self):
        for mode, said in (("unknown_flag", "unknown option: --smart-account"), ("off", "SIGN_TYPE_REFUSED"),
                           ("smart_account_off", "SMART_ACCOUNT_SIGNING_OFF"), ("fields", "17 fields"),
                           ("refused_with_reason", "SIGN_TYPE_REFUSED (typeNotAllowed)")):
            with self.subTest(mode):
                self.w.smart_account = {"*": mode}
                code, out, _ = sell(key="k:" + mode)
                self.assertEqual(code, 2)
                self.assertEqual(out["error"]["code"], "refused")
                message = out["error"]["message"]
                self.assertTrue(message.startswith("selling on Rysk isn't available on this Butler yet"), message)
                self.assertIn(said, message)
                self.assertIn("nothing was filed", message)
                self.assertEqual(self.w.cards, [])
                self.assertIsNone(rail.load_approval("k:" + mode))
        code, out, _ = run("account")
        self.assertIs(out["selling"]["available"], False)
        self.assertIn("isn't available on this Butler yet", out["selling"]["why"])

    def test_the_account_says_selling_works_once_a_card_was_filed(self):
        code, out, _ = run("account")
        self.assertIsNone(out["selling"]["available"])
        self.filed()
        code, out, _ = run("account")
        self.assertIs(out["selling"]["available"], True)

    def test_too_many_cards_waiting_files_nothing(self):
        self.w.smart_account = {"*": "pending_limit"}
        code, out, _ = sell()
        self.assertEqual(code, 2)
        self.assertIn("approve or reject them", out["error"]["message"])
        self.assertEqual(self.w.cards, [])

    def test_a_server_that_cannot_be_reached_is_unread_not_refused(self):
        self.w.smart_account = {"*": "down"}
        code, out, _ = sell()
        self.assertEqual(code, 1)
        self.assertEqual(out["error"]["code"], "unreadable")
        self.assertEqual(self.w.cards, [])


class Duty(Base):
    """A running duty's own wallet sells with no card: the Confirmation signed at once as its account
    (`--smart-account --auto-execute`), nothing signed before it. Where the Butler files a card instead,
    the duty cannot sell now, and that card's signature is never sent."""

    def setUp(self):
        super().setUp()
        self.w.allowance[TAKER.lower()] = 700 * 10 ** 6

    def account_requests(self):
        return [(c, t) for c, t in self.signs() if rail.SMART_ACCOUNT_FLAG in c]

    def assert_never_sent_late(self, key="duty-1:" + KEY):
        """The owner approves the card the Butler filed, late; running the duty again sends nothing."""
        self.w.duty_asks = None
        if self.w.cards:
            self.w.sign_card()
        for k in [k for k in self.w.ledger if k.endswith(":allow")]:
            self.w.approve_tx(k)
        code, out, _ = duty(key=key)
        self.assertEqual(code, 2)
        self.assertIn("never filed again", out["error"]["message"])
        self.assertEqual(self.w.confirms, [])

    def test_a_duty_sells_in_one_run_with_no_card(self):
        code, out, _ = duty()
        self.assertEqual(code, 0, out)
        self.assertEqual(out["filled_size"], 0.5)
        self.assertEqual(self.w.cards, [], "no card for the owner")
        self.assertEqual([t["primaryType"] for t in self.w.account_signs], ["Confirmation"], "nothing signed before it")
        for argv, _ in self.account_requests():
            self.assertIn("--auto-execute", argv)
            self.assertEqual(argv[argv.index("--wallet") + 1], fakes.DUTY_WALLET_ID)
            self.assertNotIn("--reading", argv)
        for argv in self.w.commands:
            self.assertNotIn("--hands-free-only", argv)
        for argv in self.commands("bevo-wallet"):
            self.assertNotIn("--main-wallet", argv)
            self.assertNotIn("--sign-by-duty-wallet", argv)
        self.assertEqual(len(self.w.confirms), 1)
        self.assertIn("Least premium: $9.00", out["approved"])
        code, again, _ = duty()
        self.assertTrue(again["already_done"])
        self.assertEqual(len(self.w.confirms), 1)
        code, out, _ = run("account", "--wallet", OWNER)
        self.assertIs(out["selling"]["available"], True)

    def test_a_duty_sends_its_own_allowance_then_sells(self):
        self.w.allowance = {}
        code, out, _ = duty()
        self.assertEqual(code, 0, out)
        self.assertEqual(out["waiting_for"], "allowance")
        self.assertEqual(self.w.requests, [], "no quote before the allowance is in")
        send = self.commands("bevo-wallet", "send-transaction")[0]
        self.assertIn("--auto-execute", send)
        self.assertEqual(send[send.index("--wallet") + 1], fakes.DUTY_WALLET_ID)
        code, out, _ = duty()
        self.assertEqual(code, 0, out)
        self.assertEqual(out["filled_size"], 0.5)
        self.assertEqual(len(self.commands("bevo-wallet", "send-transaction")), 1)

    def test_a_confirmation_filed_as_a_card_sells_nothing_now_or_later(self):
        self.w.duty_asks = "dutyPaused"
        code, out, _ = duty()
        self.assertEqual(code, 2)
        message = out["error"]["message"]
        self.assertIn("this duty cannot sell now", message)
        self.assertIn("dutyPaused", message)
        self.assertIn("reject the card it filed (#12)", message)
        self.assertEqual(len(self.w.cards), 1)
        self.assertEqual(len(self.w.requests), 1, "no second quote once a card was filed")
        self.assertEqual(self.commands("bevo-read", "request"), [], "the card is never read")
        self.assertIsNone(out.get("watch_pid"))
        code, account_out, _ = run("account", "--wallet", OWNER)
        self.assertIs(account_out["selling"]["available"], False)
        self.assert_never_sent_late()

    def test_an_allowance_filed_as_a_card_asks_rysk_nothing(self):
        self.w.allowance = {}
        self.w.duty_asks = "butlerAsksBeforeSends"
        code, out, _ = duty()
        self.assertEqual(code, 2)
        message = out["error"]["message"]
        self.assertIn("this duty cannot sell now", message)
        self.assertIn("reject the card it filed (#8)", message)
        self.assertEqual(self.w.requests, [])
        self.assertEqual(self.w.account_signs, [])
        self.assert_never_sent_late()

    def test_a_butler_set_to_ask_before_sends_files_nothing(self):
        self.w.signer = {**self.w.signer, "reasonCode": "butlerSendsAsk"}
        code, out, _ = duty()
        self.assertEqual(code, 2)
        self.assertIn("this duty cannot sell now", out["error"]["message"])
        self.assertIn("nothing was filed", out["error"]["message"])
        self.assertEqual(self.w.account_signs, [])
        self.assertEqual(self.commands("bevo-wallet", "send-transaction"), [])

    def test_a_duty_with_too_many_cards_waiting_files_nothing(self):
        self.w.smart_account = {"*": "pending_limit"}
        code, out, _ = duty()
        self.assertEqual(code, 2)
        self.assertIn("this duty cannot sell now", out["error"]["message"])
        self.assertEqual(self.w.cards, [])
        self.assertEqual(self.w.confirms, [])

    def test_an_older_server_with_signing_off_sells_nothing(self):
        self.w.smart_account = {"*": "smart_account_off"}
        code, out, _ = duty()
        self.assertEqual(code, 2)
        self.assertIn("isn't available on this Butler yet", out["error"]["message"])
        self.assertIn("SMART_ACCOUNT_SIGNING_OFF", out["error"]["message"])
        self.assertEqual(self.w.cards, [])
        self.assertEqual(self.w.confirms, [])

    def test_a_duty_asks_again_for_a_quote_about_to_die(self):
        self.w.quotes = [{"validUntil": int(time.time()) + 3}]
        code, out, _ = duty()
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.w.requests), 2)

    def test_a_duty_never_sells_under_its_floor(self):
        self.w.default_price = 17.0
        code, out, _ = duty()
        self.assertEqual(code, 2)
        self.assertIn("in 3 tries", out["error"]["message"])
        self.assertEqual(self.w.confirms, [])

    def test_a_duty_asks_again_when_rysk_refuses(self):
        self.w.confirm_answer = client.RyskError("quote expired")
        code, out, _ = duty()
        self.assertEqual(code, 2)
        self.assertIn("Rysk refused it (quote expired)", out["error"]["message"])
        self.assertEqual(len(self.w.confirms), 3)

    def test_a_duty_confirmation_the_butler_will_not_sign_sells_nothing(self):
        self.w.smart_account = {"Confirmation": "fields"}
        code, out, _ = duty()
        self.assertEqual(code, 2)
        self.assertIn("isn't available on this Butler yet", out["error"]["message"])
        self.assertEqual(self.w.confirms, [])

    def test_a_chat_key_is_never_carried_out_by_a_duty(self):
        sell()
        code, out, _ = duty(key=KEY)
        self.assertEqual(code, 2)
        self.assertIn("was not a duty's sale", out["error"]["message"])
        self.assertEqual(self.w.confirms, [])


if __name__ == "__main__":
    unittest.main()
