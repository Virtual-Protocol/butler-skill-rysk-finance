"""Watch every Rysk put the owner has sold, in every wallet, to its outcome.

One duty per owner, with nothing to set. It reads what each HyperEVM account holds, so it
needs no filing per sale: a put sold from the chat, by a duty from its own wallet, or earlier
through options-trading (the same account) is watched the same way. Two moments matter:

    the day before   where the asset is, and whether the put is leaning toward delivery
    settlement       what Rysk paid back: the USDC, or the asset itself

It runs no command that moves money, so it is filed as a duty that moves no money.

Where it looks, every run, with the rysk-finance skill's `rysk.py account`: the main wallet's
HyperEVM account, and each Butler wallet with a Rysk Platforms row (the skill's portfolio sync
writes one per wallet that has sold on Rysk), read with `--wallet <address>`. An account that
cannot be read changes nothing.

Rysk settles **physically** and, near the strike, the maker chooses whether to exercise, so
the outcome is what Rysk's own list says came back (`settled[].received`), never a guess from
a price.

Settings: HEADS_UP_HOURS, RYSK_SCRIPTS.
"""

import bevo
import datetime
import json
import os
import re
import subprocess
import time

PARAMS = json.loads(os.environ.get("PARAMS", "{}"))
HEADS_UP_SECONDS = float(PARAMS.get("HEADS_UP_HOURS") or 24) * 3600
SKILL = str(PARAMS.get("RYSK_SCRIPTS") or "")
RYSK_HOST = "app.rysk.finance"
ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")
#: Past this with Rysk still not settled, say so out loud, once.
SETTLE_ALARM_SECONDS = 6 * 3600
#: A put missing from both lists on this many reads in a row is dropped quietly.
GONE_READS = 2


def say(text):
    bevo.log(" ".join(str(text).split()))


class Unreadable(Exception):
    pass


def account(*args):
    """`rysk.py account`'s view, or Unreadable."""
    try:
        run = subprocess.run(["python3", os.path.join(SKILL, "rysk.py"), "account", *args],
                             capture_output=True, text=True, timeout=150, check=False)
        body = json.loads(run.stdout) if (run.stdout or "").strip() else None
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise Unreadable(str(exc))
    if run.returncode != 0 or not isinstance(body, dict) or not isinstance(body.get("account"), dict):
        raise Unreadable(" ".join((run.stderr or "no answer").split())[-300:])
    return body


def host(url):
    text = str(url or "").lower().split("://")[-1].split("/")[0]
    return text[4:] if text.startswith("www.") else text


def accounts():
    """[(wallet key, label, view or None)]: the main wallet's, then each Butler wallet with a Rysk row.
    None when the main account could not be read at all."""
    try:
        main = account()
    except Unreadable as exc:
        say("could not read the Rysk account: %s" % exc)
        return None
    out = [("", "", main["account"])]
    main_wallet = str(main.get("wallet") or "").lower()
    try:
        rows = [r for r in bevo.platform_balances() or [] if isinstance(r, dict)
                and host(r.get("siteHost") or r.get("siteUrl")) == RYSK_HOST
                and str(r.get("account") or "").lower() not in ("", main_wallet)]
        wallets = (bevo.read("/wallets") or {}).get("wallets") or [] if rows else []
    except bevo.BevoError as exc:
        say("could not list the Butler wallets' accounts: %s" % exc)
        return out
    by_address = {str(w.get("address") or "").lower(): w for w in wallets if isinstance(w, dict)}
    seen = set()
    for row in rows:
        address = str(row.get("account") or "").lower()
        wallet = by_address.get(address)
        if not wallet or not ADDRESS.match(address) or address in seen:
            continue
        seen.add(address)
        try:
            view = account("--wallet", str(wallet["address"]))["account"]
        except Unreadable as exc:
            say("could not read %s's Rysk account: %s" % (wallet.get("label"), exc))
            view = None
        out.append((str(wallet.get("walletId") or address), str(wallet.get("label") or ""), view))
    return out


def usd(n):
    return "$%s" % format(round(float(n), 2), ",.2f")


def price(n):
    n = float(n)
    return "$%s" % (format(round(n, 2), ",.2f") if n < 100 else format(round(n), ",.0f"))


def label(rec):
    d = datetime.datetime.fromtimestamp(rec["expiry"], datetime.timezone.utc)
    where = " in the “%s” wallet" % rec["where"] if rec["wallet"] else ""
    return "%s %s put, %d %s%s" % (rec["underlying"], price(rec["strike"]), d.day, d.strftime("%b"), where)


def heads_up(rec, spot, now):
    hours = round(max(0, rec["expiry"] - now) / 3600)
    size = ("%.8f" % rec["size"]).rstrip("0").rstrip(".")
    if spot >= rec["strike"]:
        lean = ("That is above your %s: if it ends there your %s USDC comes back and you keep the premium"
                % (price(rec["strike"]), format(rec["strike"] * rec["size"], ",.2f")))
    else:
        lean = ("That is under your %s: if it ends there Rysk delivers %s %s to you at %s each, which you "
                "agreed to buy" % (price(rec["strike"]), size, rec["underlying"], price(rec["strike"])))
    bevo.notify("%s: %s is at %s. %s. It expires in about %d hours." % (
        label(rec), rec["underlying"], price(spot), lean, hours))


def outcome(rec, done):
    back = " and ".join("%s %s" % (("%.6f" % r["amount"]).rstrip("0").rstrip("."), r["symbol"])
                        for r in done.get("received") or []) or "nothing yet"
    if done.get("assigned"):
        text = ("Rysk settled it below the strike: it delivered %s to your HyperEVM account. It is yours to "
                "keep; I will only sell it if you ask." % back)
    else:
        text = "It expired above the strike: Rysk paid back %s to your HyperEVM account, and you kept the premium." % back
    bevo.notify("%s: %s" % (label(rec), text))


def fire():
    now = time.time()
    found = accounts()
    if found is None:
        bevo.status("unreadable")
        return
    held = dict(bevo.state.get("held") or {})
    read_wallets = set()
    settled_by = {}
    here = set()
    for wallet, where, view in found:
        if view is None:
            continue
        read_wallets.add(wallet)
        for s in view.get("settled") or []:
            settled_by["%s|%s" % (wallet or "main", s.get("instrument"))] = s
        for p in view.get("positions") or []:
            key = "%s|%s" % (wallet or "main", p.get("instrument"))
            here.add(key)
            old = held.get(key) or {}
            held[key] = {"wallet": wallet, "where": where, "instrument": p.get("instrument"),
                         "underlying": p.get("underlying"), "strike": float(p.get("strike") or 0),
                         "size": abs(float(p.get("size") or 0)), "expiry": int(p.get("expirySec") or 0),
                         "spot": p.get("spotUsd"), "told": bool(old.get("told")), "alarm": bool(old.get("alarm")),
                         "gone": 0}
    waiting = 0
    for key in sorted(held):
        rec = held[key]
        if key in settled_by:
            outcome(rec, settled_by[key])
            del held[key]
            continue
        if key not in here:
            if rec["wallet"] in read_wallets:
                rec["gone"] = int(rec.get("gone") or 0) + 1
                if rec["gone"] >= GONE_READS:
                    say("%s is no longer listed; dropped" % rec["instrument"])
                    del held[key]
            continue
        if rec["expiry"] > now:
            if rec["expiry"] - now <= HEADS_UP_SECONDS and not rec["told"] and rec.get("spot"):
                heads_up(rec, float(rec["spot"]), now)
                rec["told"] = True
        else:
            waiting += 1
            late = now - rec["expiry"]
            if late > SETTLE_ALARM_SECONDS and not rec["alarm"]:
                rec["alarm"] = True
                bevo.notify("%s: it expired %d hours ago and Rysk has not settled it yet. Nothing is lost; I am "
                            "still watching." % (label(rec), round(late / 3600)))
    bevo.state["held"] = held
    open_ = [r for r in held.values() if r["expiry"] > now]
    if waiting:
        bevo.status("settling", count=waiting)
    elif open_:
        first = datetime.datetime.fromtimestamp(min(r["expiry"] for r in open_), datetime.timezone.utc)
        bevo.status("watching", count=len(open_), when="%d %s" % (first.day, first.strftime("%b")))
    else:
        bevo.status("none" if found and found[0][2] is not None else "unreadable")


for tick in bevo.ticks():
    try:
        fire()
    except Exception as exc:  # noqa: BLE001 - one bad run must not end the watch
        say("run skipped: %s" % exc)
