# Changelog

## 0.1.0

The Rysk half of `options-trading` 2.18.4 as a skill of its own, built like `derive-xyz`, with
what Butler's server did for Rysk now done by the skill.

- **One entry point.** `scripts/rysk.py <command>`: reads (`markets`, `chain`, `screen`,
  `minimum`, `quote`, `ticker`, `settlement`), `account`, `open`, `deposit`, `withdraw`,
  `ready`. No `acp options`, no `/options/*` route.
- **The taker is the wallet's HyperEVM smart account**, worked out locally as Butler's server does;
  puts sold earlier through options-trading show with no step on the owner's part.
- **The sale is two runs behind a `VenueAction` card** (tag `rysk`): the card approves bounds,
  and the sale is quoted afresh at approval, at most three quotes, signed hands-free and checked
  by the account's own `isValidSignature` before it reaches Rysk. Off until Butler can sign as
  the smart account (README "Open before release").
- **Card words in en, ko and zh**: the summary, every reading row and the purpose.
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
- **Template `rysk-lifecycle`** from `options-lifecycle@13`, Rysk only.
- Dropped from options-trading's Rysk path: `--pay-with` (USDC on HyperEVM is the one
  collateral), the first-time quiz, and the `positions --address` listing (`account` shows it).
- **The lifecycle duty is filed with the first trade's card**, in that turn, when no live one
  watches the account: a trade is confirmed by a background run, after the turn has ended.
- **Every duty notice is a named note in the owner's language**, with a lock-screen line that
  says what happened. The words live in the template's `recipe.json` `notes` and are
  translated where the duty runs; the values (the option's venue name, prices, sizes, wallet
  labels) are not. A part whose value is unknown is left out, not guessed.
