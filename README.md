# DCA Backtester — a Claude skill for ladder / DCA crypto signals

Most signal channels show you their best trades. This skill shows you **all of them** — replayed on real
1-minute Bybit candles, with fees, slippage on stops and a realistic portfolio.

It answers the questions every signal trader (and every signal channel admin) actually has:

- How many trades hit the stop, and how deep do trades usually go into the ladder?
- Which **entry weights** work better: equal, front-loaded (40/30/20/10) or back-loaded?
- What **trigger** and **trailing** width maximise profit without adding stops?
- Is a **fixed take-profit** better than a trailing exit?
- Does the result hold in **both halves** of the period, or is it curve-fitting?
- How big should a trade be: a fixed % of the balance or **Cornix Risk Percentage** (a fixed loss at the stop)?
  How much of the balance can one trade take, and how many signals will a small account skip?
- Why does my **real account** differ from the backtest — trade by trade?

## How it models execution

The same way a signal bot such as Cornix executes a DCA signal:

- entries fill on touch (E1 at market or as a limit order, auto-cancel if never filled),
- one stop-loss for the whole ladder,
- trailing exit: activates when price moves `trigger` % from the **current average entry**, then follows the
  best price at `trail` % — or one fixed take-profit moved with the average entry,
- **or the signal's own take-profits** (up to 10, like Cornix): a share of the position at each TP by target number
  (`--tp-ratios`), unfilled entries cancelled at TP1, and the stop moved after TPs with the Cornix types —
  Breakeven, Moving Target, Moving 2 Target, Percent Below Highest, Percent Below Triggers (trigger: a target or a %),
- fees on every trade, extra slippage on stops,
- portfolio: margin as a % of current equity **or Cornix Risk Percentage** (the stop of the full ladder loses
  X % of equity, measured from the full-ladder average), leverage, max open positions, one position per symbol,
  optional cooldown per symbol,
- real-account limits: free margin (signals are skipped when the open trades already use the balance) and the
  exchange minimum order size (small accounts cannot split a ladder),
- entry weights the way Cornix applies them: ratios belong to the order number, a shorter signal gets the
  first N ratios rescaled to 100 %, orders with equal prices are merged. To spread one entry over several orders
  (zone edges), put those orders in the signal and give each its own weight.

## Install

**Claude Code / Claude apps with skills:** copy the `dca-backtester` folder into your skills directory
(e.g. `~/.claude/skills/dca-backtester/`) and ask Claude: *"Backtest these signals"* with a file or pasted signals.

**Plain Python:**

```bash
pip install requests matplotlib      # matplotlib is optional (equity chart)
python3 scripts/dca_backtest.py examples/signals_example.csv
```

## Input

CSV (or JSONL) — one signal per row:

```csv
time,symbol,side,entries,stop,e1_market
2026-11-03 08:15,BTCUSDT,long,68250;67800;67350;66900,66300,true
2026-11-05 14:40,ETHUSDT,short,2650;2668;2690;2715,2745,true
```

`time` is UTC. Optional columns: `e1_market` (default true), `trigger_pct`, `trail_pct`,
`tps` (TP1..TPn, `;`-separated, up to 10) and `stop_mode` (e.g. `breakeven:target:1`, `moving_target`,
`percent_below_highest:0.5:target:1`) for signals that exit by their take-profits.
The rows in `examples/` are made-up examples to show the format, not real signals.

## Candles from Bybit, Binance or files

Public Bybit 1m candles by default (no API key). `--exchange binance` uses Binance USDT-M futures for agents and
networks that cannot reach Bybit. `--candles-dir candles` reads `candles/<SYMBOL>.csv` (ts,open,high,low,close) with
no network at all — an AI agent can fill them through any exchange connector; `--export-requests windows.csv` lists
the windows the signals need.

## Examples

```bash
# your channel's settings
python3 scripts/dca_backtest.py signals.csv --weights "40,30,20,10" \
    --margin-pct 10 --leverage 5 --max-positions 5 --cooldown-h 4

# compare entry weights, trigger sizes, trailing widths and fixed TPs on the same signals
python3 scripts/dca_backtest.py signals.csv --weights "even;40,30,20,10;10,20,30,40" \
    --trigger-mults 0.8,1,1.2,1.5 --trail-fracs 0.3,0.5,0.7 --tp-pcts 1,1.5

# signals with take-profits: compare TP ratios and how the stop moves after TPs (Cornix stop types)
python3 scripts/dca_backtest.py signals_with_tps.csv --tp-ratios "50,30,20;34,33,33" \
    --stop-mode "none;breakeven:target:1;moving_target;moving_2_target;percent_below_highest:0.5:target:1"
```

```bash
# Cornix Risk Percentage on a real 300 USDT account with the Bybit minimum order
python3 scripts/dca_backtest.py signals.csv --sizing risk --risk-pct 3 --max-margin-pct 30 \
    --bank 300 --min-order-usd 5

# results per period (a rule change, a new market regime)
python3 scripts/dca_backtest.py signals.csv --split-dates 2026-10-01,2026-11-15

# backtest vs your real account, trade by trade (closed PnL export of the exchange)
python3 scripts/compare_live.py dca_backtest_out/trades.csv closed_pnl.csv --side-is-closing
```

Output (`dca_backtest_out/`): `report.md` (summary with margin per trade and compounded return per day,
variants with halves A / B, equity by month, periods, stops), `trades.csv`, `equity.csv`, `equity.png`.

**Signals from any Telegram channel:** the [Telegram signal auditor](https://github.com/HTFDCA/telegram-signal-auditor)
downloads a public channel (or reads a Telegram Desktop export) and writes a ready `signals.csv` for this backtester,
plus what the channel claimed, to compare signal by signal.

## Try it on real signals: our channel

`examples/htf_channel_signals.csv` holds every DCA signal published in our Telegram channel
[@freesignalsch](https://t.me/freesignalsch) from 19 Oct to 16 Dec 2026 — 328 signals exactly as they were posted
(time in UTC, the Cornix entry orders, the stop, whether E1 was a market entry, and the trailing trigger / trail
written in each signal). Nothing is left out: losing signals and stops are in the file too.

```bash
python3 scripts/dca_backtest.py examples/htf_channel_signals.csv --weights "even;40,30,20,10" \
    --margin-pct 10 --leverage 5 --max-positions 5 --cooldown-h 4 --split-dates 2026-11-15
```

With these neutral settings the backtest shows a 94 % win rate with 19 stops out of 325 replayed signals; every
stop is listed in the report. The entry weights and position size of our own account are not in the file — try
your own. A backtest of past signals is not a promise of future results.

## Honest limitations

- 1-minute candles hide the order of prices inside a minute. The replay assumes the adverse move first;
  very tight trailing stops can look better than they are live.
- A real account differs from a channel's statistics: market fills, slippage, fees, skipped trades —
  `compare_live.py` shows where.
- Only the signals in your file are tested. If your live system filters signals and you mix old signals that
  never went through today's filters with new ones, you are testing two different sets of trades — compare the
  periods separately (`--split-dates`).
- A backtest shows how rules behaved on past data. It is not a forecast.

## Who made this

Built and used every day by **HTF Adaptive DCA Signals** — a DCA trading system on higher-timeframe levels.
Every closed trade is posted with the real Bybit account result, losses included.
Also see our [Cornix signal builder](https://github.com/HTFDCA/cornix-signal-builder),
[trade results video](https://github.com/HTFDCA/trade-results-video),
[AI Cornix autotrader](https://github.com/HTFDCA/ai-cornix-autotrader) and
[Telegram signal auditor](https://github.com/HTFDCA/telegram-signal-auditor) (audit any signal channel: claimed results vs candles) skills.

- Telegram channel: https://t.me/freesignalsch
- Auto-trade the signals with Cornix: https://dashboard.cornix.io/register/E2B9CD75
- Copy our account on Bybit: https://bybit.onelink.me/EhY6/w3ffhm7b?action=inviteToCopy

The Cornix and Bybit links are referral links; using them costs you nothing extra.

## Support this project

Free and open source. If it saves you time, you can support further development with USDT:

| Network | Address |
|---|---|
| BNB Smart Chain (BEP20) | `0x3824A8920199CB059a22297bfCFeDd555df093cb` |
| Ethereum (ERC20) | `0x3824A8920199CB059a22297bfCFeDd555df093cb` |
| Tron (TRC20) | `TYzVA6S7F8kUnPsQj8kebYcSc1nRobqQwB` |

Send **USDT only**, and only on the network shown next to the address. Coins sent on another network may be lost.
Starring the repository and sharing it helps too.

## Disclaimer

For research and education. Not financial advice. Trading leveraged futures can lose part or all of your
capital. Past or backtested results do not guarantee future results.

## License

MIT
