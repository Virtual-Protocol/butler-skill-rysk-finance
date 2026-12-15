"""The shared rail: hashing against viem, the smart account against the factory on HyperEVM, the card
in each language, and the envelope a duty's `bevo.run` reads."""
import contextlib
import importlib.util
import io
import json
import re
import string
import sys
import unittest
from unittest import mock

import fakes
from fakes import World

import client  # noqa: E402
import quote  # noqa: E402
import rail  # noqa: E402
import rysk  # noqa: E402

# viem's hashTypedData for a Rysk Confirmation and a VenueAction card, and
# privateKeyToAccount(0x59c6...690d).signTypedData of the card.
CONFIRMATION_DIGEST = "0xc5d9b91cdd84f71601c32d3ccdf9d4ece60c5a1df3911f30eb408a9d5a2a6e59"
#: Hardhat's first two public test accounts, and the HyperEVM account the MAv2 factory itself answers
#: for each (getAddressSemiModular(owner, 0), eth_call on HyperEVM, 2026-12-15).
TEST_ACCOUNTS = {"0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266": "0x65b5DE0251f553B2208762a4724303E750294D96",
                 "0x70997970C51812dc3A010C7d01b50e0d17dc79C8": "0xC1cd9df7902A204A3a51A62cA41672c0fEB282bd"}
CARD_DIGEST = "0x42af2ff9c1f45b113cae3b4b4c8ae9392df290ba4561c4bf0d6a4917735b8fe3"
CARD_SIGNATURE = ("0xb5b5e183d797f5fac525caab44eb95976918694e1a6295ba53e1e5dcb9258f0c15467712cf8b4d364baef9bffbb3"
                  "0969d77d9903c97e48aa6539dfbb793e195d1c")


class Vectors(unittest.TestCase):
    def test_the_confirmation_digest_matches_viem(self):
        c = {"maker": "0x418e14e4d34add3c23d2be1c11e6b02e628ae6dd", "assetAddress": fakes.UETH, "chainId": 999,
             "expiry": 1796976000, "isPut": True, "nonce": 1796633103441, "price": 19320000000000000000,
             "quantity": 500000000000000000, "quoteNonce": 1796633103441516,
             "quoteSignature": "0xf80b0f11d664000c37353a60a12292aaefea6222514533b617cc69dfc6c5824c32799a0946f4e54ad87b"
                               "1245e391c5f3529c8d25222372b191c969cbffe324ff1c",
             "strike": 140000000000, "taker": "0xC1cd9df7902A204A3a51A62cA41672c0fEB282bd", "isTakerBuy": False,
             "usd": fakes.USDC, "collateralAsset": fakes.USDC, "collateralAmount": 700000000, "gasFee": 12345}
        self.assertEqual("0x" + rail.typed_digest(client.confirmation_typed(c)).hex(), CONFIRMATION_DIGEST)

    def test_the_card_digest_and_signature_match_viem(self):
        typed = {"domain": {"name": "Rysk", "version": "1", "chainId": 8453,
                            "verifyingContract": "0x000000000000000000000000000000007279736b"},
                 "types": {"VenueAction": [{"name": "summary", "type": "string"}, {"name": "option", "type": "string"},
                                           {"name": "key", "type": "string"},
                                           {"name": "detailsHash", "type": "bytes32"},
                                           {"name": "deadline", "type": "uint64"}]},
                 "primaryType": "VenueAction",
                 "message": {"summary": "풋 매도: ETH 0.5", "option": "ETH $1,400 put", "key": "rysk:k:1",
                             "detailsHash": "0x" + "ab" * 32, "deadline": "1796634000"}}
        digest = rail.typed_digest(typed)
        self.assertEqual("0x" + digest.hex(), CARD_DIGEST)
        self.assertEqual(rail.sign_digest(fakes.OWNER_KEY, digest), CARD_SIGNATURE)
        self.assertEqual(rail.recover_address(digest, CARD_SIGNATURE), fakes.OWNER)

    def test_the_smart_account_is_the_factorys(self):
        for owner, account in TEST_ACCOUNTS.items():
            self.assertEqual(rail.smart_account(owner), account)
            self.assertEqual(rail.smart_account(owner.lower()), account)
        self.assertEqual(fakes.OWNER, "0x70997970C51812dc3A010C7d01b50e0d17dc79C8")
        self.assertEqual(fakes.TAKER, TEST_ACCOUNTS[fakes.OWNER])

    def test_the_smart_account_is_create2_of_the_factory(self):
        # The same address worked out step by step: CREATE2(factory, salt, keccak(proxy code ++ owner)).
        owner = "0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266"
        salt = rail.keccak256(bytes.fromhex(owner[2:]) + bytes(32) + b"\xff\xff\xff\xff")
        code = bytes.fromhex(rail.SMA_PROXY_PREFIX + owner[2:].lower())
        self.assertEqual(code[10:30].hex(), rail.MAV2_SMA_IMPLEMENTATION[2:].lower())
        raw = rail.keccak256(b"\xff" + bytes.fromhex(rail.MAV2_FACTORY[2:]) + salt + rail.keccak256(code))[-20:]
        self.assertEqual(rail.checksummed("0x" + raw.hex()), TEST_ACCOUNTS[owner])

    def test_the_tag_is_a_skill_action_address(self):
        tag = int(rail.APPROVAL_ADDRESS, 16)
        self.assertTrue(0xFFFF < tag < 2 ** 32)
        self.assertEqual(bytes.fromhex(rail.APPROVAL_ADDRESS[-8:]), b"rysk")

    def test_exact_units(self):
        self.assertEqual(quote.units(18.1, 10 ** 18), 18100000000000000000)
        self.assertEqual(quote.units(0.5, 10 ** 18), 5 * 10 ** 17)
        self.assertEqual(quote.units(56.5, 10 ** 8), 5650000000)
        self.assertEqual(rail.micro(1967598), "1.967598")
        self.assertEqual(rail.micro(700000000), "700")


class Languages(unittest.TestCase):
    @staticmethod
    def fields(text):
        return sorted(f for _, f, _, _ in string.Formatter().parse(text) if f)

    def test_every_language_has_englishs_keys_and_placeholders(self):
        for table in (rysk.SALE, rysk.SUMMARY, rysk.READING):
            for lang in ("ko", "zh"):
                self.assertEqual(set(table[lang]), set(table["en"]), lang)
                for key, text in table["en"].items():
                    self.assertEqual(self.fields(table[lang][key]), self.fields(text), (lang, key))

    def test_every_note_has_englishs_keys_and_placeholders(self):
        for lang in ("ko", "zh"):
            self.assertEqual(set(rail.NOTES[lang]), set(rail.NOTES["en"]), lang)
            for key, text in rail.NOTES["en"].items():
                self.assertEqual(self.fields(rail.NOTES[lang][key]), self.fields(text), (lang, key))

    def test_the_background_runs_notes_in_each_language(self):
        sold = {"op": "open", "instrument": "ETH-11DEC26-1400-P", "filled_size": 0.5, "avg_price": 19.32,
                "net_usd": 9.54, "collateral_usdc": "700"}
        seen = {}
        for code in ("en", "ko-KR", "zh-CN"):
            w = World()
            w.locale = code
            sent = []
            with w.install(), mock.patch.object(rail, "notify", sent.append), \
                    contextlib.redirect_stdout(io.StringIO()):
                seen[code] = rail.outcome_line(sold)
                for exc in (rysk.Anomaly("maybe"), rail.Refused("the quote died"), rail.Unreadable("down"),
                            rysk.PriceExpired(rysk.PRICE_EXPIRED)):
                    def run(args, exc=exc):
                        raise exc
                    rail.await_card(run, mock.Mock(op="x"), rysk.Anomaly, "k")
            seen[code + ":others"] = sent
        self.assertEqual(seen["en"], "Done: sold 0.5 ETH-11DEC26-1400-P on Rysk at $19.32 each; you received $9.54 "
                                     "after Rysk's fee, and 700 USDC is locked until it expires.")
        self.assertIn("매도", seen["ko-KR"])
        self.assertIn("$9.54", seen["ko-KR"])
        self.assertIn("卖出", seen["zh-CN"])
        self.assertIn("중지", seen["ko-KR:others"][0])
        self.assertIn("the quote died", seen["ko-KR:others"][1])
        self.assertIn("请停止", seen["zh-CN:others"][0])
        self.assertIn("Nothing was sold", seen["en:others"][1])
        self.assertEqual(seen["en:others"][3], "The price expired before approval; nothing sold — ask again for a "
                                               "new price.")
        self.assertIn("만료", seen["ko-KR:others"][3])
        self.assertIn("过期", seen["zh-CN:others"][3])

    def test_no_korean_particle_after_a_placeholder(self):
        for text in (list(rysk.SALE["ko"].values()) + list(rysk.SUMMARY["ko"].values())
                     + list(rysk.READING["ko"].values())
                     + list(rail.NOTES["ko"].values())):
            self.assertIsNone(re.search(r"\}(을|를|이|가|은|는)", text), text)

    def test_a_card_in_each_language(self):
        seen = {}
        for code in ("en", "ko-KR", "zh"):
            w = World()
            w.locale = code
            w.allowance[fakes.TAKER.lower()] = 700 * 10 ** 6
            with w.install(), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(rysk.main(["open", "--instrument", "ETH-11DEC26-1400-P", "--size", "0.5",
                                            "--min-premium", "9", "--max-collateral", "700",
                                            "--idempotency-key", "k:" + code]), 0)
            [(_, typed, argv)] = w.cards
            self.assertEqual(typed["primaryType"], "Confirmation")
            seen[code] = (json.loads(argv[argv.index("--reading") + 1]), argv[argv.index("--purpose") + 1])
        self.assertIn("Collateral", seen["en"][0])
        self.assertIn("담보", seen["ko-KR"][0])
        self.assertIn("抵押", seen["zh"][0])
        self.assertIn("풋 매도", seen["ko-KR"][1])
        self.assertIn("卖出", seen["zh"][1])
        self.assertIn("$9.66", seen["ko-KR"][0]["수령액"])
        self.assertIn("$9.66", seen["zh"][0]["您收到"])
        for reading, purpose in seen.values():
            self.assertLessEqual(len(purpose), 140)
            self.assertEqual(len(reading), 8)
            self.assertTrue(all(len(k) <= 40 and 0 < len(v) <= 80 for k, v in reading.items()))

    def test_every_sale_card_row_fits_with_the_longest_real_values(self):
        # Rysk lists strikes from under a cent (PUMP) to six figures (BTC); sizes run to 8 decimals.
        cases = [("BTC", 120000, "0.123456", 12345.67, 1234567.89), ("FARTCOIN", 0.000123, "123456.12345678",
                                                                    99999.99, 999999.99),
                 ("HYPE", 56.5, "12345.123456", 99999.99, 1234567.89)]
        expiry = 1798185600
        for lang in ("en", "ko", "zh"):
            for asset, strike, size, net, collateral in cases:
                intent = {"size": float(size), "size_text": size, "underlying": asset, "strike": strike}
                words = rysk.sale_words(intent, expiry, net, 1234.56, collateral, fakes.TAKER, fakes.NOW + 58,
                                        now=fakes.NOW)
                purpose, reading = rysk.sale_card(lang, words)
                self.assertLessEqual(len(reading), 8)
                for label, value in reading.items():
                    self.assertLessEqual(len(label), 40, (lang, label))
                    self.assertTrue(0 < len(value) <= 80, (lang, value, len(value)))
                    self.assertNotIn("\n", value)
                self.assertLessEqual(len(purpose), 140, (lang, purpose))
                self.assertIn(size, purpose)
                self.assertIn(rail.checksummed(fakes.TAKER), " ".join(reading.values()))
                self.assertIn("48", " ".join(reading.values()), "approve within 58 - 10 s")

    def test_every_row_fits_the_card_with_the_longest_real_values(self):
        # Rysk lists strikes from under a cent (PUMP) to six figures (BTC); sizes run to 8 decimals.
        cases = [("BTC", 120000, "0.123456", 12345.67), ("FARTCOIN", 0.000123, "123456.12345678", 1234.56),
                 ("HYPE", 56.5, "12345.123456", 99999.99)]
        expiry = 1798185600
        for lang in ("en", "ko", "zh"):
            for asset, strike, size, floor in cases:
                intent = {"size": float(size), "size_text": size, "underlying": asset, "strike": strike,
                          "min_premium": floor}
                rows, reading, purpose = rysk.card(lang, intent, {"expiration_timestamp": expiry},
                                                   1234567.89, fakes.TAKER)
                rail.approval_typed(rows, "rysk:%s:%s:%s:1" % (asset, strike, size), "0x" + "ab" * 32, expiry)
                for label, value in reading.items():
                    self.assertLessEqual(len(label), 40, (lang, label))
                    self.assertLessEqual(len(value), 80, (lang, value))
                self.assertLessEqual(len(purpose), 140)
                summary = rows[0][1]
                self.assertIn(size.rstrip("0"), summary)
                self.assertIn(rail.checksummed(fakes.TAKER), " ".join(v for _, v in rows))

    def test_a_strike_under_a_dollar_keeps_its_digits(self):
        self.assertEqual(rysk.account.dollars(0.0045), "$0.0045")
        self.assertEqual(rysk.account.dollars(56.5), "$56.50")
        self.assertEqual(rysk.account.dollars(85000), "$85,000")


class Envelope(unittest.TestCase):
    def test_ok_on_every_answer_and_a_refusal_on_stdout(self):
        self.assertEqual(rail.envelope(0, {"status": "depositing"}, None), {"ok": True, "status": "depositing"})
        out = rail.envelope(2, None, "refused: no")
        self.assertEqual(out, {"ok": False, "error": {"code": "refused", "message": "no"}})
        self.assertEqual(rail.envelope(3, {"tx": "0x1"}, "anomaly: maybe")["error"]["code"], "may_have_acted")

    def test_bevo_run_reads_it(self):
        path = fakes.bevo_py()
        if path is None or not path.exists():
            self.skipTest("set BEVO_PY to the Butler runtime's bevo.py")
        sys.path.insert(0, str(path.parent))
        try:
            spec = importlib.util.spec_from_file_location("bevo_for_test", path)
            bevo = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(bevo)
        except Exception as e:  # noqa: BLE001 - bevo.py needs a duty's environment to load
            self.skipTest("bevo.py does not load here: %s" % e)
        finally:
            sys.path.remove(str(path.parent))
        if not hasattr(bevo, "_result"):
            self.skipTest("this bevo.py predates bevo.run's envelope reading")
        for status in ("depositing", "waiting_funds", "ready"):
            out = rail.envelope(0, {"venue": "rysk", "status": status}, None)
            r = bevo._result(0, json.dumps(out).encode(), b"", timed_out=False, not_started=None)
            self.assertIs(r.ok, True, status)
        waiting = rail.envelope(0, {"venue": "rysk", "waiting_for": "approval", "ready": False}, None)
        self.assertIs(bevo._result(0, json.dumps(waiting).encode(), b"", timed_out=False, not_started=None).ok, True)
        refused = rail.envelope(2, None, "refused: your HyperEVM account holds 1 USDC")
        r = bevo._result(2, json.dumps(refused).encode(), b"refused: your HyperEVM account holds 1 USDC\n",
                         timed_out=False, not_started=None)
        self.assertIs(r.ok, False)
        self.assertIn("HyperEVM account holds", r.message)
        maybe = rail.envelope(3, {"venue": "rysk"}, "anomaly: Rysk did not answer")
        self.assertIs(bevo._result(3, json.dumps(maybe).encode(), b"", timed_out=False, not_started=None).ok, False)


class Serve(unittest.TestCase):
    def test_exit_codes_and_one_json_answer(self):
        w = World()
        with w.install():
            for exc, code in ((rail.Refused("no"), 2), (rail.Unreadable("down"), 1), (rysk.Anomaly("maybe"), 3)):
                def run(args, exc=exc):
                    raise exc
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                    got = rail.serve(run, mock.Mock(idempotency_key=None, op="x"), rysk.Anomaly)
                self.assertEqual(got, code)
                self.assertFalse(json.loads(out.getvalue())["ok"])


class State(unittest.TestCase):
    def test_old_approvals_age_out_but_never_one_executing(self):
        w = World()
        with w.install():
            rail.save_approval({"key": "old", "status": "done", "payload": {}})
            rail.save_approval({"key": "busy", "status": "executing", "payload": {}})
            rail.prune_state(now=fakes.real_time() + rail.STATE_KEEP_SEC + 10)  # file times are real
            self.assertIsNone(rail.load_approval("old"))
            self.assertIsNotNone(rail.load_approval("busy"))


if __name__ == "__main__":
    unittest.main()
