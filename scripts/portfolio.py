#!/usr/bin/env python3
"""What one wallet holds with Rysk, as Butler's `portfolio/v1`. Read-only and keyless: it never signs,
never reads the vault and writes nothing.

    portfolio.py [--walletid <id>] --address 0x...

Rysk's taker is the wallet's HyperEVM smart account, worked out from the address alone, and every
option it has sold is public in Rysk's list. `valueUsd` is what sits with Rysk: each put Rysk has not
settled, as the outcome it would settle to (the settlement price once an expired one has it, Rysk's
spot before). The account's free USDC is left out on purpose: it is the wallet's own HyperEVM balance,
which Butler's wallet view already counts. A wallet that never sold on Rysk is `not_used`.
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
    return {"ok": True, "status": "done", "data": to_portfolio(address, view)}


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
