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
`trigger_pct`, `trail_pct` (per-signal exit settings), `tps` (TP1..TPn, up to 10, `;`-separated) and `stop_mode`
(Cornix stop after TPs: `none`, `breakeven:target:1`, `breakeven:percent:0.5`, `moving_target`, `moving_2_target`,
`percent_below_highest:0.5:target:1`, `percent_below_triggers:0.4:target:1`).

- Long: entries descending, stop below the last entry. Short: entries ascending, stop above.
- Times must be UTC. Convert exchange or Telegram local times first and say so to the user.
- If the user pastes signals as text (Telegram / Cornix format), parse them into a CSV, show the first rows
  and ask the user to confirm before running. See `examples/signals_example.csv`.
- Never ask for exchange API keys: only public candles are used.
- Signals from a Telegram channel link: use the telegram-signal-auditor skill
  (github.com/HTFDCA/telegram-signal-auditor) - it writes `signals.csv` in this format.
- No signals yet? `examples/htf_channel_signals.csv` has 328 real signals of the HTF Adaptive DCA Signals channel
  (Oct–Dec 2026) to try the skill on.

## Candles: pick the source

1. Default: public Bybit API (no key).
2. Bybit blocked but Binance reachable: `--exchange binance` (USDT-M futures; prices differ slightly from Bybit -
   tell the user which exchange the backtest used; symbols listed only on Bybit are skipped).
3. No network for scripts but an exchange connector / tool: `--export-requests windows.csv` lists the 1m windows the
   signals need; fetch them into `candles/<SYMBOL>.csv` (ts,open,high,low,close; ts in ms or ISO UTC) and run with
   `--candles-dir candles`. About three 1000-candle requests per signal: for many signals suggest running the
   script on the user's computer instead.

## 2. Run

```bash
python3 scripts/dca_backtest.py signals.csv --out out \
  --weights "40,30,20,10" --margin-pct 10 --leverage 5 --max-positions 5 --cooldown-h 4
```

Exit rule when a signal has no `trigger_pct`: trigger = smallest gap between neighbouring entries x
`--trigger-mult` (default 1), measured from the CURRENT average entry; trail = `--trail-frac` x trigger
(default 0.5). Fees `--fee-pct` (default 0.11 round trip) and stop slippage `--sl-slip-pct` (0.15) are charged.

Comparisons on the same signals (add any of them):
- `--weights "even;40,30,20,10;10,20,30,40"` - entry weight variants (first one is the base)
- `--trigger-mults 0.8,1,1.2,1.5` - trigger size
- `--trail-fracs 0.3,0.5,0.7` - trailing width
- signals with `tps` exit by their take-profits instead of the trailing rule: `--tp-ratios "50,30,20;even"` (share
  at TP1..TPn, by target number like Cornix) and `--stop-mode "none;breakeven:target:1;moving_target"` (stop after
  TPs; a signal's own `stop_mode` is used in the base run). Unfilled entries are cancelled at TP1.
  `--ignore-tps` tests the trailing rule on the same signals instead. Ask the user for the channel's Cornix TP ratios
  and stop setting - they are in the Cornix configuration, not in the signal text.
- `--tp-pcts 0.8,1,1.5` - one fixed take-profit (moved with the average entry) instead of the trailing

Position size and real-account limits (ask the user how their bot sizes trades):
- `--sizing margin --margin-pct 10` (default) - margin = 10 % of the current equity per trade.
- `--sizing risk --risk-pct 3` - Cornix "Risk Percentage": the stop of the FULL ladder loses 3 % of equity, risk
  measured from the full-ladder weighted average to the stop. Tight stops get big positions:
  margin = risk % / distance / leverage; `--max-margin-pct` caps one trade.
- Every run checks free margin: a signal is skipped when the open positions already use the balance.
- `--bank 300 --min-order-usd 5` - a real balance in USDT and the exchange minimum order value: on a small
  account the smallest order of the ladder may be below the minimum and the trade is skipped.
- The report shows margin per trade (mean / max) and the minimum / median distance from the ladder average
  to the stop, so the user can see how much of the balance one trade can take.

Entry weights the way Cornix applies them: custom entry ratios belong to the ORDER NUMBER (1, 2, 3 ...); a
signal with fewer orders gets the first N ratios rescaled to 100 %; Cornix merges orders with equal prices.
To spread one entry over several orders (e.g. near edge / level / far edge of a zone), list those orders in the
signal and give each its own weight in `--weights`.

Time view: the report has equity by month with the compounded change per day; `--split-dates 2026-10-01,...`
adds a table per period (rule changes, market regimes).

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
  If the user has the account's closed trades, run `scripts/compare_live.py out/trades.csv closed_pnl.csv`
  (see below) and explain the differences trade by trade.
- Selection bias: the backtest only tests the signals in the file. If the live system also filters signals
  (setups, market filters) and the user mixes old signals that never went through today's filters with new ones,
  the two parts are different sets of trades. Ask where the signals come from; compare periods separately
  (`--split-dates`) and do not call a weak old period "the market" before checking this.
- Always end with: backtest results are not a promise of future results; not financial advice.

## Compare with the real account

```bash
python3 scripts/compare_live.py out/trades.csv closed_pnl.csv [--side-is-closing] [--live-tz-hours 2]
```

`closed_pnl.csv`: one closed position per row with close time, symbol, side and closed PnL (column names are
found automatically or set with `--time-col` / `--symbol-col` / `--side-col` / `--pnl-col` / `--roi-col`).
Exchange exports often show the CLOSING side (Sell closes a long) and local time - use the two options above.
The report lists matched trades, signals the account did not trade and account trades the backtest does not have.

## Tests

`python3 tests/test_backtest.py` runs offline checks of the replay and the portfolio logic.
