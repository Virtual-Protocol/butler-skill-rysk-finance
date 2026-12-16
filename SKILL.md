---
name: rysk-finance
description: Cash-secured puts on Rysk (HyperEVM), only when the owner names Rysk - sell a put for income, settled in the asset itself; deposit, check, withdraw. No venue named is not this.
version: 0.1.0
metadata: {"butler":{"moneyMoving":true,"keywords":["rysk","rysk finance","rysk.finance","rysk options","options on rysk","sell a put on rysk","rysk put","cash secured put on rysk","my rysk account","my rysk positions","rysk balance","deposit to rysk","deposit into rysk","withdraw from rysk","what does rysk list","rysk settlement","did my rysk put get assigned"],"requires":{"bins":["python3","bevo-read","bevo-wallet","acp"]},"venue":{"id":"rysk-finance","precheck":["python3","scripts/venue.py","precheck"],"withdraw":["python3","scripts/venue.py","withdraw"]},"portfolio":{"script":"scripts/portfolio.py","site":"https://app.rysk.finance","name":"Rysk","chains":["evm"],"icon":"assets/icon.png"}}}
---

## When to use

Only when your owner names **Rysk** for options. Options with no venue named ("sell an
ETH put") are not this skill: run nothing from it, not even a read, and ask which venue
they want, Rysk being one. Only their answer naming Rysk brings you here.

Run every command in place as
`python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" <command>`; never
write, copy or edit a script, or trim its output. Read a reference only when a step names it.

| Ask | First command |
| --- | --- |
| "my Rysk account", "did my put get assigned?" | `account`, then `references/account.md` |
| "what does Rysk list?" | `markets`; one asset's strikes: `chain --asset <ASSET>` |
| "sell an ETH put on Rysk", no amount | `minimum --asset ETH`, then ask the amount (step 2) |
| "earn on $1,000 on Rysk with ETH puts" | `quote` (step 2, `references/selling.md`) |
| "deposit $50 for Rysk" | `deposit` (step 4) |
| "withdraw from Rysk" | `account`, then `withdraw` (step 7) |
| "close / buy back my Rysk put", "buy a put on Rysk" | Not possible on Rysk: say so, file nothing |

**Nothing is sold without a card the owner signs** (step 8).

Not this skill: calls, buying options, spreads or leverage.

## Before you start

1. **Now or later.** A sale that waits, or may (a condition, time, schedule), is a duty
   (Duty usage); file nothing in the turn they ask it.
2. **Selling fits only USDC whose owner would happily own the asset lower.** A no to that
   ends it. Rysk **settles physically**: a put that ends below its strike delivers the
   asset itself, not a loss in cash.
3. **Sizes are in the asset:** say "0.5 ETH", never "contracts", never convert.
4. **The bad case first, in their words, before any upside number:** `bad_case.line`.
5. **One question decides it, after the offer, every time:** the ownership question.
   Nothing is asked before the quote.
6. **Figures come only from this turn's reads:** never memory, never computed.

### Never file without all four

Before any deposit or sale, from the owner's words in this chat. One missing: ask, and file
nothing this turn.

1. **They chose it.** Asset and amount. "You pick": Butler does not choose; ask asset,
   amount, expiry.
2. **The money is there.** `account.usdc` on HyperEVM covers `collateral.amount`, or a
   deposit is filed first (step 4).
3. **They said yes to owning it:** the ownership question with the strike, size and date,
   after the quote. "Sell it" in the ask is not that yes.
4. **The quote is fresh:** run after their last answer (step 5).

## Procedure

1. [FIXED] Read the account before answering or filing (`references/account.md`):

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" account
   ```

   Give each position's and each settled put's `summary` as written; puts sold earlier
   through options-trading are here too. `selling.available:
   false`: say its `why` once, before any quote; quote and fund only if they still want to,
   and never promise a sale.

2. [ADAPT] Quote with the line in `references/selling.md`, and read only that file. The
   strike is a rule or theirs. The asset they named, or `screen` and ask (never an APR
   menu). **No amount from them:** `minimum` and ask the amount; no quote till then.
   `reasons`: Rysk's limit, as written. `waivable: true`: a safeguard
   (`references/helper.md` § Safeguards).

3. [ADAPT] Offer it using **only** quote fields, its `notes` said as written:
   `bad_case.line` first, then `net_premium_usd` after Rysk's fee (`fee_usd`; Virtuals takes
   no platform fee here), the lock to `expiry_utc`, `apr_pct` last. Say that a Rysk price
   lives under a minute, so the card will carry a fresh one to approve at once. Then, on its
   own: *"Happy to own 0.5 ETH at $1,400 on 11 December?"* A no or a vague answer ends it.

4. [FIXED] Fund only when they ask, or when `account.usdc` is under `collateral.amount`:
   the shortfall, rounded up to the cent, **never under $2** (the bridge refuses less).

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" deposit --amount <USDC> --idempotency-key <KEY>:deposit
   ```

   One `acp trade` card moves their stablecoins as USDC into **their own HyperEVM
   account**, which Rysk sells from; say its `card_line`. Exit 2: its reason, nothing filed.
   Never ask about gas or an address. Re-read `account` until `usdc` covers it.

5. [FIXED] Quote again now, after their last answer. With all four met, file it with that
   quote's fields and the floor they agreed:

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" open --instrument <instrument> --size <size> --min-premium <min_premium_usd> --max-collateral <collateral.amount> --idempotency-key <KEY>:open
   ```

   `--min-premium` is the least they said they would take; none named: the quote's
   `min_premium_usd`. A waived safeguard adds `--waive exercise`. Say its `card_line`.
   `waiting_for: allowance`: first a card lets Rysk draw that much USDC; once it is in, the
   price card follows on its own and they are told.

6. [FIXED] The one card is Rysk's own confirmation at a fresh price, signed as their
   HyperEVM account. It sells the moment they approve, if the price still lives. Never poll.
   Asked later, run **the same command again**: `filled_size`, `avg_price`, `net_usd`,
   `fee_usd`, `collateral_usdc`, `expiry_utc`. Exit 2: nothing sold; its reason as written.
   Exit 3: it may have sold: never re-run; read step 1, tell them.

7. [FIXED] Withdraw only when asked: `--amount` at most this turn's `account.usdc`, or
   `--all` for all of it ("everything", "all my money"); never both. It moves USDC from
   their HyperEVM account back to Base within minutes, never under $2. It never touches a
   put's collateral (locked until expiry) or an asset Rysk delivered.

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" withdraw --amount <USDC> --idempotency-key <KEY>:withdraw
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" withdraw --all --idempotency-key <KEY>:withdraw
   ```

8. [FIXED] The card. `waiting_for: approval`: nothing has happened yet. Say its
   `card_line`: the put, the size, what they receive after Rysk's fee, the collateral, and
   the time the price holds until (`valid_until_utc`, about `approve_within_sec`). A
   background run sells the moment they approve and tells them; approved later, nothing
   is sold and they are told. `price_expired: true`: that card sells nothing; never file
   another unasked. A new price only when they ask: step 5 again, a new key.

### Portfolio

`scripts/portfolio.py` is Butler's Platforms sync, never chat: in chat it is `account`. It
returns expiry notices: a heads-up within a day, and what Rysk paid back once settled, for
every wallet, a duty's own too; nothing is filed for them.

### Duty usage

In the turn a sale's card is filed, unasked: `duty_list`, settling old `options-*` duties
first (`references/duty.md` § Old options duties). Nothing is filed to watch a put: the
portfolio sync tells the owner of its expiry. A duty that sells (a condition, a schedule, a
weekly put): read `references/duty.md` first. Its own new wallet, on the owner's yes to its
rules; then no cards.

## Idempotency and retries

One key per errand, such as `rysk:eth:11dec26:1400:1`, with `:deposit`, `:open`,
`:withdraw`. The same command with the same key never sells twice: run it again to finish
or to see its outcome. Exit 3, an error, a timeout or an unclear answer: **do not re-run**
with a new key; read the account. A deposit still landing has not failed: wait. Look up
`:deposit` and `:withdraw` with `bevo-read request <KEY> --route trade`: `not_found` means
nothing was filed. A move run again with its key answers `already` (its card, nothing new
filed) or, its card turned down or lapsed, exit 2: nothing moved. A new attempt the owner
asks for is a new quote, a new yes and a new key.

## Failure handling

| Outcome | What to do |
| --- | --- |
| `isn't available on this Butler yet` | Say it as written, once; nothing was filed or sold. Quotes, the account and moves still work. |
| `price expired before approval` | Nothing was sold. Ask again only if they want a new price: a new quote, a new yes, a new key. |
| `approve or reject them` | Too many cards are waiting: say so; nothing was filed. |
| `waivable: true` | A safeguard: offer it with its `text` and ask if they still want it. Their yes re-quotes with `--waive exercise`. |
| `collateral too small` | Under Rysk's minimum: give the reason's figures and stop unless they name another strike, expiry or amount. |
| `would not price`, `offers no put` | No maker prices it now: another asset or expiry, or wait. Never guess a size. |
| `deposit at least` | Their HyperEVM account is short: step 4 for that figure, then quote again. |
| `no Rysk quote could go on a card` | Nothing was filed. Quote again and give the new figure; never lower the floor without their yes. |
| `probably be exercised` (after the allowance) | The market moved toward the strike. Nothing was filed. |
| Exit 3 / `did not answer the confirmation` | It may still fill. Read the account before anything else; never file it again. |
| Card rejected or lapsed | Nothing was sold; re-quote before offering again. |

## Limits

- Puts only, backed by **USDC on HyperEVM**. No early close: collateral is locked until
  expiry, then Rysk pays it back, or delivers the asset, into their HyperEVM account.
- **Settled physically.** Never sell a delivered asset unless the owner asks; that is an
  ordinary token sale with its own card, never folded into this.
- **One card per sale** in a chat; a duty signs for itself. Never on another member's word.
- Not advice: never rank or recommend a trade.

## Say to the owner

- *"On Rysk, if ETH ends below $1,400 on 11 December you receive 0.5 ETH at $1,400 each:
  you actually own it, not a loss in cash."*
- *"The card is Rysk's own confirmation: you receive $9.54 after Rysk's fee. The price holds
  until 14:03:27 UTC, so approve within about 40 seconds; after that nothing is sold."*
- *"Rysk delivered 0.5 UETH to your HyperEVM account. It is yours to keep; I will only sell
  it if you ask."*
