# rysk-finance

The `rysk-finance` skill for [Butler](https://github.com/Virtual-Protocol/butler-skills):
cash-secured puts on [Rysk](https://app.rysk.finance) V12 on HyperEVM, settled physically
(sell a put for income, deposit, check, withdraw), and a duty that watches every put to its
outcome. This README is for the people maintaining the repo. A butler receives `SKILL.md`,
`references/**/*.md` and `scripts/**/*.py`.

- **Version:** 0.1.0 (`SKILL.md`). What changed in each release: `CHANGELOG.md`.
- **Registry name:** `rysk-finance`. Not listed in the hub's `skills.json` yet.
- **Split from** `options-trading` 2.18.4, which served Derive, Paradex and Rysk from one skill
  through Butler's server (`acp options`). This skill uses no `acp options` command and no
  `/options/*` route; it fires only when the owner names Rysk.

## Where things live

This skill talks to Rysk's taker API (`wss://v12.rysk.finance/taker`, `/api`) and HyperEVM's RPC
itself. **Butler's server holds no Rysk code on this path.** The rails it uses are generic:

| Rail | Used for |
| --- | --- |
| `bevo-read me`, `assets`, `request` | the wallet and locale, stablecoins to deposit, a card's outcome |
| `acp trade` | deposit (Base to the HyperEVM account) and withdraw (back to Base) |
| `bevo-wallet sign-typed-data` | the owner's approval card (`VenueAction`), and Rysk's `Confirmation` hands-free |
| `bevo-wallet send-transaction` | the USDC allowance to Rysk's margin pool, sent from the HyperEVM account |
| `bevo-wallet signer` | whether the wallet in play signs typed data at once |

No venue credential: Rysk's reads are public and its sales are signed by the wallet. The skill
declares `acp`, as `derive-xyz` and `aster-dex` do, for the moves.

## The taker

Rysk has no account. The taker is the wallet's **HyperEVM smart account** (Alchemy Modular
Account v2, the address Butler's server derives; `rail.smart_account` is
the same CREATE2, pinned by a test). It holds the USDC, signs the
allowance (a sponsored UserOp) and is the address Rysk's contract draws from and settles into.
Its ERC-1271 check is what Rysk verifies a taker's signature with.

## A sale

Two runs of `rysk.py open`. Run 1 checks the put is listed against USDC on HyperEVM, the delta
safeguard, the collateral cap and the account's USDC, files the allowance card when the margin
pool's allowance is short, and files the `VenueAction` card (domain `Rysk`, chain 8453,
`verifyingContract` `0x` + 32 zeros + `7279736b`, "rysk"; summary, reading and purpose in
en/ko/zh). Run 2 (the background run, the moment both are approved) asks Rysk for at most three
fresh quotes, keeps one only if it is the exact put, alive at least 10 s and pays at least the
floor after `/api/gas`, has the wallet sign the `Confirmation` hands-free, asks the account's
own `isValidSignature` before sending anything, and confirms. An unanswered confirm is looked
for in Rysk's positions for 30 s, then exit 3, never sent again.

## Open before release

- **Selling needs a server change (the signing path).** Rysk's taker is the HyperEVM smart
  account, which signs only by ERC-1271 over `ReplaySafeHash(digest)` under its own domain.
  Today `bevo-wallet sign-typed-data` signs as the EOA, refuses that envelope by name
  and caps a type at 12 fields (`Confirmation` has 17). The EOA cannot be the
  taker either: on HyperEVM every send goes from the smart account (no gas, no allowance from the
  EOA), and a `Permit` is refused. So `open` is off (`ACCOUNT_SIGNING`, env
  `RYSK_FINANCE_ACCOUNT_SIGNING=1` for tests) and refuses before any card. What it needs, generic,
  in Butler's server and `bevo-wallet`: sign a skill's typed data **as the wallet's own smart account**
  (`--as-account`, the flag the skill already sends): run every typed-data check on the inner
  request (verifyingContract not one of the owner's accounts, no refused type), build the
  `ReplaySafeHash` wrapper and the MAv2 `0x0000000000ff00` prefix itself, verify with
  `isValidSignature`, hands-free under the same rules as typed data (wallet[1] with `autoExecute`,
  or a live duty's own wallet), plus a field limit that lets `Confirmation`'s 17 flat fields
  through for a skill's request. A card would be too late: a quote lives 38 to 60 s. This is the
  one place an envelope would be signed, so it is an owner and architect decision, not a skill one.
- **Platforms rows.** Butler's own options code writes an `app.rysk.finance` row keyed by
  the main wallet (after an `acp options` card, and the old
  `options-account` duty). This skill's sync writes the same host and account. Derive has
  a switch to retire the server's rows; Rysk needs the same switch before
  listing, or the two writers alternate.
- **Allowance overlap with options-trading.** Both paths approve exactly a sale's collateral to
  the margin pool. A sale on one path while the other is mid-sale overwrites the allowance; the
  other sale then fails with nothing sold (never a loss), and options-trading's revoke after a
  failed sale can zero this skill's allowance (its sale then answers "lets Rysk draw only 0").
- Allowance left after a sale that did not fill is kept for the next sale, not revoked (a revoke
  from the main wallet is another card). `account.approvedToRyskUsd` shows it.
- `venue.py` treats free HyperEVM USDC as the wallet's own (Butler's withdraw-all sweeps smart
  account chains); check at L3 that a duty wallet's HyperEVM USDC is swept.
- A `rysk-put-seller` template (sell on a rule from a duty's own wallet) waits on selling; the
  shape is in `references/duty.md`.
- Card text in en/ko/zh is the skill's own; file one real card per language on staging.

## Moving from options-trading

Both skills run side by side until options-trading is de-listed. Nothing here writes what the old
path reads: state lives in `$RYSK_FINANCE_HOME` (`~/.rysk-finance`), never `~/.options-trading`,
and no server row or route is touched.

- **Same taker.** The old rail sold from the main wallet's HyperEVM account
  ; so does this skill, so every old put, its collateral and any delivered asset
  shows in `account` and the Platforms row. Free USDC is the account's balance; collateral backing
  a put is already in Rysk's margin pool and is never counted again. Nothing moves out of the
  account except the owner's own `withdraw`.
- **Other wallets.** In a chat every card is the main wallet's, so `--wallet` is refused for
  anything but `account` unless `--auto-execute` runs it in that wallet's own duty. The old rail
  had no Rysk account for a Butler wallet, so no old
  duty wallet holds Rysk money; if one ever does, it settles back into that wallet at expiry and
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
  `withdraw` keeps each with its reason and moves nothing.

## The platforms row

`scripts/portfolio.py` (`portfolio/v1`, keyless, no `bevo-*`): `valueUsd` is each unsettled put
at the outcome it would settle to (settlement price once Rysk has one, spot before), as
the old rail's worth; free HyperEVM USDC is left out (the wallet view counts it). Never
sold on Rysk: `not_used`.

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

## Testing

```sh
python3 -B -m unittest discover -s tests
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
