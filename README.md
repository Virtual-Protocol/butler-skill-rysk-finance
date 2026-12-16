# rysk-finance

The `rysk-finance` skill for [Butler](https://github.com/Virtual-Protocol/butler-skills):
cash-secured puts on [Rysk](https://app.rysk.finance) V12 on HyperEVM, settled physically
(sell a put for income, deposit, check, withdraw), with expiry and settlement notices from the
Platforms sync. This README is for the people maintaining the repo. A butler receives `SKILL.md`,
`references/**/*.md` and `scripts/**/*.py`.

- **Version:** 0.1.0 (`SKILL.md`). What changed in each release: `CHANGELOG.md`.
- **Registry name:** `rysk-finance`. Not listed in the hub's `skills.json` yet.
- **Split from** `options-trading` 2.18.4, which served Derive, Paradex and Rysk from one skill
  through Butler's server (`acp options`). This skill uses no `acp options` command and no
  options route on the server; it fires only when the owner names Rysk.

## Where things live

This skill talks to Rysk's taker API (`wss://v12.rysk.finance/taker`, `/api`) and HyperEVM's RPC
itself. **Butler's server holds no Rysk code on this path.** The rails it uses are generic:

| Rail | Used for |
| --- | --- |
| `bevo-read me`, `assets`, `request` | the wallet and locale, stablecoins to deposit, a card's outcome |
| `acp trade` | deposit (Base to the HyperEVM account) and withdraw (back to Base) |
| `bevo-wallet sign-typed-data` | from chat, the sale's one card: Rysk's `Confirmation` with `--smart-account`; in a duty, the `Confirmation` with `--smart-account --auto-execute`, nothing signed before it |
| `bevo-wallet send-transaction` | the USDC allowance to Rysk's margin pool, sent from the HyperEVM account |
| `bevo-wallet signer` | a duty: whether the owner set every signature to ask first |

No venue credential: Rysk's reads are public and its sales are signed by the wallet. The skill
declares `acp`, as `derive-xyz` and `aster-dex` do, for the moves.

## The taker

Rysk has no account. The taker is the wallet's **HyperEVM smart account** (Alchemy Modular
Account v2, the factory's `getAddressSemiModular(owner, 0)`, the address Butler shows for chain
999 and `bevo-read me` names; `rail.smart_account` works it out locally, and a test pins it to the
factory's own answer for public test accounts). It holds the USDC, signs the allowance (a
sponsored UserOp) and is the address Rysk's contract draws from and settles into. Its ERC-1271
check is what Rysk verifies a taker's signature with.

## A sale from chat: one card

`rysk.py open` checks the put is listed against USDC on HyperEVM, the delta safeguard, the
collateral cap and the account's USDC. When the margin pool's allowance is short it files that
allowance's card first and waits for it (10 minutes, then nothing): no quote is spent waiting.

Once the allowance is in, it asks Rysk for a fresh quote, at most three, and keeps one only if it
is exactly this put, pays at least the agreed floor after `/api/gas`, and has at least
`MIN_CARD_SECONDS_LEFT` (30 s) to live. That quote goes on **one card: Rysk's own `Confirmation`**,
filed with `bevo-wallet sign-typed-data --smart-account`, so the owner signs
the exact payload Rysk receives, as the HyperEVM account. The card's purpose and reading rows
(en/ko/zh, at most 8 rows, label at most 40 and value at most 80 characters, purpose at most 140)
give the real terms: the option, the size, the premium they receive after Rysk's fee, the
collateral, "the price holds until HH:MM:SS UTC" and "approve within about N s". The Butler adds the
"Signs as" fact (the account) and its smart-account warning, and shows every signed field.

A background run (`rail.watch`) reads the card at 1.5 s while the price lives. On a signature it asks
the account's own `isValidSignature`, then sends the confirm only if the quote's `validUntil` is at
least `MIN_QUOTE_SECONDS_LEFT` (10 s) away. Otherwise nothing is sent and the owner is told "the
price expired before approval; nothing sold — ask again for a new price" (en/ko/zh). A rejected card
ends quietly. An unanswered confirm is looked for in Rysk's positions for 30 s, then exit 3, never
sent again. Nothing ever re-quotes or files a new card on its own: a new price is a new ask.

**A card whose price died is not withdrawn.** The Butler offers a skill no way to withdraw a pending
sign card; it expires one left pending after 30 minutes. So the background run stays up to 42
minutes and refuses a signature that comes after the price died, and the card line tells the owner
the deadline. Running the same command again on such a card answers `price_expired: true`.

**The approval window.** Measured read-only on 2026-12-15 (13 quotes on BTC, ETH, HYPE and SOL
puts, a public test taker): Rysk answers a request in 2.9 to 3.7 s (it collects makers' answers
first) and a quote has 34 to 58 s left when it arrives, by maker: about 57 s (BTC, ETH), 42 s (HYPE),
35 s (SOL, some ETH). Less the 10 s margin and a second or two to file the card, the owner has
roughly 20 to 45 s to approve. That works for an owner looking at the app; a push read later sells
nothing.

If the Butler does not know `--smart-account`, has signing as the account switched off
(`SMART_ACCOUNT_SIGNING_OFF`, which only an older server answers) or refuses the request (a refused type, a field limit), the sale
answers "selling on Rysk isn't available on this Butler yet" and nothing is filed. With as many sign
cards already waiting as the Butler allows, nothing is filed and the owner is asked to clear them.
`account` reports what the last sale found (`selling.available`: `true`, `false` with `why`, or
`null` before any sale; kept a day in `$RYSK_FINANCE_HOME/signing.json`).

## A sale from a duty's own wallet

No card, and nothing signed before the sale: the duty's own run decided it, and the wallet signing
the `Confirmation` at once is the check. `open` checks the same as from chat, and when the margin
pool's allowance is short sends it from the duty's wallet (`--auto-execute`) and answers
`waiting_for: allowance`; the same command again (within 10 minutes) carries on. Then it asks for at
most three fresh quotes inside the bounds (the put, its size, the least premium, the collateral),
has the wallet sign the `Confirmation` with `bevo-wallet sign-typed-data --smart-account
--auto-execute`, asks `isValidSignature` and confirms.

Whether that signs at once or files a card is the server's who-asks rule. Where it files a card (the
duty paused or not armed, or the Butler set to ask before sends), for the allowance or the
`Confirmation`, the sale stops: "this duty cannot sell now", naming the reason code when the answer
carries one, and the owner is told to reject that card. The skill never reads that card again and no
background run waits on it, the key ends so the same command again files nothing, and a
`Confirmation`'s quote dies within a minute anyway: a late signature is never sent to Rysk. When the
signer read already says the Butler asks before sends (`butlerSendsAsk`), nothing is filed at all.
An allowance approved late on such a card lets the margin pool draw one sale's collateral and moves
no money.

## Open before release

- **Selling needs the Butler to sign as the HyperEVM account** (`--smart-account`, behind a flag on
  the server, with a field limit that lets `Confirmation`'s 17 fields through). Until it is on, every
  sale answers "isn't available on this Butler yet" with nothing filed (above). Once it is on, sell
  one small put on staging from a chat (approve in time, and once too late) and from a duty's own
  wallet, and look at the card with 17 fields and 8 reading rows on a real phone.
- **Allowance overlap with options-trading.** Both approve exactly one sale's collateral to the
  margin pool, so a sale on one path during a sale on the other can fail with nothing sold. It ends
  when options-trading stops selling on Rysk (2.19.0).
- Allowance left after a sale that did not fill is kept for the next sale, not revoked (a revoke
  from the main wallet is another card). `account.approvedToRyskUsd` shows it.
- A `rysk-put-seller` template (sell on a rule from a duty's own wallet) is a follow-up; the shape
  is in `references/duty.md`.
- **No copy trading yet** (`metadata.butler.copy`): a follow-up, after selling is live.
- Card and note text in en/ko/zh is the skill's own; have a native speaker read the ko and zh, and
  file one real card per language on staging.

## Moving from options-trading

Both skills run side by side until options-trading is de-listed. Nothing here writes what the old
path reads: state lives in `$RYSK_FINANCE_HOME` (`~/.rysk-finance`), never `~/.options-trading`,
and no server row or route is touched.

- **Same taker.** The old rail sold from the main wallet's HyperEVM account; so does this skill,
  so every old put, its collateral and any delivered asset shows in `account` and the Platforms
  row. Free USDC is the account's balance; collateral backing
  a put is already in Rysk's margin pool and is never counted again. Nothing moves out of the
  account except the owner's own `withdraw`.
- **Other wallets.** In a chat every card is the main wallet's, so `--wallet` is refused for
  anything but `account` unless `--auto-execute` runs it in that wallet's own duty. The old rail
  had no Rysk account for a Butler wallet, so no old duty wallet holds Rysk money; if one ever does, it settles back into that wallet at expiry and
  its own withdraw-all sweeps it: never written off.
- **Old duties** (`references/duty.md` § Old options duties): `options-lifecycle` and
  `options-account` are deleted without asking; any other options duty is asked about first, and
  no new duty acts on a put an old one acts on.

## Duties

- **No watch duty.** The portfolio sync returns expiry notices for every wallet it reads: a
  heads-up within a day of a put's expiry and what Rysk paid back once settled (`settled[]`,
  Rysk's own record), each once, in en, ko and zh, with `placedFrom` when a sale recorded it.
  The sync skips one a duty reports itself (`REPORTS_OWN_POSITIONS`, `REPORTS_POSITIONS`).
- **Deleting a duty** (`scripts/venue.py`): `precheck` lists each unsettled put, not closable;
  `withdraw` keeps each with its reason and moves nothing. The wallet's free USDC is not Rysk's: it
  sits in the wallet's own HyperEVM account (`freeUsd` is 0 here), which Butler's own wallet read
  counts and its withdraw-all sweeps (on HyperEVM it reads and sends from the smart account). A put
  kept at teardown settles into the same account at expiry.

## The platforms row

`scripts/portfolio.py` (`portfolio/v1`, keyless, no `bevo-*`): `valueUsd` is each unsettled put
at the outcome it would settle to (settlement price once Rysk has one, spot before); free
HyperEVM USDC is left out (the wallet view counts it). Each put's `APR` detail is Rysk's own
`apr` (premium over collateral, a year, from `createdAt` to expiry; checked against a live row),
worked out the same way when Rysk leaves it out. Never sold on Rysk: `not_used`. This sync
is the only writer of the `app.rysk.finance` row.

Between hourly syncs the Butler refreshes the row itself, 8 s after a chat command or a duty's
note that runs this skill. What it cannot see happens after the command returned, and only that is
refreshed here (`bevo-platforms sync --venue rysk-finance --wallet <wallet>`, in the background,
never failing the command):

- the background run that carries out an approved sale, 15 s after it is done (or may have sold:
  exit 3), once Rysk lists it. Never on a replay.
- one balance watcher per wallet, its baseline in memory: a deposit until it lands in the HyperEVM
  account (against the USDC held when it was filed, so one that lands before the first read still
  refreshes; no longer once its card is turned down, at most 2 hours), and once 1 h and 6 h after
  each held put's expiry (registered by sales and by every `account` read).

Outside a Butler (no `bevo-platforms` on `PATH`) nothing is run. Its only file is the watcher's
plan, removed when it stops.

## Money in transit

| Flow | Sent by | Normally takes | How the skill knows it landed |
| --- | --- | --- | --- |
| Deposit (the wallet's USDC bridged from Base to its own HyperEVM account) | `rysk.py deposit`, one card in chat; a duty's own run through `rysk.py ready` (`acp trade`, hands-free) | within minutes | the balance watcher (`rail.watch_balance`) reads the account's USDC on HyperEVM against what it held when the deposit was filed, for up to 2 hours; `ready` answers `ready` once the account holds the collateral |
| Withdrawal (USDC from the HyperEVM account back to the wallet on Base) | `rysk.py withdraw`, one card in chat (`acp trade`). The teardown's `venue.py withdraw` moves no cash: the HyperEVM account is the wallet's own | within minutes | Butler's record of that trade (`bevo-read request <key>`): filled or failed |
| Settlement (a put's collateral, or the asset, paid back into the HyperEVM account at expiry) | Rysk, after the put expires | within hours of expiry | the balance watcher reads the account 1 and 6 hours after each expiry; Rysk's own record of the put (`settlementCollateralPayout`, `settled[]`) says what it paid |

## Testing

```sh
python3 -B -m unittest discover -s tests          # every test runs on a clock set to the fixtures' date
BEVO_PY=<the Butler runtime's bevo.py> python3 -B -m unittest test_rail -v   # from tests/
python3 scripts/validate.py --standalone <this dir>    # from a butler-skills export
python3 scripts/rysk.py markets
python3 scripts/rysk.py quote --asset ETH --collateral 750 --tenor weekly
python3 scripts/portfolio.py --address <wallet>
```

`SKILL.md`'s body is capped at 12,000 characters and its description at 200.

## Releasing

1. Bump `version` in `SKILL.md` and add the `CHANGELOG.md` entry.
2. Merge to `main` and tag `vX.Y.Z`.
3. In `butler-skills`, point `skills.json` (`rysk-finance`) at the new tag.

## Secret scan

Every commit runs `.githooks/secret-scan.sh` (enable it once with `git config core.hooksPath .githooks`; needs `brew install gitleaks`), and CI runs the same check on every push and PR. It blocks credential files, provider tokens, wallet private keys for any chain and seed phrases. What it checks: `.githooks/secret-scan.sh` and `.gitleaks.toml`.

## Layout

```
SKILL.md                    the procedure a butler follows
references/
  selling.md                what to say and ask for a sale
  account.md                the account, settlement, options-trading puts, a duty's wallet
  helper.md                 the helper's reads, fields and safeguards
  venue.md                  Rysk's facts, funding, settling
  duty.md                   old options duties, and a duty that sells
scripts/
  rysk.py                   the one entry point: reads, account, open, deposit, withdraw, ready
  quote.py, account.py      quotes and market reads; the account read
  client.py                 Rysk's socket and HTTP API, the Confirmation
  rail.py                   Butler's commands, HyperEVM, EIP-712, the approval card, refreshes
  portfolio.py              the hourly platforms sync, and the expiry notices it returns
  venue.py                  a duty wallet's teardown
```
