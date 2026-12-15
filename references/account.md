# The Rysk account

Rysk keeps no account of its own. The owner's **HyperEVM account** (the smart account their
wallet owns on HyperEVM, the same address Butler's wallet page shows for chain 999) is what
Rysk sells from: it holds the USDC, Rysk draws a put's collateral from it, pays the premium
into it, and settles into it at expiry.

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" account
```

| Field | Meaning |
| --- | --- |
| `selling.available` | `false` when the last sale found this Butler cannot sign for the HyperEVM account (`why` says so); `true` once one could; `null` before any sale. A sale always checks again |
| `account.account` | the owner's HyperEVM account: never an address to send to by hand |
| `account.usdc` | USDC in it, all free for a new put: an open put's collateral already sits with Rysk |
| `account.approvedToRyskUsd` | USDC Rysk's margin pool may still draw; a later sale inside it needs no allowance card |
| `account.lockedForPutsUsd` | collateral behind puts Rysk has not settled yet |
| `account.positions` | puts not settled yet: open, or expired and waiting for Rysk. Each `summary` is said as written |
| `account.settled` | puts settled in the last 14 days: what came back (`received`) and whether the asset was delivered (`assigned`) |
| `account.worthUsd` | what sits with Rysk: each unsettled put at the outcome it would settle to at today's price |
| `lines` | the same in a few plain lines |

Rysk's USDC is separate from any other venue's: free USDC elsewhere never pays for a put here.
A wallet with no Rysk history reads `exists: false` and no positions; that is an empty account,
not a failure. A read that fails is exit 1 with `ok: false`: unread, never empty.

## Settlement: the asset arrives

- A put that ends below its strike delivers the asset to the HyperEVM account as Rysk's token
  for it, which `settled[].received` names. Otherwise the USDC comes back there.
- **Near the strike, the maker holding the option chooses whether to exercise it**, so the
  price alone does not say which came back. What came back is `settled[].received`.
- An expired put Rysk has not settled yet stays in `positions` ("waiting for Rysk to settle
  it"): never call it lost.
- **Never sell a delivered asset unless the owner asks.** Owning it is what they agreed to.

## Sold before, through options-trading

Puts sold through the old `options-trading` skill (`acp options ... --venue rysk`) were sold
from this same HyperEVM account, so `account` shows them, their collateral and anything Rysk
delivered, with no step on the owner's part. Nothing here moves any of it: a put's collateral
is with Rysk until expiry, a delivered asset stays until the owner asks to sell it, and USDC
leaves only on their own `withdraw`. `usdc` is what is free; collateral already backing a put
is never counted or quoted again.

## A duty's own wallet

`--wallet <address>` reads a Butler wallet's own HyperEVM account (`<address>` from
`bevo-wallet list`, by its label). A chat can read it but never act for it: every chat card is
the main wallet's, so `rysk.py` refuses `--wallet` for anything but `account` outside that
wallet's own duty. Never try, and never deposit into it from a chat.

- **A duty of this skill:** its money at Rysk is only puts, which settle back into that
  wallet's HyperEVM account at expiry; `duty_delete` (on their yes) lists each as kept, and
  Butler's own wallet sweep brings the rest home.
- **An old `options-trading` duty's wallet:** the old rail sold Rysk puts only from the main
  wallet's account (its Rysk venue had no Butler-wallet account), so no old duty wallet holds
  Rysk money. If `account --wallet` ever shows one, nothing is written off: say what it holds
  and leave it to settle at expiry into that wallet, which its own withdraw-all then sweeps.

The Platforms tab shows a row per wallet that has sold on Rysk (`portfolio.py`, hourly and
after each sale).
