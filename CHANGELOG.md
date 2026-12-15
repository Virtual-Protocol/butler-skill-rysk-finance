# Changelog

## 0.1.0

The Rysk half of `options-trading` 2.18.4 as a skill of its own, built like `derive-xyz`, with
what Butler's server did for Rysk now done by the skill.

- **One entry point.** `scripts/rysk.py <command>`: reads (`markets`, `chain`, `screen`,
  `minimum`, `quote`, `ticker`, `settlement`), `account`, `open`, `deposit`, `withdraw`,
  `ready`. No `acp options`, no `/options/*` route.
- **The taker is the wallet's HyperEVM smart account**, worked out locally (the MAv2 factory's
  CREATE2 address); puts sold earlier through options-trading show with no step on the owner's part.
- **The sale is two runs behind a `VenueAction` card** (tag `rysk`): the card approves bounds,
  and the sale is quoted afresh at approval, at most three quotes, signed hands-free and checked
  by the account's own `isValidSignature` before it reaches Rysk.
- **Selling is always tried, and stops cleanly where the Butler cannot sign as the account.**
  Before any card, `open` has the Butler sign a check as the HyperEVM account
  (`bevo-wallet sign-typed-data --auto-execute --smart-account --hands-free-only`, typed data that
  approves nothing). Where the Butler would ask first (a chat) it files nothing and the sale answers
  "selling on Rysk from chat isn't available on this Butler yet ... A duty can sell from its own
  wallet". An older Butler, the feature switched off, a refused request or a card instead of a
  signature answers "selling on Rysk isn't available on this Butler yet" with nothing filed; a
  refused `Confirmation` sells nothing, and the `Confirmation` is asked hands-free-only too. The skill never builds an envelope. `account` reports what the last
  check found (`selling.available`).
- **Card words in en, ko and zh**: the summary, every reading row and the purpose. The summary names
  the put only (the least premium is its own row), so every row fits the card's 80 characters with
  the longest real values.
- **The background run's notes in en, ko and zh**: the sale, may-have-sold, nothing sold and
  could-not-finish.
- **Deposit and withdraw are `acp trade` moves** between Base and the HyperEVM account, never
  under $2; `withdraw` takes exactly one of `--amount` and `--all`, `--all` to USDC's 6 decimals.
- **`ready`**, a duty's resumable setup: one deposit to its own account, then `ready`.
- `--wallet` acts for another Butler wallet only inside that wallet's own duty; a chat reads it.
- **`scripts/portfolio.py`** answers the platforms sync keylessly; **`scripts/venue.py`** lists
  unsettled puts at teardown and moves nothing.
- **The Platforms row is refreshed for what the Butler cannot see.** The Butler syncs 8 s after a
  chat command or a duty note that runs this skill; the skill adds the background run that carries
  out an approved sale (15 s after, once Rysk lists it) and a balance watcher per wallet for a
  deposit landing in the HyperEVM account and each put settling after its expiry. No state file is
  kept for comparing reads.
- **Every answer carries `ok`**; a refusal is `{ok: false, error}` on stdout too.
- **Rysk's pace** (one request per 100 ms) is kept, and sizes are sent as exact integers.
- Dropped from options-trading's Rysk path: `--pay-with` (USDC on HyperEVM is the one
  collateral), the first-time quiz, and the `positions --address` listing (`account` shows it).
- **Expiry notices come from the portfolio sync; there is no watch duty.** `scripts/portfolio.py`
  returns `notices`, a heads-up within a day of a put's expiry (from the put's own spot) and the
  outcome once Rysk settled it (from `settled[]`, what Rysk paid back: USDC, or the asset when
  assigned), each once, in en, ko and zh, and `awakeUntil`, seven hours past the latest expiry
  held. A part whose value is unknown is left out, not guessed. A sale records where it was
  placed from (`placedFrom`, a file per wallet and option under `BEVO_SKILL_DATA_DIR`), and its
  notices carry it. `BEVO_NOTICE_PREVIEW=1` previews them on staging. The old
  `options-lifecycle@13` wording moved here; its "no settlement yet" note is dropped.
