"""Read Rysk and price a cash-secured put before anyone sells one. Keyless: every read here is public.

Rysk is an RFQ venue: a market maker answers a request with a signed quote that dies in about a
minute. There is no book to screen, so this turns an intent ("earn on $1,000 of USDC, ETH, a week
out") into a quote with every number fixed, and refuses the ones an owner should not be shown.

It settles **physically**: a put that ends below its strike delivers the asset itself. Only puts
backed by USDC on HyperEVM are quoted, the one collateral this skill sells on.
"""

import argparse
import json
import math
import sys
import time

sys.dont_write_bytecode = True
import client  # noqa: E402
import rail  # noqa: E402
from client import E8, E18, RyskError  # noqa: E402

TENOR_DAYS = {"weekly": 7, "monthly": 30, "quarterly": 90}
MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
#: The bad case is said at this fall from spot.
BAD_CASE_FALL = 0.25
#: The floor suggested for `--min-premium`, as a share of the net premium.
MIN_PREMIUM_SHARE = 0.95
#: Past this delta a put will probably be exercised: a likely purchase, not idle cash earning. Held back
#: until the owner waives it, and re-checked when the sale is carried out.
MAX_PUT_DELTA = 0.35
SAFEGUARDS = ("exercise",)
#: Below this a quote notes that the premium barely pays for the lock.
MIN_APR_PCT = 4.0
#: Rysk takes size steps that differ per asset and are not published: walked, and the venue says.
SIZE_STEPS = (0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1, 5, 10, 25, 50, 100, 500, 1000)
#: A quote with less left than this is for nothing but choosing.
MIN_QUOTE_SECONDS_LEFT = 20
ZERO = "0x" + "0" * 40


def plain(n):
    """56.5 -> "56.5", 2100.0 -> "2100": a number as Rysk's names write it."""
    return ("%f" % float(n)).rstrip("0").rstrip(".")


def bad_case(underlying, low, strike, size, net):
    """The sale at a BAD_CASE_FALL fall from spot: what the owner holds then, the premium counted.
    A fall that stays above the strike delivers nothing, so the line says that and where delivery
    starts, never a purchase that would not happen."""
    fall = int(BAD_CASE_FALL * 100)
    loss = round(max(strike - low, 0.0) * size - net, 2)
    at, k = format(round(low, 2), ",.2f"), format(strike, ",.2f")
    if low >= strike:
        line = ("if %s falls %d%% to $%s it is still above the $%s strike: nothing is delivered and you keep the "
                "premium. Only below $%s do you receive %s %s at $%s each, $%s whatever they are worth then"
                % (underlying, fall, at, k, k, plain(size), underlying, k, format(round(strike * size, 2), ",.2f")))
    else:
        line = "if %s falls %d%% to $%s you receive %s %s at $%s each, worth $%s, " % (
            underlying, fall, at, plain(size), underlying, k, format(round(low * size, 2), ",.2f"))
        line += ("about $%s less than you paid after the premium" % format(loss, ",.2f") if loss > 0 else
                 "and the premium covers the difference")
    return {"fall_pct": fall, "price": round(low, 6), "loss_usd": loss, "line": line}


def day(sec):
    return time.strftime("%Y-%m-%d", time.gmtime(sec))


def label_of(sec):
    t = time.gmtime(sec)
    return "%d%s%02d" % (t.tm_mday, MONTHS[t.tm_mon - 1], t.tm_year % 100)


def instrument_name(underlying, expiry_sec, strike, is_put=True):
    """SOL-30OCT26-95-P: Rysk names no instrument, so the name is its own fields."""
    return "%s-%s-%s-%s" % (underlying, label_of(expiry_sec), plain(strike), "P" if is_put else "C")


def parse_instrument(name):
    import re
    m = re.fullmatch(r"([A-Z0-9]+)-(\d{1,2})([A-Z]{3})(\d{2})-(\d+(?:\.\d+)?)-([PC])", str(name).strip().upper())
    if not m or m.group(3) not in MONTHS:
        return None
    return {"underlying": m.group(1), "label": "%d%s%s" % (int(m.group(2)), m.group(3), m.group(4)),
            "strike": float(m.group(5)), "type": m.group(6)}


def market():
    """Rysk's inventory and its market tokens, read at once."""
    return rail.parallel(client.inventory, client.assets)


def usdc_product(combo, assets):
    """The combo's product backed by USDC on HyperEVM, on a market token Rysk lists as active there."""
    for p in combo.get("products") or []:
        token = assets.get("%d:%s" % (rail.HYPEREVM, str(p.get("asset") or "").lower()))
        if str(p.get("collateralAsset") or "").lower() == rail.USDC_HYPEREVM.lower() and token and token["active"]:
            return p
    return None


def puts(inv, assets, underlying):
    """Every put on one underlying this skill can sell: backed by USDC on HyperEVM."""
    out = []
    for combo in ((inv.get(underlying) or {}).get("combinations") or {}).values():
        if combo.get("isPut") and usdc_product(combo, assets):
            out.append(combo)
    return out


def spot_of(underlying, assets):
    rows = [a for a in assets.values() if a["chainId"] == rail.HYPEREVM and a["underlying"] == underlying and a["price"]]
    return rows[0]["price"] if rows else None


def find(inv, assets, name):
    """(parts, combo, product) for an instrument name, refused when Rysk does not list it now."""
    parts = parse_instrument(name)
    if not parts or parts["type"] != "P":
        raise rail.Refused("%s is not a Rysk put's name, like ETH-11DEC26-1400-P" % name)
    for combo in puts(inv, assets, parts["underlying"]):
        if combo.get("expiry") == parts["label"] and abs(float(combo["strike"]) - parts["strike"]) < 1e-9:
            return parts, combo, usdc_product(combo, assets)
    raise rail.Refused("Rysk is not listing %s against USDC on HyperEVM right now" % name)


def at_expiry(combos, underlying, tenor, on=None):
    """Every put at one expiry: the day the owner named (UTC), never one inside the hour, else the one
    nearest the tenor, never one inside a day."""
    if on:
        live = [c for c in combos if (c.get("timeToExpiryDays") or 0) * 86400 >= 3600]
        hit = [c for c in live if day(c["expiration_timestamp"]) == on]
        if hit:
            return hit
        raise rail.Refused("Rysk lists no %s put expiring on %s; it lists %s" % (
            underlying, on, ", ".join(sorted({day(c["expiration_timestamp"]) for c in live})) or "none"))
    want = TENOR_DAYS.get(tenor, TENOR_DAYS["monthly"])
    live = [c for c in combos if (c.get("timeToExpiryDays") or 0) >= 1]
    if not live:
        return []
    best = min({round(c["timeToExpiryDays"]) for c in live}, key=lambda d: abs(d - want))
    return [c for c in live if round(c["timeToExpiryDays"]) == best]


def pick(combos, underlying, tenor, otm_pct, delta, on=None, strike=None):
    """The strike the owner named, exactly, or the listed one nearest the rule."""
    here = at_expiry(combos, underlying, tenor, on)
    if not here:
        return None
    if strike is not None:
        hit = [c for c in here if abs(float(c["strike"]) - strike) < 1e-9]
        if not hit:
            raise rail.Refused("Rysk lists no %s %s put on %s; it lists %s" % (
                underlying, plain(strike), here[0]["expiry"],
                ", ".join(plain(k) for k in sorted({float(c["strike"]) for c in here}))))
        return hit[0]
    if delta is not None:
        return min(here, key=lambda c: abs(abs(c.get("delta") or 0) - abs(delta)))
    return min(here, key=lambda c: abs((float(c["strike"]) / (c.get("index") or 1) - 1) * 100 + otm_pct))


def units(value, scale):
    """`value` in Rysk's integer units, exactly: 18.1 is 18100000000000000000, never a float's 18.1000...2048."""
    import decimal
    return int(decimal.Decimal(repr(float(value)) if isinstance(value, float) else str(value)) * scale)


def ask(underlying, combo, product, size, taker=ZERO):
    """One maker's signed quote for `size` of the put."""
    return client.request({
        "asset": product["asset"], "assetName": underlying, "chainId": rail.HYPEREVM,
        "expiry": combo["expiration_timestamp"], "isPut": True, "quantity": str(units(size, E18)),
        "strike": str(units(combo["strike"], E8)), "taker": taker,
        "usd": product["strikeAsset"], "collateralAsset": product["collateralAsset"]})


def fee_for(q, product, combo, size, taker=ZERO):
    """Rysk's execution fee for this quote in USD, or None when it cannot be read."""
    draft = {"maker": q.get("maker"), "assetAddress": product["asset"], "chainId": rail.HYPEREVM,
             "expiry": combo["expiration_timestamp"], "isPut": True, "nonce": int(time.time() * 1000),
             "price": int(q.get("price") or 0), "quantity": int(q.get("quantity") or 0),
             "quoteNonce": int(q.get("nonce") or 0), "quoteSignature": q.get("signature"),
             "strike": units(combo["strike"], E8), "taker": taker, "isTakerBuy": False,
             "usd": product["strikeAsset"], "collateralAsset": product["collateralAsset"],
             "collateralAmount": units(combo["strike"], E8) * units(size, E18) // 10 ** 20, "gasFee": 0}
    try:
        return client.gas_fee(client.confirmation_body(draft, int(q.get("validUntil") or 0), "")) / 1e6
    except RyskError:
        return None


def least(underlying, combo, combos, product_of, above=0.0):
    """The least a maker prices of this put, and of the day's lowest strike: Rysk publishes no minimum,
    so it asks at each larger step. None when a refusal other than "too small" ends the search."""
    strike = float(combo["strike"])
    for step in [s for s in SIZE_STEPS if s > above]:
        try:
            ask(underlying, combo, product_of(combo), step)
        except RyskError as exc:
            if "too small" in str(exc).lower():
                continue
            return None
        out = {"min_size": step, "min_collateral_usd": round(step * strike, 2), "lowest_strike": None}
        low = min((c for c in combos if c.get("expiry") == combo.get("expiry")), key=lambda c: float(c["strike"]))
        if float(low["strike"]) < strike:
            try:
                ask(underlying, low, product_of(low), step)
                out["lowest_strike"] = {"instrument": instrument_name(underlying, low["expiration_timestamp"],
                                                                      float(low["strike"])),
                                        "strike": float(low["strike"]), "min_size": step,
                                        "min_collateral_usd": round(step * float(low["strike"]), 2)}
            except RyskError:
                pass
        return out
    return None


def build_quote(underlying, collateral_usd, tenor="monthly", otm_pct=10.0, delta=None, on=None, strike=None,
                probe=True, least_only=False, waived=(), read=None):
    """Ask real makers what they will pay for one cash-secured put on USDC on HyperEVM."""
    underlying = underlying.strip().upper()
    inv, assets = read or market()
    if underlying not in inv:
        raise rail.Refused("Rysk does not list %s. It lists: %s" % (underlying, ", ".join(sorted(inv))))
    combos = puts(inv, assets, underlying)
    if not combos:
        raise rail.Refused("Rysk lists %s but offers no put on it against USDC on HyperEVM right now" % underlying)
    combo = pick(combos, underlying, tenor, otm_pct, delta, on, strike)
    if combo is None:
        raise rail.Refused("no %s put with an expiry more than a day out" % underlying)
    product = usdc_product(combo, assets)
    k = float(combo["strike"])
    index = float(combo.get("index") or 0)
    name = instrument_name(underlying, combo["expiration_timestamp"], k)
    head = {"venue": "rysk", "product": "cash_secured_put", "settlement": "physical", "instrument": name,
            "asset": underlying, "strike": k, "expiry": day(combo["expiration_timestamp"]),
            "expiry_ts": combo["expiration_timestamp"], "expiry_utc": time.strftime(
                "%Y-%m-%d %H:%M UTC", time.gmtime(combo["expiration_timestamp"])),
            "days_to_expiry": round(float(combo.get("timeToExpiryDays") or 0), 2)}
    product_of = lambda c: usdc_product(c, assets)
    if least_only:
        found = least(underlying, combo, combos, product_of)
        if found is None:
            raise RyskError("no Rysk maker priced any size of %s" % name)
        return dict(head, index_price=index, **found)

    wanted = collateral_usd / k if k else 0
    result, used, last = None, 0.0, None
    for step in [s for s in SIZE_STEPS if s <= max(wanted, SIZE_STEPS[0])][::-1]:
        size = round(int(wanted / step + 1e-9) * step, 8)
        if size <= 0:
            continue
        try:
            result, used = ask(underlying, combo, product, size), size
            break
        except RyskError as exc:
            last = exc
    if result is None and probe and "too small" in str(last or "").lower():
        found = least(underlying, combo, combos, product_of, wanted)
        if found:
            reason = ("collateral too small: Rysk prices no less than %s %s, which needs $%s on %s"
                      % (plain(found["min_size"]), underlying, format(found["min_collateral_usd"], ",.0f"), name))
            if found["lowest_strike"]:
                low = found["lowest_strike"]
                reason += " and $%s on %s, the lowest strike that day" % (
                    format(low["min_collateral_usd"], ",.0f"), low["instrument"])
            return dict(head, size=0.0, min_size=found["min_size"], tradeable=False, reasons=[reason], notes=[])
    if result is None:
        raise RyskError("Rysk would not price $%s of %s: %s. Its sizes step per asset, so a small amount may be "
                        "under the minimum" % (format(collateral_usd, ",.0f"), underlying,
                                               str(last) if last else "no maker answered"))

    unit = int(result.get("price") or 0) / E18
    filled = int(result.get("quantity") or 0) / E18 or used
    premium = unit * filled
    collateral = k * filled
    days = float(combo.get("timeToExpiryDays") or 0)
    valid_until = int(result.get("validUntil") or 0)
    left = valid_until - int(time.time())
    fee = fee_for(result, product, combo, filled)
    net = round(premium - (fee or 0.0), 2)
    apr = (net / collateral * 365 / days * 100) if collateral and days else 0.0
    low = index * (1 - BAD_CASE_FALL)
    q = dict(head, **{
        "index_price": round(index, 4), "pct_otm": round((k / index - 1) * 100, 2) if index else None,
        "size": round(filled, 8), "delta": None if combo.get("delta") is None else round(combo["delta"], 4),
        "premium_usd": round(premium, 2), "fee_usd": None if fee is None else round(fee, 2),
        "net_premium_usd": net, "min_premium_usd": math.floor(net * MIN_PREMIUM_SHARE * 100 + 1e-6) / 100,
        "premium_per_unit": round(unit, 4),
        "collateral": {"token": "USDC", "chain": "HyperEVM", "chain_id": rail.HYPEREVM,
                       "address": rail.USDC_HYPEREVM, "amount": round(collateral, 2)},
        "apr_pct": round(apr, 2), "breakeven": round(k - unit, 2),
        "bad_case": bad_case(underlying, low, k, filled, net) if index else None,
        "valid_for_seconds": left, "tradeable": False, "reasons": [], "notes": [], "safeguards": [],
        "waivable": False})
    if fee is None:
        q["notes"].append("Rysk's fee could not be read; the sale counts it against the floor")
    if filled <= 0:
        q["reasons"].append("the maker quoted no size: nobody will write that put now")
        return q
    if collateral_usd and collateral < collateral_usd * 0.95:
        q["notes"].append("this puts $%s of the $%s to work: Rysk's strikes and sizes step, so a round amount "
                          "rarely lands exactly" % (format(collateral, ",.0f"), format(collateral_usd, ",.0f")))
    if abs(combo.get("delta") or 0) > MAX_PUT_DELTA:
        q["safeguards"].append({"id": "exercise", "waived": "exercise" in waived,
                                "text": "this is close enough to the money that it will probably be exercised "
                                        "(delta %.2f, safeguard %.2f): a likely purchase, not idle cash earning"
                                        % (abs(combo["delta"]), MAX_PUT_DELTA)})
    if apr < MIN_APR_PCT:
        q["notes"].append("%.1f%% a year does not pay for locking the money up until %s" % (apr, q["expiry"]))
    if left < MIN_QUOTE_SECONDS_LEFT:
        q["reasons"].append("this quote has %ds left: re-quote rather than act on it" % max(left, 0))
    held = [s for s in q["safeguards"] if not s["waived"]]
    q["tradeable"] = not q["reasons"] and not held
    q["waivable"] = not q["reasons"] and bool(held)
    if q["tradeable"] and q["safeguards"]:
        q["waive"] = ",".join(s["id"] for s in q["safeguards"])
    return q


def screen(collateral_usd, tenor="monthly", otm_pct=10.0):
    """What Rysk pays across everything it lists right now, every asset asked at once."""
    read = market()
    inv, assets = read

    def one(underlying):
        def run():
            try:
                return build_quote(underlying, collateral_usd, tenor, otm_pct, probe=False, read=read)
            except (RyskError, rail.Refused) as exc:
                return {"asset": underlying, "venue": "rysk", "tradeable": False, "reasons": [str(exc)]}
        return run

    listed = sorted(u for u in inv if puts(inv, assets, u))
    rows = rail.parallel(*[one(u) for u in listed]) if listed else []
    keep = ("asset", "instrument", "expiry", "strike", "pct_otm", "delta", "size", "net_premium_usd", "fee_usd",
            "apr_pct", "tradeable", "waivable", "reasons", "notes")
    rows = [{k: r[k] for k in keep if k in r} for r in rows]
    rows.sort(key=lambda r: (not r.get("tradeable"), -(r.get("apr_pct") or 0)))
    return rows


def markets():
    """Every underlying Rysk lists, one row each: its USDC puts on HyperEVM, expiries and spot."""
    inv, assets = market()
    rows = []
    for underlying in sorted(inv):
        sellable = puts(inv, assets, underlying)
        expiries = sorted({c["expiration_timestamp"] for c in sellable})
        rows.append({"asset": underlying, "usdc_puts": len(sellable), "expiries": [day(e) for e in expiries],
                     "spot_usd": spot_of(underlying, assets)})
    return rows


def chain(underlying, tenor="monthly", on=None):
    """One expiry's sellable puts on one asset, each row naming it. No prices: Rysk has no book, so a price
    is only ever a quote."""
    underlying = underlying.strip().upper()
    inv, assets = market()
    if underlying not in inv:
        raise rail.Refused("Rysk does not list %s. It lists: %s" % (underlying, ", ".join(sorted(inv))))
    here = at_expiry(puts(inv, assets, underlying), underlying, tenor, on)
    if not here:
        raise rail.Refused("Rysk offers no %s put against USDC on HyperEVM more than a day out" % underlying)
    rows = []
    for c in sorted(here, key=lambda c: float(c["strike"])):
        k, index = float(c["strike"]), float(c.get("index") or 0)
        rows.append({"instrument": instrument_name(underlying, c["expiration_timestamp"], k), "expiry": day(
            c["expiration_timestamp"]), "strike": k, "index_price": round(index, 4),
            "pct_otm": round((k / index - 1) * 100, 2) if index else None,
            "delta": None if c.get("delta") is None else round(c["delta"], 4)})
    return rows


def ticker(name):
    """Rysk's spot for the put's asset. It publishes no mark, bid or ask: a price is only ever a quote."""
    inv, assets = market()
    parts, combo, product = find(inv, assets, name)
    token = assets.get("%d:%s" % (rail.HYPEREVM, product["asset"].lower())) or {}
    return {"instrument": name, "index": token.get("price") or combo.get("index"), "mark": None, "bid": None,
            "ask": None, "delta": combo.get("delta"), "asOf": int(time.time())}


def settlement(name=None, underlying=None, expiry_sec=None):
    """The price Rysk settled one expiry at, off the market token its USDC put is written on; null while
    it has none."""
    if name:
        parts = parse_instrument(name)
        if not parts:
            raise rail.Refused("%s is not a Rysk option's name" % name)
        underlying = parts["underlying"]
    underlying = str(underlying or "").upper()
    products = client.http("/products")
    asset = next((p.get("asset_address") for p in products or [] if p.get("is_put") and p.get("active")
                  and p.get("chainId") == rail.HYPEREVM and p.get("underlying_symbol") == underlying
                  and str(p.get("collateral") or "").lower() == rail.USDC_HYPEREVM.lower()), None)
    if not asset:
        raise rail.Refused("Rysk lists no USDC put on %s" % underlying)
    prices = client.expiry_prices(rail.HYPEREVM, asset)
    if expiry_sec is None and name:
        hit = [s for s in prices if label_of(s) == parts["label"]]
        expiry_sec = hit[0] if hit else None
    hit = prices.get(int(expiry_sec)) if expiry_sec else None
    if hit is None and expiry_sec:
        hit = next((v for s, v in prices.items() if day(s) == day(int(expiry_sec))), None)
    return {"underlying": underlying, "expiry_ts": expiry_sec,
            "price": hit[0] if hit and hit[1] else None}


def tidy(v):
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, dict):
        return {k: tidy(x) for k, x in v.items()}
    if isinstance(v, list):
        return [tidy(x) for x in v]
    return v


def shown(out):
    """A quote as indented JSON; a listing one row per line. Layout only: every row keeps every field."""
    out = tidy(out)
    rows = out.get("rows") if isinstance(out, dict) else None
    if isinstance(rows, list):
        head = {k: v for k, v in out.items() if k != "rows"}
        return "{\n%s,\n\"rows\": [\n%s\n]}" % (json.dumps(head, ensure_ascii=False)[1:-1],
                                                 ",\n".join(json.dumps(r, ensure_ascii=False) for r in rows))
    return json.dumps(out, indent=2, ensure_ascii=False)


def _day(text):
    try:
        return time.strftime("%Y-%m-%d", time.strptime(text.strip(), "%Y-%m-%d"))
    except ValueError:
        raise argparse.ArgumentTypeError("%r is not a date like 2026-12-11" % text)


def _waive(text):
    named = [s for s in text.lower().split(",") if s]
    if not named or any(s not in SAFEGUARDS for s in named):
        raise argparse.ArgumentTypeError("--waive takes %s" % ", ".join(SAFEGUARDS))
    return tuple(named)


def parser():
    p = argparse.ArgumentParser(prog="rysk.py", add_help=True)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("markets", help="every asset Rysk lists, with its USDC puts on HyperEVM")
    s = sub.add_parser("screen", help="what every listed asset pays right now")
    s.add_argument("--collateral", type=float, required=True)
    q = sub.add_parser("quote", help="one maker's quote for a cash-secured put")
    q.add_argument("--asset", "--underlying", dest="asset", required=True)
    q.add_argument("--collateral", type=float, required=True)
    q.add_argument("--waive", type=_waive, default=())
    rule = q.add_mutually_exclusive_group()
    rule.add_argument("--delta", type=float)
    rule.add_argument("--strike", type=float)
    m = sub.add_parser("minimum", help="the least Rysk prices of one put, before an amount")
    m.add_argument("--asset", "--underlying", dest="asset", required=True)
    m.add_argument("--strike", type=float)
    c = sub.add_parser("chain", help="one expiry's put strikes on one asset")
    c.add_argument("--asset", "--underlying", dest="asset", required=True)
    for cmd in (s, q, m, c):
        cmd.add_argument("--tenor", default="monthly", choices=sorted(TENOR_DAYS))
    for cmd in (q, m, c):
        cmd.add_argument("--expiry", type=_day)
    for cmd in (s, q):
        cmd.add_argument("--otm-pct", type=float, default=10.0)
    t = sub.add_parser("ticker", help="Rysk's spot for a put's asset")
    t.add_argument("--instrument", required=True)
    st = sub.add_parser("settlement", help="the price an expiry settled at")
    st.add_argument("--instrument")
    st.add_argument("--underlying")
    st.add_argument("--expiry", type=int, help="the expiry, unix seconds")
    return p


def main(argv):
    a = parser().parse_args(argv)
    try:
        if a.cmd == "markets":
            out = {"ok": True, "venue": "rysk", "rows": markets()}
        elif a.cmd == "screen":
            out = {"ok": True, "venue": "rysk", "collateral_usd": a.collateral, "rows": screen(a.collateral, a.tenor,
                                                                                             a.otm_pct)}
        elif a.cmd == "chain":
            out = {"ok": True, "venue": "rysk", "rows": chain(a.asset, a.tenor, a.expiry)}
        elif a.cmd == "minimum":
            out = dict({"ok": True}, **build_quote(a.asset, 0, a.tenor, on=a.expiry, strike=a.strike,
                                                   least_only=True))
        elif a.cmd == "quote":
            out = dict({"ok": True}, **build_quote(a.asset, a.collateral, a.tenor, a.otm_pct, a.delta, a.expiry,
                                                   a.strike, waived=a.waive))
        elif a.cmd == "ticker":
            out = dict({"ok": True}, **ticker(a.instrument))
        else:
            if not a.instrument and not (a.underlying and a.expiry):
                raise rail.Refused("settlement takes --instrument, or --underlying and --expiry")
            out = dict({"ok": True}, **settlement(a.instrument, a.underlying, a.expiry))
    except rail.Refused as exc:
        print(json.dumps({"ok": False, "error": {"code": "refused", "message": str(exc)}}))
        print("refused: %s" % exc, file=sys.stderr)
        return 2
    except (rail.Unreadable, OSError) as exc:
        print(json.dumps({"ok": False, "error": {"code": "unreadable", "message": str(exc)}}))
        print("error: %s" % exc, file=sys.stderr)
        return 1
    print(shown(out))
    return 0
