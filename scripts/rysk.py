"""The rysk-finance helper: every command the skill runs, for cash-secured puts on Rysk V12 (HyperEVM).

Read-only, keyless (quote.py):
    python3 rysk.py markets                                       every asset, with its USDC puts on HyperEVM
    python3 rysk.py chain --asset ETH [--tenor weekly | --expiry 2026-12-11]
    python3 rysk.py screen --collateral 1000 [--tenor weekly]
    python3 rysk.py minimum --asset ETH [--tenor weekly | --expiry ...] [--strike 1400]
    python3 rysk.py quote --asset ETH --collateral 1000 [--tenor weekly] [--expiry ...] [--strike 1400 | --delta 0.2]
    python3 rysk.py ticker --instrument ETH-11DEC26-1400-P
    python3 rysk.py settlement --instrument ETH-11DEC26-1400-P

The account (public reads: Rysk's positions, the HyperEVM account's USDC):
    python3 rysk.py account [--wallet 0x...]

Money:
    python3 rysk.py deposit --amount 25 --idempotency-key K [--dry-run]     Base USDC to the HyperEVM account: one acp trade card
    python3 rysk.py open --instrument ETH-11DEC26-1400-P --size 0.5 --min-premium 9.17 --max-collateral 700 --idempotency-key K
    python3 rysk.py withdraw (--amount 25 | --all) --idempotency-key K [--dry-run]   back to Base: one acp trade card
    python3 rysk.py ready --collateral 700 --idempotency-key K --wallet 0x... --auto-execute   a duty's setup

A sale is two runs of the same command. The first reads Rysk and the account, files the owner's
approval card for the bounds (the put, its size, the least premium after Rysk's fee, the collateral)
and, when the account has not approved that much USDC to Rysk's margin pool, a second card that does.
A quote lives about a minute, so the card approves bounds, never a quote. The second run, once both
cards are signed, asks Rysk for a fresh quote, checks it against the bounds, has the wallet sign Rysk's
`Confirmation` hands-free and sends it, at most three quotes. A background run does the second the
moment the owner signs (rail.watch).

Exit 0: done, or waiting for the owner (`waiting_for`), JSON on stdout. Exit 1: a read failed,
nothing done. Exit 2: refused, nothing done. Exit 3: it may have sold: stop and read the account.
"""

import argparse
import decimal
import json
import math
import os
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import account  # noqa: E402
import client  # noqa: E402
import quote  # noqa: E402
import rail  # noqa: E402
from client import E8, E18, OutcomeUnknown, RyskError  # noqa: E402
from rail import Refused, Unreadable  # noqa: E402

#: Said when this Butler will not sign as the HyperEVM account (an older Butler, or the feature off).
UNAVAILABLE = ("selling on Rysk isn't available on this Butler yet: Rysk takes the sale from your HyperEVM "
               "account, and this Butler cannot sign Rysk's confirmation as that account (%s). Quotes, the "
               "account, deposits and withdrawals work")
FROM_CHAT = ("selling on Rysk from chat isn't available on this Butler yet: it would ask on a card before "
             "signing Rysk's confirmation as your HyperEVM account (%s), and a Rysk quote dies within a "
             "minute. A duty can sell from its own wallet")
QUOTE_ATTEMPTS = 3
#: A quote with less left than this is asked for again rather than raced.
MIN_QUOTE_SECONDS_LEFT = 10
#: Where a sale came from is kept past its expiry for as long as its settled notice can still be sent.
PLACED_FROM_GRACE_SEC = 4 * 86400
#: A confirm with no answer is looked for in Rysk's positions this long before it is called unknown.
RECONCILE_SEC, RECONCILE_POLL = 30, 2
USDC_UNIT = decimal.Decimal("0.000001")

#: The card's own words, by language: the signed summary (its title). The least premium is a row of
#: its own: a title with it ran past the card's 80 characters on ordinary sales.
SUMMARY = {
    "en": {"sell": "Sell {size} {asset} of the {strike} put expiring {day}",
           "check": "Check that Rysk sales can be signed; no money moves"},
    "ko": {"sell": "풋 매도: {asset} {size}, 행사가 {strike}, 만기 {day}",
           "check": "Rysk 매도 서명 가능 여부 확인, 자금 이동 없음"},
    "zh": {"sell": "卖出 {size} {asset} 看跌期权，行权价 {strike}，{day} 到期",
           "check": "检查能否签署 Rysk 卖出，不涉及资金"},
}
#: Every reading row (label and value) and the purpose line, by language.
READING = {
    "en": {"option": "Option", "option_v": "{asset} {strike} put, settled in {asset} if assigned",
           "size": "Size", "size_v": "{size} {asset}",
           "collateral": "Collateral", "collateral_v": "{collateral} USDC, locked until expiry",
           "floor": "Least premium", "floor_v": "{min} after Rysk's fee, or nothing is sold",
           "expires": "Expires", "expires_v": "{when}",
           "account": "From", "account_v": "your HyperEVM account {account}",
           "assigned": "If assigned", "assigned_v": "you receive {size} {asset} at {strike} each",
           "purpose": "Approve this put sale on Rysk, quoted again when you approve",
           "check_purpose": "Rysk: check that a sale can be signed; no money moves"},
    "ko": {"option": "옵션", "option_v": "{asset} {strike} 풋, 배정 시 {asset} 실물 인도",
           "size": "수량", "size_v": "{size} {asset}",
           "collateral": "담보", "collateral_v": "{collateral} USDC, 만기까지 묶임",
           "floor": "최소 프리미엄", "floor_v": "Rysk 수수료 후 {min}, 미달 시 매도 안 함",
           "expires": "만기", "expires_v": "{when}",
           "account": "출금 계정", "account_v": "내 HyperEVM 계정 {account}",
           "assigned": "배정 시", "assigned_v": "{asset} {size} 수령, 개당 {strike}",
           "purpose": "Rysk 풋 매도 승인, 승인 시 다시 호가 확인",
           "check_purpose": "Rysk: 매도 서명 가능 여부 확인"},
    "zh": {"option": "期权", "option_v": "{asset} {strike} 看跌期权，被行权时以 {asset} 实物交割",
           "size": "数量", "size_v": "{size} {asset}",
           "collateral": "抵押", "collateral_v": "{collateral} USDC，锁定至到期",
           "floor": "最低权利金", "floor_v": "扣除 Rysk 费用后 {min}，否则不卖出",
           "expires": "到期", "expires_v": "{when}",
           "account": "账户", "account_v": "您的 HyperEVM 账户 {account}",
           "assigned": "被行权时", "assigned_v": "以每个 {strike} 收到 {size} {asset}",
           "purpose": "批准在 Rysk 卖出此看跌期权，批准时重新报价",
           "check_purpose": "Rysk：检查能否签署卖出"},
}
#: The signed rows' labels (their field names), in order; their values are the owner's language.
ROWS = (("Option", "option_v"), ("Size", "size_v"), ("Collateral", "collateral_v"), ("Least premium", "floor_v"),
        ("Expires", "expires_v"), ("From", "account_v"), ("If assigned", "assigned_v"))


class NotFilled(Refused):
    """Nothing was sold."""


class SellingUnavailable(Refused):
    """This Butler cannot sign as the HyperEVM account: nothing was filed, or nothing was sold."""


class Anomaly(RuntimeError):
    """It may have sold, or sold outside what was approved: never run again, read the account."""

    def __init__(self, message, out=None):
        super().__init__(message)
        self.out = out


def say(table, lang, name, **values):
    """One string from a table in the owner's language, English when that language lacks it."""
    text = (table.get(lang) or {}).get(name) or table["en"][name]
    return text.format(**values)


def card(lang, intent, combo, collateral_usd, taker):
    """(rows, reading, purpose) for a sale's card, every word from the tables above."""
    v = {"size": intent["size_text"], "asset": intent["underlying"],
         "strike": account.dollars(intent["strike"]), "day": quote.day(combo["expiration_timestamp"]),
         "min": account.money(intent["min_premium"]), "collateral": format(collateral_usd, ",.2f"),
         "when": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(combo["expiration_timestamp"])),
         "account": taker}
    rows = [("Action", say(SUMMARY, lang, "sell", **v))]
    rows += [(label, say(READING, lang, key, **v)) for label, key in ROWS]
    keys = ("option", "size", "collateral", "floor", "expires", "account", "assigned")
    reading = {say(READING, lang, k): say(READING, lang, k + "_v", **v) for k in keys}
    return rows, reading, say(READING, lang, "purpose")


def decimal_of(text, what, places):
    try:
        d = decimal.Decimal(str(text))
    except decimal.InvalidOperation:
        raise Refused("%s must be a number" % what)
    if not d.is_finite() or d <= 0 or d != d.quantize(decimal.Decimal(1).scaleb(-places)):
        raise Refused("%s must be a positive number with at most %d decimals" % (what, places))
    return d


def sale_intent(args):
    parts = quote.parse_instrument(args.instrument)
    if not parts or parts["type"] != "P":
        raise Refused("--instrument must name a Rysk put, like ETH-11DEC26-1400-P; Rysk sells puts only here")
    size = decimal_of(args.size, "--size", 8)
    if args.min_premium is None or not args.min_premium > 0:
        raise Refused("--min-premium is the least the owner takes after Rysk's fee, above 0")
    return {"instrument": "%s-%s-%s-P" % (parts["underlying"], parts["label"], quote.plain(parts["strike"])),
            "underlying": parts["underlying"], "label": parts["label"], "strike": parts["strike"],
            "size": float(size), "size_text": format(size.normalize(), "f"),
            "min_premium": round(float(args.min_premium), 2), "max_collateral": round(float(args.max_collateral), 2),
            "waive": sorted(args.waive or ())}


ASKS_FIRST = ("your Butler would ask on a card before signing Rysk's confirmation (%s), and a Rysk quote dies "
              "within a minute, so the sale could never go through")


def check_signing(key, wallet, taker):
    """Before any card: the Butler signs a check as the HyperEVM account, hands-free, or the sale stops
    here with nothing filed. The check is typed data under this skill's own placeholder contract, so it
    approves nothing anywhere."""
    try:
        view = rail.signer_view()
    except Unreadable:
        view = {}
    # The owner's own setting: every signature waits for a card, which no Rysk quote outlives.
    if view.get("reasonCode") == "butlerSendsAsk":
        raise Refused((ASKS_FIRST % "butlerSendsAsk") + "; nothing was filed")
    typed = rail.signing_check_typed(say(SUMMARY, rail.locale(), "check"), taker,
                                     "%s:signcheck:%s" % (key, os.urandom(4).hex()))
    result, why = rail.sign_as_smart_account(typed, typed["message"]["key"], say(READING, rail.locale(), "check_purpose"))
    if result == "signed":
        rail.note_signing(wallet, True)
        return
    if result == "would_ask":
        rail.note_signing(wallet, False, FROM_CHAT % why)
        raise SellingUnavailable((FROM_CHAT % why) + "; nothing was filed")
    rail.note_signing(wallet, False, UNAVAILABLE % why)
    if result == "card":
        raise SellingUnavailable((ASKS_FIRST % why) + "; if a card titled \"Rysk asks: %s\" appeared, reject "
                                 "it. Nothing was filed for the sale" % typed["message"]["summary"])
    raise SellingUnavailable((UNAVAILABLE % why) + "; nothing was filed")


def file_allowance(key, taker, amount):
    """The card that lets Rysk's margin pool draw `amount` of USDC from the HyperEVM account (a sponsored
    send from it); a duty's own wallet sends it at once."""
    return rail.run_json(["bevo-wallet", "send-transaction", "--chain-id", str(rail.HYPEREVM),
                          "--to", rail.USDC_HYPEREVM, "--data", rail.approve_data(client.MARGIN_POOL, amount),
                          "--idempotency-key", key] + rail.wallet_flag()
                         + (["--auto-execute"] if rail.AUTO_EXECUTE else []) + ["--json"],
                         "bevo-wallet send-transaction")


def plan_sale(args, intent, wallet, taker):
    """Run 1: everything checked, then the allowance card when one is needed, then the approval card."""
    inv, assets = quote.market()
    parts, combo, product = quote.find(inv, assets, intent["instrument"])
    if abs(combo.get("delta") or 0) > quote.MAX_PUT_DELTA and "exercise" not in intent["waive"]:
        raise Refused("%s is close enough to the money that it would probably be exercised (delta %.2f, the "
                      "safeguard is %.2f); quote it with --waive exercise only on the owner's yes, and pass "
                      "--waive exercise here; nothing was filed"
                      % (intent["instrument"], abs(combo["delta"]), quote.MAX_PUT_DELTA))
    quantity = int(decimal.Decimal(intent["size_text"]) * E18)
    strike_e8 = int(decimal.Decimal(quote.plain(intent["strike"])) * E8)
    collateral = strike_e8 * quantity // 10 ** 20
    if collateral / 1e6 > intent["max_collateral"] + 1e-9:
        raise Refused("%s of %s locks %s USDC, over --max-collateral %s; nothing was filed" % (
            intent["size_text"], intent["instrument"], rail.micro(collateral), intent["max_collateral"]))
    balance, allowance = rail.parallel(lambda: rail.usdc_balance(taker),
                                       lambda: rail.usdc_allowance(taker, client.MARGIN_POOL))
    if balance < collateral:
        raise Refused("your HyperEVM account holds %s USDC, under the %s this put locks; deposit at least %s first "
                      "(never under $%d); nothing was filed" % (
                          rail.micro(balance), rail.micro(collateral),
                          max(rail.MIN_MOVE_USD, math.ceil((collateral - balance) / 1e4) / 100), rail.MIN_MOVE_USD))
    check_signing(args.idempotency_key, wallet, taker)
    payload = {"intent": intent, "wallet": wallet, "taker": taker, "expiry_ts": combo["expiration_timestamp"],
               "strike_e8": str(strike_e8), "quantity": str(quantity), "collateral": str(collateral),
               "product": {k: product[k] for k in ("asset", "strikeAsset", "collateralAsset")},
               "allow_key": None}
    if allowance < collateral:
        payload["allow_key"] = "%s:allow" % args.idempotency_key
        file_allowance(payload["allow_key"], taker, collateral)
    rows, reading, purpose = card(rail.locale(), intent, combo, collateral / 1e6, taker)
    return rows, reading, purpose, payload


def mismatch(q, p):
    """Why a fresh quote is not the approved put, or None when it is."""
    product = p["product"]
    if int(q.get("chainId") or 0) != rail.HYPEREVM:
        return "quoted on chain %s" % q.get("chainId")
    if q.get("isPut") is not True or q.get("isTakerBuy") not in (False, None):
        return "quoted a different option"
    if int(q.get("strike") or 0) != int(p["strike_e8"]):
        return "quoted a different strike"
    if int(q.get("expiry") or 0) != int(p["expiry_ts"]):
        return "quoted a different expiry"
    if int(q.get("quantity") or 0) != int(p["quantity"]):
        return "quoted a different size"
    if (str(q.get("collateralAsset") or "").lower() != product["collateralAsset"].lower()
            or str(q.get("usd") or "").lower() != product["strikeAsset"].lower()):
        return "quoted different collateral"
    if str(q.get("assetAddress") or "").lower() != product["asset"].lower():
        return "quoted a different asset"
    return None


def sign_confirmation(typed, key, wallet):
    """The wallet's signature of Rysk's Confirmation as its HyperEVM account, hands-free."""
    result, why = rail.sign_as_smart_account(typed, key, "Rysk: confirm the put sale you approved")
    if result == "signed":
        return why
    if result == "would_ask":
        rail.note_signing(wallet, False, FROM_CHAT % why)
        raise SellingUnavailable((FROM_CHAT % why) + ". Nothing was filed and nothing was sold")
    if result == "card":
        raise NotFilled("your Butler did not sign Rysk's confirmation at once (%s); reject that card: the quote "
                        "has died. Nothing was sold" % why)
    rail.note_signing(wallet, False, UNAVAILABLE % why)
    raise SellingUnavailable((UNAVAILABLE % why) + ". Nothing was sold")


def reconcile(p, since):
    """A confirm that got no answer: look for the sale in Rysk's list before saying anything."""
    deadline = time.time() + RECONCILE_SEC
    while time.time() < deadline:
        try:
            rows = client.positions(p["taker"])
        except RyskError:
            rows = []
        for r in rows:
            if (r.get("isPut") and int(r.get("expiry") or 0) == int(p["expiry_ts"])
                    and int(r.get("quantity") or 0) == int(p["quantity"])
                    and int(r.get("strike") or 0) == int(p["strike_e8"]) * 10 ** 10
                    and int(r.get("createdAt") or 0) >= since - 5):
                return r
        time.sleep(RECONCILE_POLL)
    return None


def execute_sale(key, state):
    """Run 2, after the owner's approval verified: a fresh quote inside the bounds, signed and confirmed."""
    p = state["payload"]
    intent = p["intent"]
    none = "Nothing was sold and no collateral is locked."
    if p.get("allow_key"):
        result, why = rail.tx_result(p["allow_key"])
        if result == "refused":
            raise rail.Unsigned("the card letting Rysk draw the collateral was not approved (%s). %s" % (why, none))
        if result == "waiting":
            if time.time() >= state["expires_sec"]:
                raise rail.Unsigned("the card letting Rysk draw the collateral expired unapproved. %s" % none)
            return {**rail.approval_waiting(state), "waiting_for": "allowance"}
    inv, assets = quote.market()
    parts, combo, product = quote.find(inv, assets, intent["instrument"])
    if combo["expiration_timestamp"] != p["expiry_ts"]:
        raise NotFilled("Rysk now expires %s at %s, not the time the card showed. %s" % (
            intent["instrument"], time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(combo["expiration_timestamp"])),
            none))
    if abs(combo.get("delta") or 0) > quote.MAX_PUT_DELTA and "exercise" not in intent["waive"]:
        raise NotFilled("%s has moved close enough to the money that it would probably be exercised (delta %.2f, "
                        "the safeguard is %.2f). %s" % (intent["instrument"], abs(combo["delta"]),
                                                        quote.MAX_PUT_DELTA, none))
    collateral = int(p["collateral"])
    balance, allowance = rail.parallel(lambda: rail.usdc_balance(p["taker"]),
                                       lambda: rail.usdc_allowance(p["taker"], client.MARGIN_POOL))
    if allowance < collateral:
        if p.get("allow_key") and time.time() < state["expires_sec"]:
            return {**rail.approval_waiting(state), "waiting_for": "allowance"}
        raise NotFilled("your HyperEVM account lets Rysk draw only %s USDC, under the %s this put locks. %s" % (
            rail.micro(allowance), rail.micro(collateral), none))
    if balance < collateral:
        raise NotFilled("your HyperEVM account now holds %s USDC, under the %s this put locks. %s" % (
            rail.micro(balance), rail.micro(collateral), none))
    reasons = []
    for attempt in range(1, QUOTE_ATTEMPTS + 1):
        if time.time() >= state["expires_sec"]:
            reasons.append("the approval expired")
            break
        try:
            q = quote.ask(intent["underlying"], combo, p["product"], intent["size"], taker=p["taker"])
        except RyskError as exc:
            reasons.append("no quote (%s)" % exc)
            continue
        off = mismatch(q, p)
        if off:
            reasons.append("the maker %s" % off)
            continue
        if int(q.get("validUntil") or 0) - int(time.time()) < MIN_QUOTE_SECONDS_LEFT:
            reasons.append("the quote was about to expire")
            continue
        c = {"maker": q["maker"], "assetAddress": q["assetAddress"], "chainId": rail.HYPEREVM,
             "expiry": int(q["expiry"]), "isPut": True, "nonce": int(time.time() * 1000), "price": int(q["price"]),
             "quantity": int(p["quantity"]), "quoteNonce": int(q["nonce"]), "quoteSignature": q["signature"],
             "strike": int(p["strike_e8"]), "taker": p["taker"], "isTakerBuy": False, "usd": q["usd"],
             "collateralAsset": q["collateralAsset"], "collateralAmount": collateral, "gasFee": 0}
        c["gasFee"] = client.gas_fee(client.confirmation_body(c, int(q["validUntil"]), ""))
        gross = int(q["price"]) * int(p["quantity"]) // 10 ** 30
        net = gross - c["gasFee"]
        if net / 1e6 + 1e-9 < intent["min_premium"]:
            reasons.append("the best quote paid %s after Rysk's fee, under the approved %s" % (
                account.money(net / 1e6), account.money(intent["min_premium"])))
            continue
        typed = client.confirmation_typed(c)
        digest = rail.typed_digest(typed)
        signature = sign_confirmation(typed, "%s:confirm:%d" % (key, c["nonce"]), p["wallet"])
        if not rail.accepts_signature(p["taker"], digest, signature):
            raise NotFilled("your HyperEVM account did not accept the signature, so nothing was sent to Rysk. %s"
                            % none)
        rail.mark_approval(state, "executing", attempt=attempt)
        started = int(time.time())
        try:
            tx = client.confirm(client.confirmation_body(c, int(q["validUntil"]), signature))
        except OutcomeUnknown as exc:
            row = reconcile(p, started)
            if not row:
                raise Anomaly("Rysk did not answer the confirmation (%s) and the sale has not shown up yet; it may "
                              "still fill. Read the account before anything else; it is never sent again." % exc)
            tx = row.get("txHash")
        except RyskError as exc:
            reasons.append("Rysk refused it (%s)" % exc)
            rail.mark_approval(state, "approved")
            continue
        size = int(p["quantity"]) / E18
        out = {"venue": "rysk", "op": "open", "instrument": intent["instrument"], "route": "rfq",
               "filled_size": size, "avg_price": round(int(q["price"]) / E18, 6),
               "premium_usd": round(gross / 1e6, 2), "fee_usd": round(c["gasFee"] / 1e6, 2),
               "venue_fee_usd": round(c["gasFee"] / 1e6, 2), "platform_fee_usd": 0.0,
               "net_usd": round(net / 1e6, 2), "collateral_usdc": rail.micro(collateral),
               "expiry_utc": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(p["expiry_ts"])),
               "tx": tx, "maker": q["maker"], "account": p["taker"],
               "approved": ["%s: %s" % (label, value) for label, value in state["rows"]]}
        rail.remember_placed_from(p["wallet"], intent["instrument"], int(p["expiry_ts"]) + PLACED_FROM_GRACE_SEC)
        rail.mark_approval(state, "done", outcome=out)
        rail.watch_balance(p["wallet"], expiries=[p["expiry_ts"]])
        return out
    raise NotFilled("no Rysk quote met the approved terms in %d tries: %s. %s" % (
        QUOTE_ATTEMPTS, "; ".join(reasons) or "none came", none))


def sell(args):
    intent = sale_intent(args)
    key = args.idempotency_key
    wallet = rail.wallet_of_owner()
    taker = rail.smart_account(wallet)
    state = rail.load_approval(key)
    if state and state.get("payload", {}).get("intent") != intent:
        raise Refused("--idempotency-key %s was used for another sale; use a new key" % key)
    if state is None:
        rows, reading, purpose, payload = plan_sale(args, intent, wallet, taker)
    else:
        rows = reading = payload = None
        purpose = ""
    status, value = rail.approve(rows, key, wallet, payload, purpose=purpose, reading=reading)
    if status == "waiting":
        return {"venue": "rysk", **value}
    if status == "done":
        return {**value["outcome"], "already_done": True}
    if status == "executing":
        raise Anomaly("this approved sale was already sent to Rysk once and its outcome was not recorded; it is "
                      "never sent twice. Read the account.")
    try:
        return execute_sale(key, value)
    except Refused as exc:
        rail.end_approval(key, exc, unsigned=isinstance(exc, rail.Unsigned))
        raise


# --- moving USDC between Base and the HyperEVM account -------------------------------------------

def deposit(args):
    amount = decimal_of(args.amount, "--amount", 2)
    if amount < rail.MIN_MOVE_USD:
        raise Refused("the bridge to HyperEVM moves no less than $%d; nothing was filed" % rail.MIN_MOVE_USD)
    wallet = rail.wallet_of_owner()
    taker = rail.smart_account(wallet)
    text = format(amount.normalize(), "f")
    argv = rail.trade_argv(text, rail.BASE, rail.HYPEREVM, args.idempotency_key)
    held = rail.usdc_balance(taker)
    if not rail.WALLET["override"]:
        cash = rail.wallet_stablecoins()
        if cash < float(amount) + rail.GATHER_HEADROOM_USD:
            raise Refused("your wallet holds $%.2f of stablecoins off HyperEVM, under the $%.2f this needs ($%.2f "
                          "margin for gathering it); nothing was filed"
                          % (cash, float(amount) + rail.GATHER_HEADROOM_USD, rail.GATHER_HEADROOM_USD))
    summary, lands = rail.preview(argv)
    out = {"venue": "rysk", "amount_usd": float(amount), "to": taker, "chain_out": rail.HYPEREVM,
           "holds_usdc": rail.micro(held), "lands_at_least_usd": None if lands is None else round(lands, 2),
           "preview": summary, "filed": not args.dry_run,
           "card_line": "The card moves $%s of your stablecoins as USDC to your own HyperEVM account %s, which "
                        "Rysk sells from; it lands within minutes, and nothing is set aside for Rysk until a sale "
                        "locks it." % (text, taker)}
    if not args.dry_run:
        out["trade"] = rail.file_trade(argv)
        rail.watch_balance(wallet, deposit=True, usdc=held / 10 ** rail.USDC_DECIMALS, deposit_key=args.idempotency_key)
    return out


def withdraw(args):
    wallet = rail.wallet_of_owner()
    taker = rail.smart_account(wallet)
    held = rail.usdc_balance(taker)
    if args.all:
        amount = held
    else:
        amount = int(decimal_of(args.amount, "--amount", 6) / USDC_UNIT)
        if amount > held:
            raise Refused("your HyperEVM account holds %s USDC, under %s; nothing was filed"
                          % (rail.micro(held), rail.micro(amount)))
    if amount < rail.MIN_MOVE_USD * 10 ** rail.USDC_DECIMALS:
        raise Refused("your HyperEVM account holds %s USDC free; the bridge to Base moves no less than $%d, so it "
                      "stays there; nothing was filed" % (rail.micro(held if args.all else amount),
                                                          rail.MIN_MOVE_USD))
    text = rail.micro(amount)
    argv = rail.trade_argv(text, rail.HYPEREVM, rail.BASE, args.idempotency_key)
    summary, lands = rail.preview(argv)
    out = {"venue": "rysk", "withdraw_usdc": text, "all": bool(args.all), "from": taker, "chain_out": rail.BASE,
           "lands_at_least_usd": None if lands is None else round(lands, 2), "preview": summary,
           "filed": not args.dry_run,
           "card_line": "The card moves %s USDC from your HyperEVM account back to your wallet on Base, within "
                        "minutes. Puts Rysk has not settled keep their collateral until expiry." % text}
    if not args.dry_run:
        out["trade"] = rail.file_trade(argv)
    return out


def ready(args):
    """A duty's setup, resumable: `ready` once the account holds `--collateral` USDC on HyperEVM, else one
    deposit (the wallet's own USDC bridged to its own account) and `depositing` until it lands, or
    `waiting_funds` while the wallet has nothing to move."""
    need = int(decimal_of(args.collateral, "--collateral", 6) / USDC_UNIT)
    wallet = rail.wallet_of_owner()
    taker = rail.smart_account(wallet)
    held = rail.usdc_balance(taker)
    base = {"venue": "rysk", "wallet": wallet, "account": taker, "holds_usdc": rail.micro(held),
            "needs_usdc": rail.micro(need)}
    if held >= need:
        return {**base, "status": "ready"}
    dep_key = "%s:deposit:%s" % (args.idempotency_key, wallet[2:10].lower())
    state = rail.load_approval(dep_key)
    if state:
        read = rail.read_request(dep_key, "trade")
        if read.get("approvalStatus") in ("rejected", "expired", "failed") or read.get("state") in ("failed",):
            raise Refused("the deposit for this setup ended %s (%s); a new setup is a new key" % (
                read.get("approvalStatus") or read.get("state"), read.get("approvalFailureReason") or "no reason"))
        return {**base, "status": "depositing", "deposit_key": dep_key}
    shortfall = need - held
    amount = max(rail.MIN_MOVE_USD * 100, math.ceil(shortfall / 1e4)) / 100
    argv = rail.trade_argv(("%.2f" % amount).rstrip("0").rstrip("."), rail.BASE, rail.HYPEREVM, dep_key)
    try:
        rail.preview(argv)
    except Refused as exc:
        return {**base, "status": "waiting_funds", "reason": str(exc)}
    trade = rail.file_trade(argv)
    rail.watch_balance(wallet, deposit=True, usdc=held / 10 ** rail.USDC_DECIMALS, deposit_key=dep_key)
    rail.save_approval({"key": dep_key, "status": "filed", "payload": {"amount": amount}, "rows": [],
                        "expires_sec": int(time.time()) + 3600, "trade": trade})
    return {**base, "status": "depositing", "deposit_key": dep_key, "deposit_usd": amount}


def account_cmd(args):
    wallet = rail.wallet_of_owner()
    view = account.read_account(wallet)
    rail.note_expiries(wallet, view)
    note = rail.signing_note(wallet)
    # Known only once a sale has asked the Butler to sign: None until then, and a sale always asks again.
    available = None if note is None else note["ok"]
    return {"venue": "rysk", "name": "Rysk", "site": "https://app.rysk.finance", "wallet": wallet,
            "selling": {"available": available, "why": None if available is not False else note.get("why")},
            "account": view, "lines": account.lines(view)}


def watch_balance(argv):
    """The background run that follows a deposit and each put's settlement (rail.watch_balance)."""
    wallet = rail.checksummed(argv[argv.index("--wallet") + 1])
    rail.balance_watch_loop(wallet, lambda: account.read_account(wallet))
    return 0


OTHER_WALLET_REFUSAL = (
    "--wallet acts for another Butler wallet only inside that wallet's own duty (--auto-execute). In a chat "
    "every card is signed by the owner's main wallet, so nothing was filed: reading it is `account --wallet "
    "<address>`; a duty's wallet holds Rysk money only in puts, which settle back into that wallet at expiry "
    "(references/account.md)")

READS = ("markets", "chain", "screen", "minimum", "quote", "ticker", "settlement")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["watch-balance"]:
        return watch_balance(argv)
    if argv and argv[0] in READS:
        return quote.main(argv)
    parser = argparse.ArgumentParser(prog="rysk.py", description=__doc__.split("\n")[0],
                                     epilog="Also: %s (read-only)." % ", ".join(READS))
    sub = parser.add_subparsers(dest="op", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--wallet", help="a Butler wallet of the owner's other than the main one (a duty's own)")
    common.add_argument("--auto-execute", action="store_true", help="sign hands-free (a duty's own wallet)")
    sub.add_parser("account", parents=[common], help="the HyperEVM account: USDC, puts, settlements")
    p = sub.add_parser("deposit", parents=[common], help="USDC from Base to the HyperEVM account: one acp trade")
    p.add_argument("--amount", required=True)
    p.add_argument("--idempotency-key", required=True)
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("open", aliases=["sell"], parents=[common], help="sell a cash-secured put")
    p.add_argument("--instrument", required=True)
    p.add_argument("--size", required=True)
    p.add_argument("--min-premium", type=float, required=True)
    p.add_argument("--max-collateral", type=float, required=True)
    p.add_argument("--waive", type=quote._waive, default=())
    p.add_argument("--idempotency-key", required=True)
    p = sub.add_parser("withdraw", parents=[common], help="USDC from the HyperEVM account back to Base")
    how = p.add_mutually_exclusive_group(required=True)
    how.add_argument("--amount")
    how.add_argument("--all", action="store_true")
    p.add_argument("--idempotency-key", required=True)
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("ready", parents=[common], help="a duty's setup: the collateral on HyperEVM")
    p.add_argument("--collateral", required=True)
    p.add_argument("--idempotency-key", required=True)
    args = parser.parse_args(argv)
    args.op = "open" if args.op == "sell" else args.op
    rail.AUTO_EXECUTE = args.auto_execute
    if args.wallet:
        if not rail.ADDRESS.match(args.wallet):
            print(json.dumps({"ok": False, "error": {"code": "refused", "message": "--wallet must be a 0x address"}}))
            print("refused: --wallet must be a 0x address", file=sys.stderr)
            return 2
        # In a chat every card is the owner's main wallet's: a deposit into another wallet's account would
        # leave the main wallet's money where no chat card can take it out, and a sale could never be
        # signed. Only that wallet's own duty acts for it.
        if args.op != "account" and not args.auto_execute:
            print(json.dumps(rail.envelope(2, None, "refused: " + OTHER_WALLET_REFUSAL), indent=2))
            print("refused: " + OTHER_WALLET_REFUSAL, file=sys.stderr)
            return 2
        rail.WALLET["override"] = args.wallet
    run = {"account": account_cmd, "deposit": deposit, "open": sell, "withdraw": withdraw, "ready": ready}[args.op]
    return rail.serve(run, args, Anomaly)


if __name__ == "__main__":
    sys.exit(main())
