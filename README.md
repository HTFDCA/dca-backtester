# DCA Backtester — a Claude skill for ladder / DCA crypto signals

Most signal channels show you their best trades. This skill shows you **all of them** — replayed on real
1-minute Bybit candles, with fees, slippage on stops and a realistic portfolio.

It answers the questions every signal trader (and every signal channel admin) actually has:

- How many trades hit the stop, and how deep do trades usually go into the ladder?
- Which **entry weights** work better: equal, front-loaded (30/30/15/10/8/7) or back-loaded?
- What **trigger** and **trailing** width maximise profit without adding stops?
- Is a **fixed take-profit** better than a trailing exit?
- Does the result hold in **both halves** of the period, or is it curve-fitting?

## How it models execution

The same way a signal bot such as Cornix executes a DCA signal:

- entries fill on touch (E1 at market or as a limit order, auto-cancel if never filled),
- one stop-loss for the whole ladder,
- trailing exit: activates when price moves `trigger` % from the **current average entry**, then follows the
  best price at `trail` % — or one fixed take-profit moved with the average entry,
- fees on every trade, extra slippage on stops,
- portfolio: margin as a % of current equity, leverage, max open positions, one position per symbol,
  optional cooldown per symbol.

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

`time` is UTC. Optional columns: `e1_market` (default true), `trigger_pct`, `trail_pct`.
The rows in `examples/` are made-up examples to show the format, not real signals.

## Examples

```bash
# your channel's settings
python3 scripts/dca_backtest.py signals.csv --weights "30,30,15,10,8,7" \
    --margin-pct 15 --leverage 5 --max-positions 6 --cooldown-h 6

# compare entry weights, trigger sizes, trailing widths and fixed TPs on the same signals
python3 scripts/dca_backtest.py signals.csv --weights "even;30,30,15,10,8,7;10,13,16,18,20,23" \
    --trigger-mults 0.8,1,1.2,1.5 --trail-fracs 0.3,0.5,0.7 --tp-pcts 1,1.5
```

Output (`dca_backtest_out/`): `report.md`, `trades.csv`, `equity.csv`, `equity.png`.

## Honest limitations

- 1-minute candles hide the order of prices inside a minute. The replay assumes the adverse move first;
  very tight trailing stops can look better than they are live.
- A real account differs from a channel's statistics: market fills, slippage, fees, skipped trades.
- A backtest shows how rules behaved on past data. It is not a forecast.

## Who made this

Built and used every day by **HTF Adaptive DCA Signals** — a DCA trading system on higher-timeframe levels.
Every closed trade is posted with the real Bybit account result, losses included.
Also see our [Cornix signal builder](https://github.com/HTFDCA/cornix-signal-builder),
[trade results video](https://github.com/HTFDCA/trade-results-video) and
[AI Cornix autotrader](https://github.com/HTFDCA/ai-cornix-autotrader) skills.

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
