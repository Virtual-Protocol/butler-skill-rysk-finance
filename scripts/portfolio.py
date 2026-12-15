#!/usr/bin/env python3
"""What one wallet holds with Rysk, as Butler's `portfolio/v1`. Read-only and keyless: it never signs,
never reads the vault and writes nothing.

    portfolio.py [--walletid <id>] --address 0x...

Rysk's taker is the wallet's HyperEVM smart account, worked out from the address alone, and every
option it has sold is public in Rysk's list. `valueUsd` is what sits with Rysk: each put Rysk has not
settled, as the outcome it would settle to (the settlement price once an expired one has it, Rysk's
spot before). The account's free USDC is left out on purpose: it is the wallet's own HyperEVM balance,
which Butler's wallet view already counts. A wallet that never sold on Rysk is `not_used`.

A done report also carries `notices`, the events the owner should hear of (a put expiring within a
day, one Rysk settled, from Rysk's own record of what came back; each with `placedFrom` when the skill
recorded where it was sold from), and `awakeUntil`, seven hours past the latest expiry held.

With `BEVO_NOTICE_PREVIEW=1` in the environment (a staging chat sync only) the notices are a
preview: a heads-up for every unexpired put held, and every key prefixed `preview:`.
"""
import datetime
import json
import os
import re
import sys
import time

# A `__pycache__` beside the scripts would read as a changed install, which the sync refuses to run.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import account  # noqa: E402
import client  # noqa: E402
import rail  # noqa: E402

LIMIT = 50
BOUND = 1e15
MAX_NOTICES = 10
HEADS_UP_SECONDS = 24 * 3600
SETTLED_SPAN_SECONDS = 72 * 3600
AWAKE_SLACK_SECONDS = 7 * 3600
SEPARATOR = " · "
PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
FIGURE = re.compile(r"[0-9$\u20ac\u00a3\u00a5%]")

WORDS = {
    "en": {
        "heads_up_above": "{option}: {asset} is at ${spot}, above your ${strike}: if it ends there your {collateral} USDC comes back and you keep the premium · It expires in about {hours} hours.",
        "heads_up_under": "{option}: {asset} is at ${spot}, under your ${strike}: if it ends there Rysk delivers {size} {asset} to you at ${strike} each, which you agreed to buy · It expires in about {hours} hours.",
        "settled_assigned": "{option}: Rysk settled it below the strike · It delivered {received} to your HyperEVM account · It is yours to keep; I will only sell it if you ask.",
        "settled_kept": "{option}: it expired above the strike · Rysk paid back {received} to your HyperEVM account · You kept the premium.",
    },
    "ko": {
        "heads_up_above": "{option}: {asset} 가격 ${spot}, 행사가 ${strike}보다 높아요. 이대로 끝나면 담보 {collateral} USDC가 돌아오고 프리미엄도 그대로 가져가요 · 약 {hours}시간 뒤 만기돼요.",
        "heads_up_under": "{option}: {asset} 가격 ${spot}, 행사가 ${strike}보다 낮아요. 이대로 끝나면 사기로 한 {size} {asset} 물량을 Rysk가 개당 ${strike}에 전달해요 · 약 {hours}시간 뒤 만기돼요.",
        "settled_assigned": "{option}: Rysk가 행사가 아래에서 결제했어요 · HyperEVM 계정으로 전달된 자산: {received} · 그대로 보유하시면 되고, 요청하실 때만 팔게요.",
        "settled_kept": "{option}: 행사가 위에서 만기됐어요 · Rysk가 HyperEVM 계정으로 돌려준 금액: {received} · 프리미엄은 그대로 가져가요.",
    },
    "zh": {
        "heads_up_above": "{option}：{asset} 现价 ${spot}，高于你的行权价 ${strike}：若在此到期，你的 {collateral} USDC 将退回，权利金也归你 · 约 {hours} 小时后到期。",
        "heads_up_under": "{option}：{asset} 现价 ${spot}，低于你的行权价 ${strike}：若在此到期，Rysk 将按每个 ${strike} 向你交付 {size} {asset}，这是你同意买入的 · 约 {hours} 小时后到期。",
        "settled_assigned": "{option}：Rysk 已在行权价下方结算 · 已向你的 HyperEVM 账户交付 {received} · 这些资产归你所有；只有你要求时我才会卖出。",
        "settled_kept": "{option}：已在行权价上方到期 · Rysk 已向你的 HyperEVM 账户退回 {received} · 你保留了权利金。",
    },
}

PUSH = {
    "expiring": {"en": "Your {asset} option on Rysk expires within a day",
                 "ko": "Rysk의 {asset} 옵션이 하루 안에 만기돼요",
                 "zh": "你在 Rysk 的 {asset} 期权将在一天内到期"},
    "settled": {"en": "Your {asset} option on Rysk has settled",
                "ko": "Rysk의 {asset} 옵션이 결제됐어요",
                "zh": "你在 Rysk 的 {asset} 期权已结算"},
}


class Failure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _num(value, low=-BOUND):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if low <= n <= BOUND and n == n else None


def _iso(sec):
    return datetime.datetime.fromtimestamp(sec, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _position(p):
    size = abs(p["size"])
    outcome = None
    if p["spotUsd"]:
        outcome = round(size * min(p["strike"], p["spotUsd"]), 2)
    details = [("Strike", account.dollars(p["strike"])), ("Expires", account.day(p["expirySec"])),
               ("Kind", "put" if p["type"] == "P" else "call"), ("Received", account.money(p["costUsd"])),
               ("APR", "%s%%" % format(p["aprPct"], ".2f") if p.get("aprPct") is not None else None),
               ("Collateral", account.money(p["collateralUsd"]) if p["collateralUsd"] is not None else None),
               ("Settles", "physically: the asset if it ends below the strike")]
    return {"id": str(p["instrument"])[:120], "market": str(p["instrument"])[:120], "outcome": None,
            "side": "short", "size": size, "unit": str(p["underlying"])[:20],
            "entryPrice": _num(p["entryPricePerUnitUsd"], 0), "markPrice": _num(p["spotUsd"], 0),
            "valueUsd": _num(outcome), "pnlUsd": None,
            "details": [{"label": k, "value": str(v)[:120]} for k, v in details if v not in (None, "")]}


def to_portfolio(wallet, view, as_of=None):
    worth = view.get("worthUsd")
    if worth is None:
        worth = sum(p["collateralUsd"] or 0 for p in view["positions"])
    return {"wallet": wallet, "asOf": as_of or _iso(time.time()), "currency": "USD",
            "valueUsd": max(round(float(worth), 2), 0.0), "availableUsd": None,
            "positions": [_position(p) for p in view["positions"]][:LIMIT], "orders": None}


def shown(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if float(value).is_integer():
        return format(int(value), ",")
    return format(round(value, 2), ",")


def fill(template, values):
    parts = []
    for part in template.split(SEPARATOR):
        if any(values.get(name) in (None, "") for name in PLACEHOLDER.findall(part)):
            continue
        text = PLACEHOLDER.sub(lambda m: shown(values[m.group(1)]), part).strip()
        if text:
            parts.append(text)
    return SEPARATOR.join(parts)


def money(number):
    return format(round(float(number), 2), ",.2f")


def amount(number):
    n = float(number)
    return format(round(n, 2 if n < 100 else 0), ",.2f" if n < 100 else ",.0f")


def fmt(number, places=8):
    return ("%.*f" % (places, float(number))).rstrip("0").rstrip(".")


def heads_up_of(p, spot, now):
    size = abs(p["size"])
    v = {"option": p["instrument"], "asset": p["underlying"], "spot": amount(spot), "strike": amount(p["strike"]),
         "hours": round(max(0, p["expirySec"] - now) / 3600.0)}
    if spot >= p["strike"]:
        return "heads_up_above", {**v, "collateral": money(p["strike"] * size)}
    return "heads_up_under", {**v, "size": fmt(size)}


def outcome_of(s):
    received = " + ".join("%s %s" % (fmt(r["amount"], 6), r["symbol"]) for r in s.get("received") or []) or None
    return ("settled_assigned" if s.get("assigned") else "settled_kept"), {"option": s["instrument"],
                                                                         "received": received}


def notice(key, subject, kind, name, values, expires, placed=None):
    text = {lang: fill(WORDS[lang][name], values) for lang in WORDS}
    push = {lang: fill(line, values) for lang, line in PUSH[kind].items()}
    if not all(text.values()):
        return None
    if not all(push.values()) or any(FIGURE.search(line) for line in push.values()):
        push = None
    out = {"key": key[:80], "subject": subject[:120], "text": text, "push": push, "expiresAt": _iso(expires)}
    source = placed(subject) if placed else None
    if source:
        out["placedFrom"] = source
    return out


def notices_of(view, now, preview=False, placed=None):
    """(notices, awakeUntil) for what the account holds and what Rysk settled. A heads-up takes the
    put's own `spotUsd` (none: no heads-up); an outcome is Rysk's record of what came back, never a
    guess from a price. `placed` maps an option to where it was sold from, or None. `preview` widens
    the heads-up to any unexpired put and prefixes every key with `preview:`."""
    out = {}
    prefix = "preview:" if preview else ""
    held = sorted(view.get("positions") or [], key=lambda p: p["expirySec"])
    for p in held:
        left = p["expirySec"] - now
        if left <= 0 or (not preview and left > HEADS_UP_SECONDS) or not p.get("spotUsd"):
            continue
        name, values = heads_up_of(p, float(p["spotUsd"]), now)
        n = notice("%sexpiring:%s" % (prefix, p["instrument"]), p["instrument"], "expiring", name,
                   {**values, "asset": p["underlying"]}, p["expirySec"], placed)
        if n:
            out[n["key"]] = n
    for s in view.get("settled") or []:
        expiry = int(s.get("expirySec") or 0)
        if not expiry or not 0 <= now - expiry <= SETTLED_SPAN_SECONDS:
            continue
        name, values = outcome_of(s)
        values["asset"] = str(s["instrument"]).split("-")[0]
        n = notice("%ssettled:%s" % (prefix, s["instrument"]), s["instrument"], "settled", name, values,
                   expiry + SETTLED_SPAN_SECONDS, placed)
        if n:
            out[n["key"]] = n
    notices = sorted(out.values(), key=lambda n: n["expiresAt"])[:MAX_NOTICES]
    latest = max((p["expirySec"] + AWAKE_SLACK_SECONDS for p in held if p.get("expirySec")), default=None)
    return notices, None if latest is None else _iso(latest)


def read(address):
    try:
        view = account.read_account(address, with_balance=False)
    except (client.RyskError, rail.Unreadable) as exc:
        text = str(exc)
        if re.search(r"429|rate.?limit|too many", text, re.I):
            raise Failure("RATE_LIMITED", "Rysk is rate limiting this butler; the next sync reads it again")
        raise Failure("VENUE_DOWN", text[:200])
    if not view["exists"]:
        return {"ok": True, "status": "not_used"}
    now = time.time()
    notices, awake = notices_of(view, now, os.environ.get("BEVO_NOTICE_PREVIEW") == "1",
                                lambda subject: rail.placed_from_of(address, subject))
    return {"ok": True, "status": "done", "data": to_portfolio(address, view, as_of=_iso(now)),
            "notices": notices, "awakeUntil": awake}


def _args(argv):
    address, i = None, 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--address" and i + 1 < len(argv):
            address, i = argv[i + 1], i + 1
        elif arg == "--walletid" and i + 1 < len(argv):
            i += 1
        else:
            raise Failure("UNEXPECTED", ("unknown argument %s" % arg)[:200])
        i += 1
    if not address or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise Failure("UNEXPECTED", "--address is the wallet's 0x address")
    return rail.checksummed(address)


def main(argv):
    try:
        out = read(_args(argv))
    except Failure as e:
        out = {"ok": False, "status": "error", "data": None, "error": {"code": e.code, "message": str(e)[:200]}}
    except Exception as e:  # noqa: BLE001 - the sync takes one envelope, whatever happened
        out = {"ok": False, "status": "error", "data": None,
               "error": {"code": "UNEXPECTED", "message": ("%s: %s" % (type(e).__name__, e))[:200]}}
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
