#!/usr/bin/env python3
"""Closing a duty wallet out of Rysk, for the Butler's teardown (`metadata.butler.venue`).

    venue.py precheck --walletid <id> --address 0x... --json
    venue.py withdraw --walletid <id> --address 0x... (--all|--cash) --json

Rysk holds no cash for a wallet: its free USDC sits in the wallet's own HyperEVM account, which the
wallet's own withdraw-all sweeps, so `freeUsd` is 0 here. What Rysk does hold is each put it has not
settled yet, whose collateral is in Rysk's margin pool until expiry. Rysk has no early close, so each
one is listed as not closable, and `withdraw` keeps it with that reason: at expiry Rysk pays the
collateral back into the same HyperEVM account, or delivers the asset there if the put was assigned,
for a later run to sweep. Both only read; neither signs, files a card or moves money.
"""
import json
import os
import re
import sys

# A `__pycache__` beside the scripts would read as a changed install, which the Butler refuses to run.
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import account  # noqa: E402
import rail  # noqa: E402

VENUE = "rysk-finance"
ROWS_MAX = 200
KEPT = "Rysk has no early close: its collateral comes back to this wallet's HyperEVM account at expiry"


def _unreadable(reason):
    return {"venue": VENUE, "readable": False, "reason": str(reason)[:200], "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _empty():
    return {"venue": VENUE, "readable": True, "reason": None, "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _title(p):
    return "Sold %s %s (%s USDC locked until %s)" % (account.quote.plain(abs(p["size"])), p["instrument"],
                                                     format(p["collateralUsd"] or 0, ",.2f"),
                                                     account.day(p["expirySec"]))


def _value(p):
    if not p.get("spotUsd"):
        return p.get("collateralUsd")
    return round(abs(p["size"]) * min(p["strike"], p["spotUsd"]), 2)


def precheck(address):
    try:
        view = account.read_account(address, with_balance=False)
    except rail.Unreadable as exc:
        return _unreadable("Rysk could not be read for this wallet: %s" % exc)
    if not view["positions"]:
        return _empty()
    if len(view["positions"]) > ROWS_MAX:
        return _unreadable("too many puts to list")
    out = _empty()
    out["positions"] = [{"key": p["instrument"], "title": _title(p)[:200], "valueUsd": _value(p), "closable": False}
                        for p in view["positions"]]
    return out


def withdraw(address, everything):
    out = {"venue": VENUE, "mode": "all" if everything else "cash", "moved": [], "pending": [], "kept": []}
    view = account.read_account(address, with_balance=False)
    for p in view["positions"]:
        out["kept"].append({"key": p["instrument"], "title": ("%s: %s" % (_title(p), KEPT))[:200],
                            "valueUsd": _value(p), "reason": "not_closable" if everything else "position_kept"})
    return out


def _args(argv):
    if not argv or argv[0] not in ("precheck", "withdraw"):
        raise rail.Refused("the command is precheck or withdraw")
    cmd, address, mode, i = argv[0], None, None, 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--address" and i + 1 < len(argv):
            address, i = argv[i + 1], i + 1
        elif arg == "--walletid" and i + 1 < len(argv):
            i += 1
        elif arg in ("--all", "--cash") and cmd == "withdraw" and mode is None:
            mode = arg
        elif arg != "--json":
            raise rail.Refused("unknown argument %s" % arg)
        i += 1
    # The Butler asks about a duty's Solana wallet too; Rysk has no account for one.
    if address and re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", address):
        return cmd, None, mode == "--all"
    if not address or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise rail.Refused("--address is the wallet's 0x or Solana address")
    if cmd == "withdraw" and mode is None:
        raise rail.Refused("withdraw takes --all or --cash")
    pinned = os.environ.get("BEVO_SIGNER_ADDRESS")
    if cmd == "withdraw" and (not pinned or pinned.lower() != address.lower()):
        raise rail.Refused("withdraw runs only for the wallet the Butler pinned (BEVO_SIGNER_ADDRESS)")
    return cmd, rail.checksummed(address), mode == "--all"


def main(argv):
    cmd = argv[0] if argv else ""
    try:
        cmd, address, everything = _args(argv)
        if address is None:
            out = (_empty() if cmd == "precheck" else
                   {"venue": VENUE, "mode": "all" if everything else "cash", "moved": [], "pending": [], "kept": []})
        else:
            out = precheck(address) if cmd == "precheck" else withdraw(address, everything)
    except Exception as e:  # noqa: BLE001
        if cmd != "precheck":
            # Not the contract's shape on purpose: the Butler then treats the venue as not emptied.
            sys.stderr.write("error: %s\n" % e)
            return 1
        out = _unreadable("%s: %s" % (type(e).__name__, e))
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
