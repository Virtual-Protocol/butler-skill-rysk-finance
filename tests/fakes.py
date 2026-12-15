"""Offline stand-ins for everything the scripts reach: Rysk's socket and HTTP API, HyperEVM's RPC and
Butler's commands (`bevo-read`, `bevo-wallet`, `acp trade`). `World` holds the state they answer from;
`World.install()` patches them in and returns a stack to close.

Rows are shaped as Rysk sent them live on 2026-12-07 (inventory combos, `assets`, `positions`).
"""
import contextlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
from unittest import mock

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.dont_write_bytecode = True
import client  # noqa: E402
import rail  # noqa: E402

OWNER_KEY = 0x59C6995E998F97A5A0044966F0945389DC9E86DAE88C7A8412F4603B6B78690D
OWNER = rail.address_of(OWNER_KEY)
TAKER = rail.smart_account(OWNER)
OTHER_KEY = 0x8B3A350CF5C34C9194CA85829A2DF0EC3153BE0318B5E2D3348E872092EDFFBA
USDC = rail.USDC_HYPEREVM.lower()
USDT0 = "0xb8ce59fc3717ada4c02eadf9682a9e934f625ebb"
UETH = "0xbe6727b535545c67d5caa73dea54865b92cf7907"
WETH = "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"
USOL = "0x068f321fa8fb9f0d135f290ef6a3e2813e1c8a29"
MAKER = "0x418e14e4d34add3c23d2be1c11e6b02e628ae6dd"
NOW = 1796633100
EXPIRY = 1796976000  # 11DEC26 08:00 UTC
EXPIRY2 = 1798185600  # 25DEC26
#: The fixtures are dated (NOW, 11DEC26): every test runs on a clock that starts at NOW and ticks at
#: the real pace, so the code's time.time() and the fixtures agree whatever the date.
real_time = time.time
_STARTED = real_time()


def clock():
    return NOW + (real_time() - _STARTED)


def combo(strike, delta, expiry=EXPIRY, label="11DEC26", index=1502.0):
    return {"expiry": label, "expiration_timestamp": expiry, "timeToExpiryDays": (expiry - NOW) / 86400,
            "strike": strike, "isPut": True, "delta": delta, "bid": 0, "ask": 0, "index": index, "apy": 20,
            "products": [{"asset": UETH, "strikeAsset": USDT0, "collateralAsset": USDT0},
                         {"asset": WETH, "strikeAsset": "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
                          "collateralAsset": "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"},
                         {"asset": UETH, "strikeAsset": USDC, "collateralAsset": USDC}]}


def inventory():
    combos = [combo(1200, -0.06), combo(1300, -0.11), combo(1400, -0.236), combo(1480, -0.42),
              combo(1100, -0.08, EXPIRY2, "25DEC26")]
    return {"ETH": {"combinations": {str(i): c for i, c in enumerate(combos)}},
            "LIT": {"combinations": {}}}


def assets():
    return {"1": [{"underlying": "ETH", "symbol": "WETH", "chainId": 1, "address": WETH, "decimals": 18,
                   "active": True, "price": "1502000000000000000000", "minTradeSize": "1000000000000000000"}],
            "999": [{"underlying": "ETH", "symbol": "UETH", "chainId": 999, "address": UETH, "decimals": 18,
                     "active": True, "price": "1502000000000000000000", "minTradeSize": "500000000000000000"},
                    {"underlying": "SOL", "symbol": "USOL", "chainId": 999, "address": USOL, "decimals": 9,
                     "active": True, "price": "62700000000000000000", "minTradeSize": "0"}]}


def position_row(strike=93, quantity=10, expiry=1793347200, status="SETTLED", collateral_back=930000000, payout=0,
                 address=USOL, premium=2.150882, created=1792997488):
    return {"address": address, "apr": "20.87", "chainId": 999, "createdAt": created, "expiry": expiry,
            "isBuy": True, "isPut": True, "quantity": str(int(quantity * 10 ** 18)), "strike": str(int(strike * 10 ** 18)),
            "price": "215088264710071072", "txHash": "0x" + "16" * 32, "usd": USDC, "collateral": USDC, "fees": "0",
            "status": status, "symbol": "USOL", "premium": str(int(premium * 10 ** 18)),
            "settlementCollateralPayout": str(collateral_back), "payout": str(payout), "payoutAsset": address}


class World:
    def __init__(self):
        self.now = NOW
        self.inv = inventory()
        self.assets = assets()
        self.positions = {}
        #: Each `request` answers the next of these: a dict (fields over the default quote) or an exception.
        self.quotes = []
        self.default_price = 19.32
        self.gas = 0
        #: `confirm`: a hash, or an exception to raise.
        self.confirm_answer = "0x" + "ab" * 32
        self.confirms = []
        self.requests = []
        self.down = None
        self.usdc = {TAKER.lower(): 1000 * 10 ** 6}
        self.allowance = {}
        self.accept_signature = True
        self.expiry_prices = {}
        self.products = [{"active": True, "asset_address": UETH, "chainId": 999, "is_put": True,
                          "underlying_symbol": "ETH", "usd": USDC, "collateral": USDC}]
        # Butler
        self.locale = "en"
        self.signer = {"signerWallet": OWNER, "walletScope": "main", "approval": "auto", "reasonCode": None}
        self.cards = []
        self.smart_account = {"*": "signed"}
        self.account_signs = []
        #: Typed data a running duty's own wallet signed at once, not as the account.
        self.duty_signs = []
        self.commands = []
        self.ledger = {}
        self.signed_cards = set()
        self.owner_key = OWNER_KEY
        self.cash = 500.0
        self.preview = "Swap 25 USDC on Base for USDC on HyperEVM: you receive ~24.95 USDC (min 24.8) in about 1 minute"

    # --- Rysk ---------------------------------------------------------------------------------
    def quote_for(self, params):
        self.requests.append(params)
        nxt = self.quotes.pop(0) if self.quotes else {}
        if isinstance(nxt, Exception):
            raise nxt
        q = {"assetAddress": params["asset"], "chainId": params["chainId"], "expiry": params["expiry"],
             "isPut": True, "isTakerBuy": False, "maker": MAKER, "nonce": "1796633103441516",
             "price": str(int(round(self.default_price * 10 ** 6)) * 10 ** 12), "quantity": params["quantity"],
             "signature": "0x" + "f8" * 65, "strike": params["strike"], "usd": params["usd"],
             "validUntil": int(time.time()) + 58, "collateralAsset": params["collateralAsset"]}
        q.update(nxt)
        return q

    def call(self, method, params=None, timeout=None):
        if self.down:
            raise client.RyskError(self.down)
        if method == "inventory":
            return self.inv
        if method == "assets":
            return self.assets
        if method == "positions":
            return list(self.positions.get(params["address"].lower(), []))
        if method == "request":
            return self.quote_for(params)
        if method == "confirm":
            self.confirms.append(params)
            if isinstance(self.confirm_answer, Exception):
                raise self.confirm_answer
            return self.confirm_answer
        raise AssertionError("unexpected Rysk call %s" % method)

    def http(self, path, body=None):
        if self.down:
            raise client.RyskError(self.down)
        if path == "/gas":
            return {"gasFee": str(self.gas)}
        if path == "/products":
            return self.products
        if path.startswith("/expiry-prices/"):
            return self.expiry_prices
        raise AssertionError("unexpected Rysk path %s" % path)

    # --- HyperEVM -----------------------------------------------------------------------------
    def eth_call(self, to, data):
        word = lambda n: "0x" + "%064x" % n
        if to.lower() == USDC and data.startswith("0x70a08231"):
            return word(self.usdc.get("0x" + data[-40:], 0))
        if to.lower() == USDC and data.startswith("0xdd62ed3e"):
            return word(self.allowance.get("0x" + data[34:74], 0))
        if data.startswith("0x1626ba7e"):
            return "0x1626ba7e" + "0" * 56 if self.accept_signature else "0xffffffff" + "0" * 56
        raise AssertionError("unexpected eth_call %s %s" % (to, data[:10]))

    # --- Butler's commands --------------------------------------------------------------------
    def run(self, argv, **kwargs):
        self.commands.append(list(argv))
        out = self.answer(list(argv))
        if isinstance(out, tuple):
            code, text = out
        else:
            code, text = 0, json.dumps(out)
        return subprocess.CompletedProcess(argv, code, text, "" if code == 0 else text)

    def flag(self, argv, name):
        return argv[argv.index(name) + 1] if name in argv else None

    def answer(self, argv):
        head = argv[:2]
        if head == ["bevo-read", "me"]:
            return {"user": {"agentWalletAddress": OWNER, "smartAccountAddress": TAKER, "locale": self.locale}}
        if head == ["bevo-read", "assets"]:
            return {"cashUsd": self.cash, "spot": {"tokens": []}}
        if head == ["bevo-read", "request"]:
            key = argv[2]
            if key not in self.ledger:
                return 1, json.dumps({"state": "not_found"})
            return self.ledger[key]
        if head == ["bevo-wallet", "signer"]:
            return self.signer
        if head == ["bevo-wallet", "sign-typed-data"]:
            typed = json.loads(self.flag(argv, "--data"))
            key = self.flag(argv, "--idempotency-key")
            if "--smart-account" in argv:
                return self.sign_as_smart_account(typed, key, argv)
            if typed["primaryType"] == "Confirmation":
                raise AssertionError("a Confirmation is signed only as the account")
            if "--sign-by-duty-wallet" in argv and "--auto-execute" in argv:
                self.duty_signs.append(typed)
                return {"status": "signed", "idempotencyKey": key,
                        "signature": rail.sign_digest(self.owner_key, rail.typed_digest(typed))}
            self.ledger[key] = {"approvalStatus": "pending", "approvalId": 7}
            self.cards.append((key, typed, argv))
            return {"status": "manual_signing_required", "approvalId": 7, "idempotencyKey": key}
        if head == ["bevo-wallet", "send-transaction"]:
            key = self.flag(argv, "--idempotency-key")
            self.ledger[key] = {"approvalStatus": "pending", "approvalId": 8}
            return {"status": "manual_signing_required", "approvalId": 8, "idempotencyKey": key}
        if head == ["acp", "trade"]:
            if "--dry-run" in argv:
                return {"summary": self.preview}
            key = self.flag(argv, "--idempotency-key")
            self.ledger[key] = {"approvalStatus": "pending", "approvalId": 9}
            return {"status": "manual_signing_required", "approvalId": 9}
        raise AssertionError("unexpected command %s" % argv)

    #: How the Butler answers a signature as the smart account, per primary type ("*" for any).
    SMART_ACCOUNT_ANSWERS = {
        "signed": None,
        "unknown_flag": (1, {"status": "refused", "ok": False, "code": "VALIDATION_ERROR",
                             "error": "unknown option: --smart-account"}),
        "off": (1, {"status": "refused", "ok": False, "code": "SIGN_TYPE_REFUSED", "httpStatus": 403,
                    "error": "signing as the smart account is not enabled"}),
        "fields": (1, {"status": "refused", "ok": False, "code": "VALIDATION_ERROR", "httpStatus": 400,
                       "error": "Confirmation has 17 fields, at most 12"}),
        "unknown_hands_free": (1, {"status": "refused", "ok": False, "code": "VALIDATION_ERROR",
                                   "error": "unknown option: --hands-free-only"}),
        "smart_account_off": (1, {"status": "refused", "ok": False, "code": "SMART_ACCOUNT_SIGNING_OFF", "httpStatus": 403,
                            "error": "signing as the smart account is not enabled"}),
        "would_ask": (1, {"status": "conflict", "ok": False, "code": "SIGN_WOULD_ASK", "httpStatus": 409,
                          "reasonCode": "signatureAsks", "error": "this would ask the owner first; nothing was filed"}),
        # A runtime whose JSON answer drops reasonCode: only the error text names it.
        "would_ask_no_reason_code": (1, {"status": "conflict", "ok": False, "code": "SIGN_WOULD_ASK", "httpStatus": 409,
                                         "error": "this would ask the owner first (signatureAsks); nothing was filed"}),
        # A server that does not know --hands-free-only files the card anyway.
        "card": (0, {"status": "manual_signing_required", "ok": True, "asked": True, "approvalId": 11}),
        "down": (1, {"status": "refused", "ok": False, "code": "HTTP_503", "httpStatus": 503, "error": "HTTP 503"}),
        "pending_limit": (1, {"status": "refused", "ok": False, "code": "SIGN_PENDING_LIMIT", "httpStatus": 429,
                              "error": "3 signature cards are already waiting"}),
    }

    def sign_as_smart_account(self, typed, key, argv):
        """As the Butler answers: a running duty's own wallet signs at once; a chat files a card (or, with
        --hands-free-only, answers that it would ask)."""
        self.account_signs.append(typed)
        mode = self.smart_account.get(typed["primaryType"], self.smart_account.get("*", "signed"))
        if mode != "signed":
            code, body = self.SMART_ACCOUNT_ANSWERS[mode]
            return code, json.dumps({"idempotencyKey": key, **body})
        if "--sign-by-duty-wallet" not in argv:
            if "--hands-free-only" in argv:
                code, body = self.SMART_ACCOUNT_ANSWERS["would_ask"]
                return code, json.dumps({"idempotencyKey": key, **body})
            self.ledger[key] = {"approvalStatus": "pending", "approvalId": 12}
            self.cards.append((key, typed, argv))
            return {"status": "manual_signing_required", "approvalId": 12, "idempotencyKey": key}
        digest = rail.typed_digest(typed)
        return {"status": "signed", "signature": rail.sign_digest(self.owner_key, digest), "idempotencyKey": key}

    def sign_card(self, key=None, signer_key=None):
        """The owner approves the last card (or `key`'s); a card signed as the account carries the owner's
        signature here, which the fake account's isValidSignature takes."""
        key, typed, _ = next(c for c in reversed(self.cards) if key is None or c[0] == key)
        sig = rail.sign_digest(signer_key or self.owner_key, rail.typed_digest(typed))
        self.ledger[key] = {"approvalStatus": "confirmed", "approvalOutcome": {"signature": sig}}

    def approve_tx(self, key, landed=True):
        self.ledger[key] = {"approvalStatus": "confirmed", "approvalOutcome": {"txHash": "0x" + "cd" * 32}}
        if landed:
            self.allowance[TAKER.lower()] = 10 ** 12

    def install(self, home=None):
        stack = contextlib.ExitStack()
        home = home or stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(mock.patch.object(time, "time", clock))
        stack.enter_context(mock.patch.object(rail, "STATE_DIR", home))
        stack.enter_context(mock.patch.object(client, "_call", self.call))
        stack.enter_context(mock.patch.object(client, "http", self.http))
        stack.enter_context(mock.patch.object(rail, "eth_call", self.eth_call))
        stack.enter_context(mock.patch.object(rail.subprocess, "run", self.run))
        stack.enter_context(mock.patch.object(rail, "WALLET", {"override": None}))
        stack.enter_context(mock.patch.object(rail, "AUTO_EXECUTE", False))
        stack.enter_context(mock.patch.object(client, "_wait_turn", lambda: None))
        stack.enter_context(mock.patch.object(client.time, "sleep", lambda s: None))
        self.home = home
        return stack


def bevo_py():
    """The Butler runtime's own bevo.py, named by $BEVO_PY, or None."""
    named = os.environ.get("BEVO_PY")
    return pathlib.Path(named) if named else None
