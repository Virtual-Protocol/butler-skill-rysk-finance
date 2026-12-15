"""What one wallet holds with Rysk: public reads only, no key and no card.

Rysk has no account. The taker is the wallet's HyperEVM smart account: its USDC there is the
wallet's own (free for a new put), and each put Rysk has not settled yet holds its collateral in
Rysk's margin pool. Rysk lists every option the account has sold (the socket's `positions`), open
or settled, with what settlement paid back.
"""

import time

import client
import quote
import rail
from client import E18

#: Settled puts are reported this long after their expiry.
SETTLED_LOOKBACK_DAYS = 14


def money(n):
    return "$%s" % format(round(float(n), 2), ",.2f")


def dollars(n):
    n = float(n)
    if n.is_integer():
        return "$" + format(n, ",.0f")
    # A strike under a dollar (PUMP, PURR) keeps its own digits: "$0.0045", never "$0.00".
    return "$" + (format(n, ",.2f") if abs(n) >= 1 else ("%.8f" % n).rstrip("0"))


def day(sec):
    t = time.gmtime(sec)
    return "%d %s %d" % (t.tm_mday, time.strftime("%B", t), t.tm_year)


def expires_in(sec, now):
    left = sec - now
    if left <= 0:
        return "expired"
    if left < 3600:
        return "in %d minutes" % max(1, round(left / 60))
    if left < 2 * 86400:
        return "in %d hours" % round(left / 3600)
    return "in %d days" % round(left / 86400)


def _token(assets, address):
    return assets.get("%d:%s" % (rail.HYPEREVM, str(address or "").lower()))


def underlying_of(row, assets):
    token = _token(assets, row.get("address"))
    return (token or {}).get("underlying") or str(row.get("symbol") or row.get("address") or "?")


def settled(row):
    return row.get("status") == "SETTLED"


def apr_of(row):
    """The sale's APR in percent: Rysk's own `apr`, else the premium over the collateral a year, from
    the sale to expiry, which is how Rysk works it out. Simple, not compounded; None for a call."""
    apr = row.get("apr")
    try:
        apr = float(apr)
        if apr == apr and 0 <= apr < 1e6:
            return round(apr, 2)
    except (TypeError, ValueError):
        pass
    strike = int(row.get("strike") or 0) / E18
    size = int(row.get("quantity") or 0) / E18
    held = int(row.get("expiry") or 0) - int(row.get("createdAt") or 0)
    if not row.get("isPut") or strike <= 0 or size <= 0 or held <= 0:
        return None
    return round(int(row.get("premium") or 0) / E18 / (strike * size) * 365 * 86400 / held * 100, 2)


def position_of(row, assets, now):
    """One put Rysk has not settled yet, in the owner's terms."""
    underlying = underlying_of(row, assets)
    strike = int(row.get("strike") or 0) / E18
    size = int(row.get("quantity") or 0) / E18
    received = round(int(row.get("premium") or 0) / E18, 2)
    expiry = int(row.get("expiry") or 0)
    spot = (_token(assets, row.get("address")) or {}).get("price") or None
    kind = "put" if row.get("isPut") else "call"
    when = expires_in(expiry, now)
    if expiry <= now:
        summary = ("Sold %s %s of the %s %s that expired %s, received %s; waiting for Rysk to settle it"
                   % (quote.plain(size), underlying, dollars(strike), kind, day(expiry), money(received)))
    else:
        summary = ("Sold %s %s of the %s %s expiring %s (%s), received %s" % (
            quote.plain(size), underlying, dollars(strike), kind, day(expiry), when, money(received))
            + ("; if %s ends below %s you receive the %s" % (underlying, dollars(strike), underlying)
               if row.get("isPut") else ""))
    if spot:
        summary += "; %s is %s now" % (underlying, dollars(round(spot, 2)))
    return {"instrument": quote.instrument_name(underlying, expiry, strike, bool(row.get("isPut"))),
            "underlying": underlying, "strike": strike, "type": "P" if row.get("isPut") else "C",
            "expirySec": expiry, "size": -size, "sizeUnit": underlying,
            "entryPricePerUnitUsd": round(received / size, 6) if size else None, "costUsd": received,
            "collateralUsd": round(strike * size, 2) if row.get("isPut") else None, "aprPct": apr_of(row),
            "spotUsd": spot,
            "expiresIn": when, "tx": row.get("txHash"), "summary": summary}


def settled_of(row, assets):
    """What settlement paid back for one put: the collateral when it expired above its strike, the asset
    when it was assigned. Near the strike the maker chooses whether to exercise, so what came back says
    which, not the settlement price."""
    collateral = str(row.get("collateral") or "").lower()

    def leg(raw, address):
        usdc = str(address).lower() == collateral
        token = _token(assets, address) or {}
        decimals = rail.USDC_DECIMALS if usdc else int(token.get("decimals") or 18)
        return {"amount": int(raw) / 10 ** decimals, "symbol": "USDC" if usdc else token.get("symbol") or address,
                "address": address}

    received = []
    if int(row.get("settlementCollateralPayout") or 0) > 0:
        received.append(leg(row["settlementCollateralPayout"], row.get("collateral")))
    if int(row.get("payout") or 0) > 0:
        received.append(leg(row["payout"], row.get("payoutAsset") or (row.get("address") if row.get("isPut")
                                                                       else row.get("usd"))))
    underlying = underlying_of(row, assets)
    strike = int(row.get("strike") or 0) / E18
    expiry = int(row.get("expiry") or 0)
    assigned = any(str(r["address"]).lower() != collateral for r in received)
    back = " + ".join("%s %s" % (quote.plain(round(r["amount"], 6)), r["symbol"]) for r in received) or "nothing yet"
    return {"instrument": quote.instrument_name(underlying, expiry, strike, bool(row.get("isPut"))),
            "expirySec": expiry, "size": int(row.get("quantity") or 0) / E18, "received": received,
            "assigned": assigned, "premiumUsd": round(int(row.get("premium") or 0) / E18, 2),
            "summary": "%s: %s %s" % (quote.instrument_name(underlying, expiry, strike, bool(row.get("isPut"))),
                                      "assigned, delivered" if assigned else "expired, returned", back)}


def put_outcome_usd(row, price):
    """What an unsettled put returns at `price`: the asset when it ends below the strike, else the
    collateral back. It leaves out the time value left, so while time is left it reads high."""
    return int(row.get("quantity") or 0) / E18 * min(int(row.get("strike") or 0) / E18, price)


def worth_at_rysk(live, assets, now):
    """Each unsettled put's collateral as the outcome it would settle to: at the settlement price once an
    expired one has it, at Rysk's spot before. Null when any put has no price or is a call."""
    if any(not r.get("isPut") for r in live):
        return None
    total = 0.0
    finals = {}
    for r in live:
        price = None
        if int(r.get("expiry") or 0) <= now:
            key = str(r.get("address")).lower()
            if key not in finals:
                try:
                    finals[key] = client.expiry_prices(rail.HYPEREVM, r.get("address"))
                except rail.Unreadable:
                    finals[key] = {}
            hit = finals[key].get(int(r["expiry"]))
            price = hit[0] if hit and hit[1] else None
        price = price or (_token(assets, r.get("address")) or {}).get("price")
        if not price:
            return None
        total += put_outcome_usd(r, price)
    return round(total, 2)


def read_rows(taker):
    """(Rysk's rows for the account, its market tokens), read at once."""
    return rail.parallel(lambda: client.positions(taker), client.assets)


def read_account(wallet, with_balance=True, now=None):
    """The wallet's Rysk view. `with_balance` also reads the account's USDC on HyperEVM and what it has
    approved to Rysk's margin pool (the Platforms sync leaves both out: they are the wallet's own)."""
    now = time.time() if now is None else now
    taker = rail.smart_account(wallet)
    calls = [lambda: client.positions(taker), client.assets]
    if with_balance:
        calls += [lambda: rail.usdc_balance(taker), lambda: rail.usdc_allowance(taker, client.MARGIN_POOL)]
    got = rail.parallel(*calls)
    rows, assets = got[0], got[1]
    ours = [r for r in rows if int(r.get("chainId") or 0) == rail.HYPEREVM]
    live = [r for r in ours if not settled(r)]
    since = now - SETTLED_LOOKBACK_DAYS * 86400
    positions = [position_of(r, assets, now) for r in sorted(live, key=lambda r: int(r.get("expiry") or 0))]
    view = {"wallet": rail.checksummed(wallet), "account": taker, "chainId": rail.HYPEREVM,
            "exists": bool(ours), "history": len(ours),
            "collateral": {"symbol": "USDC", "chainId": rail.HYPEREVM, "address": rail.USDC_HYPEREVM},
            "lockedForPutsUsd": round(sum(p["collateralUsd"] or 0 for p in positions), 2),
            "positions": positions,
            "settled": [settled_of(r, assets) for r in sorted(ours, key=lambda r: -int(r.get("expiry") or 0))
                        if settled(r) and int(r.get("expiry") or 0) >= since],
            "worthUsd": worth_at_rysk(live, assets, now)}
    if with_balance:
        view["usdc"] = got[2] / 10 ** rail.USDC_DECIMALS
        view["usdcMicro"] = got[2]
        view["freeForNewPutsUsd"] = round(got[2] / 10 ** rail.USDC_DECIMALS, 6)
        view["approvedToRyskUsd"] = round(got[3] / 10 ** rail.USDC_DECIMALS, 6)
    return view


def lines(view):
    """The account in a few plain lines."""
    out = ["HyperEVM account %s (Rysk trades from it)" % view["account"]]
    if "usdc" in view:
        out.append("%s USDC on HyperEVM, free for new puts; %s locked in puts Rysk has not settled"
                   % (money(view["usdc"]), money(view["lockedForPutsUsd"])))
    out.append("positions: none open" if not view["positions"] else "positions:")
    out += ["  %s" % p["summary"] for p in view["positions"]]
    if view["settled"]:
        out.append("settled recently:")
        out += ["  %s" % s["summary"] for s in view["settled"]]
    return out
