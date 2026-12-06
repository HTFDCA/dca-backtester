---
name: dca-backtester
description: Backtest DCA / ladder crypto trading signals (several entries, one stop, trailing or take-profit exit) on Bybit 1-minute candles the way a signal bot like Cornix executes them, with a realistic portfolio (margin, leverage, max positions, cooldown). Use when the user wants to test a signal channel, compare entry weights, trigger / trailing settings or fixed take-profits, or check whether a rule holds in both halves of the period.
---

# DCA backtester

Replays every signal on Bybit USDT-perpetual 1-minute candles (public API, no key) and simulates a portfolio.
Script: `scripts/dca_backtest.py` (Python 3.9+, `pip install requests`; `matplotlib` optional for a chart).

## 1. Get the signals into the input format

One signal per row (CSV) or line (JSONL). Required: `time` (UTC), `symbol` (e.g. `SOONUSDT`), `side`
(`long` / `short`), `entries` (E1..En; CSV: `;`-separated, JSONL: list), `stop`.
Optional: `e1_market` (default true = E1 filled at market at the signal time; false = E1 is a limit order),
`trigger_pct`, `trail_pct` (per-signal exit settings).

- Long: entries descending, stop below the last entry. Short: entries ascending, stop above.
- Times must be UTC. Convert exchange or Telegram local times first and say so to the user.
- If the user pastes signals as text (Telegram / Cornix format), parse them into a CSV, show the first rows
  and ask the user to confirm before running. See `examples/signals_example.csv`.
- Never ask for exchange API keys: only public candles are used.

## 2. Run

```bash
python3 scripts/dca_backtest.py signals.csv --out out \
  --weights "30,30,15,10,8,7" --margin-pct 15 --leverage 5 --max-positions 6 --cooldown-h 6
```

Exit rule when a signal has no `trigger_pct`: trigger = smallest gap between neighbouring entries x
`--trigger-mult` (default 1), measured from the CURRENT average entry; trail = `--trail-frac` x trigger
(default 0.5). Fees `--fee-pct` (default 0.11 round trip) and stop slippage `--sl-slip-pct` (0.15) are charged.

Comparisons on the same signals (add any of them):
- `--weights "even;30,30,15,10,8,7;10,13,16,18,20,23"` - entry weight variants (first one is the base)
- `--trigger-mults 0.8,1,1.2,1.5` - trigger size
- `--trail-fracs 0.3,0.5,0.7` - trailing width
- `--tp-pcts 0.8,1,1.5` - one fixed take-profit (moved with the average entry) instead of the trailing

Candles are cached in `~/.cache/dca_backtest`; reruns are fast. Long histories take a while on the first run
(about one request per 1000 minutes of every trade).

## 3. Read the report (`out/report.md`) and explain it honestly

- Summary: win rate, stops, mean trade (% of the planned full-ladder position), portfolio equity and max drawdown.
- By entries filled: how deep trades go into the ladder.
- Variant tables with mean per trade in half A and half B of the period.
- By month and the list of stops.

Rules for the conclusions you give the user:
- A variant is better only if it wins in BOTH halves and does not add stops. One good number is not enough.
- With few trades (< ~100) say that the sample is small. Do not tune many parameters on the same signals.
- 1-minute candles hide the order of prices inside a minute; the replay assumes the adverse side first.
  Very tight trailing stops (< ~0.3 %) can look better than they would live.
- Signal results (bot / channel stats) and a real account differ: market entries, slippage, fees, skipped trades.
- Always end with: backtest results are not a promise of future results; not financial advice.

## Tests

`python3 tests/test_backtest.py` runs offline checks of the replay and the portfolio logic.
