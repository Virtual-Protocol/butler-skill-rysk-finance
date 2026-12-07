# Changelog

A template takes its skill's version (`rysk-lifecycle@<rysk-finance version>`).

## rysk-finance 0.1.0

- **From options-trading's `options-lifecycle@13`, Rysk only.** Reads go through the
  rysk-finance skill's `rysk.py account` in `RYSK_SCRIPTS`; the outcome is what Rysk's own list
  says it paid back (`settled[].received`), the USDC or the delivered asset.
- Puts sold earlier through options-trading sit in the same HyperEVM account and are watched
  with no step on the owner's part.
- Butler wallets are found by their Rysk Platforms row.
