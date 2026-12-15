# A duty that sells puts on Rysk

A duty that sells (on a condition, on a schedule, a put a week) runs from **its own new
Butler wallet**, on the owner's yes to its rules. That wallet has its own HyperEVM account,
and signs its own cards hands-free while the duty is live, so nothing waits on the owner.
Watching puts to expiry needs no duty: the portfolio sync tells the owner of each expiry.

Every command takes `--wallet <the duty's wallet> --auto-execute`, and every key the duty
passes contains `bevo.SERVICE_ID`.

## Old options duties

The `options-trading` skill filed duties of its own. Each time `duty_list` is read (SKILL.md
Duty usage, or before filing any duty here), settle them first:

- **`options-lifecycle` and `options-account`**: they only read and report. Delete each with
  `duty_delete`, without asking, and say so in one line ("I removed your old options watcher;
  the portfolio sync tells you about expiries now").
- **Any other options duty, or one with a wallet of its own** (`options-order-manager`, an
  auto-roll, one the owner wrote that runs `acp options`): it may move money. Never delete it
  unasked, and never file a duty here that sells or watches to act on the same Rysk put or the
  same collateral it does: two duties would both sell it. Tell the owner what it does and ask;
  on their yes, `duty_delete`. Its Rysk puts were sold from the main wallet's HyperEVM account
  and stay there, shown by `account`, settling at expiry.

## The program's shape

```python
import bevo, json, os

PARAMS = json.loads(os.environ.get("PARAMS", "{}"))
RYSK = os.path.join(PARAMS["RYSK_SCRIPTS"], "rysk.py")
WALLET = PARAMS["WALLET"]                      # the duty's own EVM wallet
COLLATERAL = PARAMS["COLLATERAL_USDC"]         # what one sale locks


def rysk(*args):
    return bevo.run(["python3", RYSK, *args, "--wallet", WALLET, "--auto-execute"])


def ready():
    """One resumable setup: the collateral in the wallet's own HyperEVM account."""
    r = rysk("ready", "--collateral", str(COLLATERAL), "--idempotency-key", "%s:setup" % bevo.SERVICE_ID)
    if not r.ok:
        bevo.log("setup: %s" % r.message)
        return False
    return r.data.get("status") == "ready"      # depositing / waiting_funds: next tick


ready()                                         # above the trigger loop: the duty starts at funding
for tick in bevo.ticks():
    if not ready():
        continue
    # ... the owner's rule decides whether to sell now ...
    q = bevo.run(["python3", RYSK, "quote", "--asset", "ETH", "--collateral", str(COLLATERAL), "--tenor", "weekly"])
    if not q.ok or not q.data.get("tradeable"):
        continue
    key = "%s:open:%s" % (bevo.SERVICE_ID, q.data["instrument"])
    s = rysk("open", "--instrument", q.data["instrument"], "--size", str(q.data["size"]),
             "--min-premium", str(q.data["min_premium_usd"]), "--max-collateral", str(q.data["collateral"]["amount"]),
             "--idempotency-key", key)
    if s.ok and s.data.get("waiting_for"):
        s = rysk("open", "--instrument", q.data["instrument"], "--size", str(q.data["size"]),
                 "--min-premium", str(q.data["min_premium_usd"]),
                 "--max-collateral", str(q.data["collateral"]["amount"]), "--idempotency-key", key)
    bevo.log(s.message if not s.ok else "sold %s" % s.data.get("instrument"))
```

- `ready` answers `ready`, `depositing` (one deposit filed: the wallet's own USDC bridged from
  Base to its own HyperEVM account, never `--recipient`) or `waiting_funds` (the funding card's
  USDC has not landed). It deposits once per key; a failed deposit is refused with its reason.
- `open` sells from the duty's own wallet, which signs at once: no card. When it first sends the
  margin pool's allowance it answers `waiting_for`, and the same command again carries it out. Exit 3 (`may_have_acted`): stop
  selling and tell the owner; never place it again.
- **Nothing is needed for the way out.** Rysk has no early close and no withdrawal of its own:
  at expiry it pays back into the wallet's HyperEVM account. Deleting the duty
  (`scripts/venue.py`) lists each unsettled put as kept until expiry and moves nothing.
- Selling needs this Butler to sign Rysk's confirmation as the HyperEVM account, at once. When it
  cannot (`isn't available on this Butler yet`), or it files a card instead (`this duty cannot sell
  now`, as for a paused duty), `open` refuses and sells nothing; the duty should stop selling and
  tell the owner, passing on the refusal's words: when a card was filed, the owner rejects it.
