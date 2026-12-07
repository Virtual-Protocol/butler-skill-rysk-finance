# rysk-lifecycle

Watches **every Rysk put the owner has sold** to its outcome: in the main wallet's HyperEVM account (puts sold earlier through options-trading included) and in every Butler wallet's own. One duty per owner, with nothing to set. The rysk-finance skill files it once, after the first confirmed sale, never per sale, and replaces an old `options-lifecycle`.

## How it is filed

`{"recipe": "rysk-lifecycle", "movesFunds": false, "title": "Rysk puts to expiry", "triggers": [{"kind": "timer", "intervalSeconds": 900}]}`, with `params` only `RYSK_SCRIPTS`.

## What it does

| When | The owner gets |
| --- | --- |
| every run | nothing: it reads each account's puts (`rysk.py account`) |
| `HEADS_UP_HOURS` before expiry, once | where the asset is on Rysk's spot, and whether the put leans toward delivery |
| once Rysk settles it | what Rysk paid back, from its own list: the USDC, or the asset itself (delivered) |

**Where it looks.** The main wallet with `rysk.py account`; a Butler wallet's own account is found by its Rysk Platforms row (`app.rysk.finance`, written by the skill's portfolio sync), matched by address in `/wallets`, and read with `rysk.py account --wallet <address>`.

## What it will not do

- **Spend anything.** It runs no command that moves money.
- **Guess an outcome.** Near the strike the maker chooses whether to exercise, so it says only what Rysk paid back. Not settled 6 hours after expiry: it says so once and keeps watching.
- **Sell a delivered asset.** That is the owner's to ask for.
- **Finish.** With nothing held it idles and picks up the next sale by itself.

## Settings

| Name | Unit | Means |
| --- | --- | --- |
| `HEADS_UP_HOURS` | hours, default `24` | how long before expiry each heads-up is sent |
| `RYSK_SCRIPTS` | path | the skill's scripts folder |

## Trigger

`{"kind": "timer", "intervalSeconds": 900}`.
