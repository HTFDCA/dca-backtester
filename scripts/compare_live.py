#!/usr/bin/env python3
"""
compare_live.py - backtest vs your real account, trade by trade.

A backtest and a real account never match exactly: the account skips signals (free margin, max positions,
minimum order size, cooldown), fills at market, pays real fees and slippage, and the exchange closes a
trailing stop on ticks, not on 1-minute candles. This script lines the two up so you can see WHERE they
differ instead of guessing.

Inputs
  trades.csv     the backtest output of dca_backtest.py (time_utc, symbol, side, minutes, reason, pnl_pct)
  live.csv       closed trades of the account, one row per closed position. Columns are found by name
                 (case-insensitive) or set with the options below:
                   time   close time, UTC        (--time-col; e.g. "Trade Time(UTC+0)", "closed_time")
                   symbol e.g. SOONUSDT          (--symbol-col; "SOON/USDT" and "SOONUSDT.P" also work)
                   side   long / short / buy / sell (--side-col); a CLOSING side (Sell closes a long) needs
                          --side-is-closing
                   pnl    closed PnL in USDT     (--pnl-col)
                   roi    optional, % on margin  (--roi-col)
                 Exchange exports are often in local time: give --live-tz-hours (e.g. 2 for UTC+2).

Matching: same symbol and side, live close time between the backtest signal time and the backtest
exit time + --window-min (default 60).

Usage:
  python3 compare_live.py dca_backtest_out/trades.csv my_closed_pnl.csv
  python3 compare_live.py out/trades.csv bybit_export.csv --side-is-closing --live-tz-hours 2

Output: a markdown report (stdout and --out, default compare_live.md) with
  matched trades (backtest result next to the real one), signals the account did not trade,
  and account trades the backtest does not have.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dca_backtest import parse_time  # noqa: E402

NAMES = {
    "time": ("closed_time", "close_time", "trade time(utc+0)", "trade time", "time", "updated_time", "date"),
    "symbol": ("symbol", "contracts", "contract", "pair", "market"),
    "side": ("side", "direction", "closing direction", "position side"),
    "pnl": ("closed_pnl", "closed p&l", "closed pnl", "realized pnl", "pnl", "profit"),
    "roi": ("roi", "roi_pct", "roi %", "pnl_pct"),
}


def find_col(header, wanted, key):
    if wanted:
        for h in header:
            if h.strip().lower() == wanted.strip().lower():
                return h
        raise SystemExit(f"column '{wanted}' not found in the live file; columns: {header}")
    low = {h.strip().lower(): h for h in header}
    for n in NAMES[key]:
        if n in low:
            return low[n]
    return None


def norm_symbol(s):
    s = re.sub(r"[^A-Z0-9]", "", str(s).upper())
    return s[:-1] if s.endswith("USDTP") else s


def norm_side(v, closing):
    v = str(v).strip().lower()
    side = {"buy": "long", "long": "long", "sell": "short", "short": "short"}.get(v)
    if side and closing:
        side = "short" if side == "long" else "long"
    return side


def num(v):
    try:
        return float(str(v).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("backtest_trades")
    ap.add_argument("live")
    for k in ("time", "symbol", "side", "pnl", "roi"):
        ap.add_argument(f"--{k}-col", default="")
    ap.add_argument("--side-is-closing", action="store_true",
                    help="the side column is the CLOSING direction (Sell = a long was closed)")
    ap.add_argument("--live-tz-hours", type=float, default=0.0, help="hours to subtract from live times to get UTC")
    ap.add_argument("--window-min", type=int, default=60)
    ap.add_argument("--out", default="compare_live.md")
    a = ap.parse_args()

    bt = []
    with open(a.backtest_trades, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            t0 = parse_time(r["time_utc"])
            bt.append({"t0": t0, "t1": t0 + timedelta(minutes=float(r.get("minutes") or 0)),
                       "symbol": norm_symbol(r["symbol"]), "side": r["side"], "reason": r["reason"],
                       "pnl": num(r["pnl_pct"]), "live": None})
    with open(a.live, encoding="utf-8-sig") as f:
        rd = csv.DictReader(f)
        hdr = rd.fieldnames or []
        col = {k: find_col(hdr, getattr(a, f"{k}_col"), k) for k in NAMES}
        for k in ("time", "symbol", "side", "pnl"):
            if not col[k]:
                raise SystemExit(f"cannot find the {k} column in the live file; set --{k}-col. Columns: {hdr}")
        live = []
        for r in rd:
            try:
                t = parse_time(r[col["time"]]) - timedelta(hours=a.live_tz_hours)
            except Exception:
                continue
            side = norm_side(r[col["side"]], a.side_is_closing)
            if not side:
                continue
            live.append({"t": t, "symbol": norm_symbol(r[col["symbol"]]), "side": side,
                         "pnl": num(r[col["pnl"]]), "roi": num(r[col["roi"]]) if col["roi"] else None, "bt": None})

    for lv in sorted(live, key=lambda x: x["t"]):
        cands = [b for b in bt if b["live"] is None and b["symbol"] == lv["symbol"] and b["side"] == lv["side"]
                 and b["t0"] <= lv["t"] <= b["t1"] + timedelta(minutes=a.window_min)]
        if cands:
            b = min(cands, key=lambda b: abs((b["t1"] - lv["t"]).total_seconds()))
            b["live"], lv["bt"] = lv, b

    matched = [b for b in bt if b["live"]]
    only_bt = [b for b in bt if not b["live"] and b["reason"] != "open"]
    only_live = [lv for lv in live if not lv["bt"]]
    agree = sum((b["pnl"] or 0) > 0 and (b["live"]["pnl"] or 0) > 0 or (b["pnl"] or 0) <= 0 and (b["live"]["pnl"] or 0) <= 0
                for b in matched)
    L = [f"# Backtest vs live account", "",
         f"backtest trades {len(bt)} | live closed trades {len(live)} | matched {len(matched)} | "
         f"backtest only {len(only_bt)} | live only {len(only_live)}", "",
         f"Same outcome (both win or both lose) in {agree} of {len(matched)} matched trades.", "",
         "## Matched", "", "| signal (UTC) | symbol | side | backtest | backtest exit | live PnL | live ROI |",
         "|---|---|---|---|---|---|---|"]
    for b in matched:
        lv = b["live"]
        roi = "" if lv["roi"] is None else f"{lv['roi']:+.2f}%"
        L.append(f"| {b['t0']:%Y-%m-%d %H:%M} | {b['symbol']} | {b['side']} | {b['pnl']:+.2f}% | {b['reason']} | "
                 f"{lv['pnl']:+.4f} | {roi} |")
    L += ["", "## Signals the account did not trade (or traded outside the time window)", "",
          "| signal (UTC) | symbol | side | backtest | backtest exit |", "|---|---|---|---|---|"]
    for b in only_bt:
        L.append(f"| {b['t0']:%Y-%m-%d %H:%M} | {b['symbol']} | {b['side']} | {b['pnl']:+.2f}% | {b['reason']} |")
    L += ["", "## Account trades without a backtest signal", "", "| closed (UTC) | symbol | side | PnL |", "|---|---|---|---|"]
    for lv in only_live:
        L.append(f"| {lv['t']:%Y-%m-%d %H:%M} | {lv['symbol']} | {lv['side']} | {lv['pnl']:+.4f} |")
    L += ["", "Typical reasons for differences: skipped signals (free margin, max positions, minimum order size, "
          "cooldown), market fills and slippage, real fees, trailing stops executed on ticks instead of 1-minute "
          "candles, and the backtest's pnl being % of the planned full-ladder position while the account shows "
          "USDT or ROI on the margin actually used."]
    text = "\n".join(L) + "\n"
    Path(a.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
