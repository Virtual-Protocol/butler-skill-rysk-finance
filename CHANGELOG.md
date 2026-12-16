# Changelog

## 0.1.0

The Rysk half of `options-trading` 2.18.4 as a skill of its own, built like `derive-xyz`, with
what Butler's server did for Rysk now done by the skill.

- **One entry point.** `scripts/rysk.py <command>`: reads (`markets`, `chain`, `screen`,
  `minimum`, `quote`, `ticker`, `settlement`), `account`, `open`, `deposit`, `withdraw`,
  `ready`. No `acp options`, no `/options/*` route.
- **Which wallet signs is said with `--wallet <id>`**, the one flag Butler names a wallet with: a
  duty's own wallet by the id `bevo-wallet list` gives its address (`bevo-wallet signer` is asked to
  expect it); a chat names none, and Butler signs with the main wallet. In a duty's run a sale that
  names no wallet signs nothing.
- **The taker is the wallet's HyperEVM smart account**, worked out locally (the MAv2 factory's
  CREATE2 address); puts sold earlier through options-trading show with no step on the owner's part.
- **A sale from chat is one card: Rysk's own `Confirmation`**, signed as the HyperEVM account
  (`bevo-wallet sign-typed-data --smart-account`). When the margin pool's allowance is short, its
  card comes first and no quote is asked for until it is in. Then a fresh quote of exactly this
  put, paying at least the agreed floor after Rysk's fee and with at least 30 s to live, goes on
  the card; its purpose and reading rows (en/ko/zh, within the card's limits with the longest real
  values) give the option, size, premium received after `/api/gas`, collateral, and the time the
  price holds until. A background run sends it the moment the owner approves, after the account's
  own `isValidSignature`, only while the quote has 10 s left; approved later, nothing is sent and
  the owner is told "the price expired before approval; nothing sold — ask again for a new price".
  Nothing re-quotes or files a new card by itself. The Butler offers no way to withdraw a card whose
  price died, so the background run stays until the card's own 30 minutes are up to refuse a late
  signature.
- **Selling is always tried.** A Butler that does not know `--smart-account`, has it switched off
  (`SMART_ACCOUNT_SIGNING_OFF`, from an older server) or refuses the `Confirmation` answers "selling on Rysk isn't
  available on this Butler yet" with nothing filed. `account` reports what the last sale found
  (`selling.available`).
- **A duty's own wallet sells with no card**: nothing is signed before the sale; it sends the
  allowance when short, then signs the `Confirmation` at once with `--smart-account --auto-execute`,
  at most three quotes inside the bounds, each checked by `isValidSignature` before it reaches Rysk.
  Where the server files a card instead (the duty paused or not armed, or the Butler set to ask
  before sends), the duty cannot sell now: it waits on nothing, tells the owner to reject the card,
  and never sends a late signature. The duty's own `VenueAction` approval and the `SigningCheck`
  probe are gone, and so is `--hands-free-only` and its `SIGN_WOULD_ASK` answer.
- **Card words in en, ko and zh**: the purpose and every reading row.
- **The background run's notes in en, ko and zh**: the price card filed after the allowance, the
  sale, the price expired before approval, may-have-sold, nothing sold and could-not-finish.
- **Deposit and withdraw are `acp trade` moves** between Base and the HyperEVM account, never
  under $2; `withdraw` takes exactly one of `--amount` and `--all`, `--all` to USDC's 6 decimals.
- **`ready`**, a duty's resumable setup: one deposit to its own account, then `ready`.
- `--wallet` acts for another Butler wallet only inside that wallet's own duty; a chat reads it.
- **`scripts/portfolio.py`** answers the platforms sync keylessly; **`scripts/venue.py`** lists
  unsettled puts at teardown and moves nothing.
- **Each sale on the Platforms row carries its APR** (`APR`, e.g. `20.87%`): Rysk's own `apr` on the
  position, else the premium over the collateral a year from the sale to expiry, as Rysk works it
  out. Simple, not compounded, and fixed at the sale; it leaves out what assignment would cost.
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
- **The bad case says what a 25% fall really does.** A fall that stays above the strike delivers
  nothing: the line says so, and where delivery starts. Below the strike it gives what the owner
  would hold and how far under what they paid, or that the premium covers it; never a negative
  loss.
- **A deposit or withdrawal run again with its key reads the ledger first.** Its card turned down,
  lapsed or failed: exit 2, nothing moved, a new one is a new key. Still waiting or done: `already`,
  with nothing new filed. The server answers a repeated key with the card it first filed, even after
  the owner turned it down, so that answer alone said the card was waiting.
