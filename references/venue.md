# Rysk: the facts

Rysk V12 (`app.rysk.finance`) is an options RFQ venue on HyperEVM (chain 999). A taker asks
(`request`), market makers answer with a signed quote, and the taker sells by signing Rysk's
EIP-712 `Confirmation` of one quote (`confirm`); Rysk's operator then settles it on-chain.

| Fact | Value |
| --- | --- |
| Chain | HyperEVM, 999 |
| Collateral this skill sells on | Circle USDC on HyperEVM (`collateral.address` in a quote or `account`) |
| Settlement contract | Rysk's own, the `Confirmation`'s EIP-712 domain (`rysk` / `0.0.0`) |
| Margin pool | where a put's collateral sits until expiry; the sale's allowance card names it |
| Taker | the wallet's HyperEVM smart account (Modular Account v2), which signs by ERC-1271 |
| Quote life | each maker sets `validUntil`; 38 to 60 s measured |
| Expiry | 08:00 UTC on the listed day |
| Settlement | physical: below the strike the asset is delivered; near it, the maker chooses whether to exercise |
| Fee | Rysk's execution fee from `/api/gas` (0 for the sales measured); no Virtuals platform fee |
| Pace | Rysk refuses more than one socket request per 100 ms from an address; the helper paces itself |
| Minimum size | per asset, not published: ETH 0.5 measured 2026-12-07, SOL 10 |

## Funding

There is no Rysk account to fund: a deposit moves USDC into the owner's own HyperEVM account
(`acp trade` from Base, gathering from their other chains when Base is short), and a withdrawal
moves it back to Base. Both are one card, never under $2 (the bridge's minimum), and land within
minutes. Nothing is set aside for Rysk until a sale locks it, so USDC there is the owner's to
move at any time.

The sale itself files the card that lets Rysk's margin pool draw the put's collateral (a
sponsored send from the HyperEVM account), only when what it already allows is short, and
before the price card.

## Settling

At expiry Rysk pays each put out into the HyperEVM account: the collateral back above the
strike, the asset (Rysk's token for it) below. `account` shows what came back
(`settled[].received`) for 14 days.
