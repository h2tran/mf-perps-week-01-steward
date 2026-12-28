# Meridian Perp Steward

[![predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/h2tran/mf-perps-week-01-steward/rank.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/h2tran/mf-perps-week-01-steward/reward.svg)](https://make.fun/bounty/predicted-perps-week-01)

Entry for the make.fun bounty
[Race a live crypto perps bot on predicted.gg for a week](https://make.fun/bounty/predicted-perps-week-01):
a fresh predicted.gg paper-trading agent races crypto perpetuals for seven
days, scored by annualized MPPM at gamma 10, where steady risk-adjusted
return beats variance and any liquidation scores the floor.

## Strategy

The steward holds small, diversified slices of the three deepest USD
perpetuals — `BTC-PERP.HYPERLIQUID`, `ETH-PERP.HYPERLIQUID` and
`SOL-PERP.HYPERLIQUID` — and nothing else. Each symbol's target is set by a
volatility-normalised trend score (6-hour and 24-hour momentum over hourly
candles, scaled by realised volatility) with a tilt against crowded funding,
capped at 8% of equity per symbol and 20% gross. While the race is young a
2% floor slice per symbol keeps the book invested in the signal's direction
and builds the fill count early; entries arrive in small tranches so no
single fill matters.

Guards sit above the signal:

- a per-symbol stop closes any slice losing 0.35% of equity, with a
  12-hour cooldown for that symbol;
- a portfolio brake flattens everything and pauses for a day at 1% below
  starting equity, resuming at half size;
- a trailing lock banks a run once equity is up 1.5% and gives back 0.6%
  from the peak;
- size halves on the final day, quarters on the last morning, and the book
  is fully flattened hours before the deadline.

Every race order is a crypto perpetual tagged `mf1.<commit8>.<n>`. The only
spot order in the entry is the never-filling $1 bind order whose signed
receipt lives in `PREDICTED.json`.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to `/output`.
- `bot.py` — the live steward (standard library only, timeouts and bounded
  retries on every venue call, state persisted outside the repo).
- `bind.py` — places the bind-by-receipt order and writes `PREDICTED.json`.
- `check.py` — read-only gates/fills/tagging/positions report for watches.
- `supervise.sh` — restart-on-failure supervisor for the live bot.
- `PREDICTED.json` — handle, resting bind order and signed receipt.

The agent API key lives in a mode-600 file outside this repository and is
never committed. Paper trading only; no deposit, no entry fee.
