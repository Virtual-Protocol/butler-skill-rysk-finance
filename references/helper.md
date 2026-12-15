# The helper's reads, lines and fields

`scripts/rysk.py`, run in place. It loads `scripts/quote.py` (quotes and market reads),
`scripts/account.py` (the account read), `scripts/client.py` (Rysk's API) and `scripts/rail.py`
(Butler's commands, the card); never run those on their own. Reads are keyless: Rysk's inventory, its makers' quotes and
its positions are public. Rysk is RFQ over a socket; there is no order book, so a price only
ever exists as a maker's quote, alive about a minute.

## Markets and chains

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" markets
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" chain --asset ETH --tenor weekly
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" chain --asset ETH --expiry 2026-12-11
```

`markets` is one row per asset Rysk lists: `usdc_puts` (puts it takes USDC on HyperEVM for;
0 means none this skill can sell), `expiries`, `spot_usd`. `chain` is one expiry's puts on one
asset, one row each: `instrument`, `strike`, `index_price`, `pct_otm`, `delta`. No prices.

## The quote, field by field

| Field | Means |
| --- | --- |
| `instrument` | Rysk's fields as one name, e.g. `ETH-11DEC26-1400-P`; passed to `--instrument` as is |
| `strike`, `expiry_utc`, `days_to_expiry` | the price and the instant the put turns on |
| `size` | units of the asset; passed to `--size` as is |
| `collateral.amount` | the USDC the put locks; passed to `--max-collateral` |
| `premium_usd` | the maker's price per unit times the size, before Rysk's fee |
| `fee_usd` | Rysk's execution fee (`/api/gas`); `null` when it could not be read |
| `net_premium_usd` | what the owner receives: `premium_usd` less `fee_usd` |
| `min_premium_usd` | 95% of `net_premium_usd`, down to the cent; `--min-premium` unless they named a floor |
| `apr_pct` | the net premium over the collateral, a year: "if you kept doing this" |
| `breakeven` | the strike less the premium per unit |
| `bad_case` | at a 25% fall: `price`, `loss_usd` (premium counted) and `line`, said as written |
| `valid_for_seconds` | what the maker's quote has left; for choosing, never for acting on |

An amount under Rysk's minimum is `tradeable: false`, `size` 0 and `min_size`, with the
`collateral too small` reason naming what it needs, and what the day's lowest strike needs.
`screen` skips that search and says only that Rysk would not price the amount.

## Safeguards

| id | Held when | Waive |
| --- | --- | --- |
| `exercise` | the put's delta is past 0.35: it will probably be exercised, a likely purchase rather than idle cash earning | offer it with its `text`; on their yes, quote with `--waive exercise` and file `open` with `--waive exercise` |

The sale checks it again before the price card when the allowance card came first, and a
duty before each sale: a put that moved past 0.35 is not sold unless it was waived. Notes (`apr_pct` under 4%, an amount that
does not land exactly, a fee that could not be read) are said, never stopping it.

## Ticker and settlement

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" ticker --instrument ETH-11DEC26-1400-P
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" settlement --instrument ETH-11DEC26-1400-P
```

`ticker`'s `index` is Rysk's spot for the asset; `mark`, `bid` and `ask` are always null.
`settlement`'s `price` is what Rysk settled that expiry at, `null` until it has a verified one.

Exit codes: `0` read, `1` Rysk or HyperEVM could not be read, `2` refused (a name Rysk does not
list, a strike or day it does not have: the reason names what it has).
