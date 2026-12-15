# Selling a put on Rysk

A sale is one **cash-secured put**, sold to a Rysk market maker and **fully collateralised**
in USDC on HyperEVM (strike x size): the owner agrees to buy the asset at the strike if it
ends below it, and keeps the premium either way. Rysk **settles physically**: below the
strike the owner receives the asset itself, as Rysk's token for it (UETH for ETH, USOL for
SOL) in their HyperEVM account.

This is not lending and not a vault. The owner is selling someone else insurance and keeping
the fee. The premium is certain. What they own at expiry is not.

## The quote

A sale reads this file only. No amount from them: `minimum`, say what it needs, and ask. No
asset named: `screen`, name the ones that are `tradeable`, and ask.

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" minimum --asset ETH
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" screen --collateral 1000
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" quote --asset ETH --collateral 1000
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" quote --asset ETH --collateral 1000 --tenor weekly
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" quote --asset ETH --collateral 1000 --delta 0.20
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" quote --asset ETH --collateral 1000 --expiry 2026-12-11 --strike 1400
```

The strike is the rule's (10% below today's price, the expiry nearest a month out) unless they
named one. `--tenor weekly` is the expiry nearest 7 days; `quarterly` nearest 90. Every quote
carries `tradeable`, `reasons` (Rysk's own limit: nothing can be filed), `safeguards`
(`waivable: true`: held until their yes, then quoted again with `--waive exercise`) and
`notes` (said as written, never stopping it).

## Does it fit?

- **Would they buy the dip?** A put fits idle USDC whose owner would happily own the asset
  lower. If not, or they want to earn on an asset they hold, there is nothing here: say so
  and stop.
- **Which asset is theirs to name.** `screen` says which assets Rysk prices today; it is not
  a menu. Never lay out APRs side by side. If more than one is `tradeable`, name them and ask
  which they would happily own lower, then quote that one.
- **How much is theirs to name.** No amount yet: quote nothing. `minimum` says the least a
  maker prices, at the rule's strike and at the day's lowest strike; say those and ask.
- **Rysk's sizes step per asset** and are not published: a round amount rarely lands exactly
  (a `note` says how much goes to work), and a small one can be under the minimum (`collateral
  too small` names the least and what it needs). Never guess a size.
- **A strike or day they named** goes in as `--strike` and `--expiry` (`YYYY-MM-DD`, UTC),
  never a rule that lands near it. A refusal lists the strikes or days Rysk has: say those
  and ask.
- **No way out early.** The collateral is locked until expiry. Rysk has no buy-back.

## The one yes

One question decides a sale, every time: the ownership question, asked after the offer. Their
plain yes to it is the yes to file: quote again (SKILL.md step 5) and file. A no or a vague
answer ends it. Never ask anything before quoting, and never add "Clear?" questions.

## The shape

In this order, from the quote's fields only:

1. **The bad case**, `bad_case.line` as written: what they would hold, and how far under what
   they paid, if the asset fell 25%.
2. **What they get:** `net_premium_usd` after Rysk's fee (`fee_usd`); "no Virtuals platform
   fee". The collateral, `collateral.amount` USDC, is locked until `expiry_utc`.
3. **The yield**, last: `apr_pct` a year, "if you kept doing this".
4. **The card:** a Rysk price lives under a minute (`valid_for_seconds`), so the card
   carries a fresh one, Rysk's own confirmation, to approve at once; approved late, nothing
   is sold. It is filed only if it still pays at least the floor, `min_premium_usd` unless
   they name another.
5. **The question**, alone: *"Happy to own 0.5 ETH at $1,400 on 11 December?"*

## Filing

SKILL.md step 5's `open` line, with this quote's `instrument`, `size` and `collateral.amount`,
and the floor they agreed. The first sale for that much collateral first files a card that
lets Rysk's margin pool draw it from their HyperEVM account; the price card follows once it is
approved. Later sales that fit inside what is already allowed file the price card only.

## Say to the owner

- *"If ETH falls 25% to $1,126 you would receive 0.5 ETH at $1,400 each, worth $563, about
  $127 less than you paid after the premium."*
- *"You receive $9.66 now, after Rysk's fee of $0.00; no Virtuals fee. $700 of your USDC is
  locked until 11 December 08:00 UTC."*
- *"That is about 127% a year if you kept doing this."*
