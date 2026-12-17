#!/usr/bin/env python3
"""
dca_backtest.py - honest backtest of DCA (ladder) trading signals on Bybit 1-minute candles.

Every signal is replayed the way a signal bot such as Cornix executes it:
  * entries fill on touch (E1 can be a market entry at the signal time),
  * one stop-loss for the whole ladder,
  * exit by a trailing stop that activates when price moves `trigger` % in your favour
    from the CURRENT average entry price, then follows the best price at `trail` %,
    or (optional) by one fixed take-profit moved with the average entry,
  * fees on every trade and extra slippage on stops.

Then a portfolio is simulated: position size as a fixed margin % of the CURRENT equity or
Cornix-style "Risk Percentage" (the loss at the stop of the full ladder = X % of equity),
leverage, max open positions, one position per symbol, optional cooldown per symbol, and the
limits of a real account: free margin (a signal is skipped when the open positions already use
the balance) and the exchange minimum order size (small accounts cannot split a ladder).

Entry weights follow Cornix: custom entry ratios belong to the ORDER NUMBER (1, 2, 3 ...); a signal
with fewer orders gets the first N ratios rescaled to 100 %. To spread one entry over several orders
(e.g. the edges of a zone), list the orders in the signal and give each its own ratio.

Variants (entry weights, trigger multiples, trailing width, fixed TPs) are compared on the
SAME signals, and every result is split into two halves of the period (A / B): a rule that
only works in one half is probably curve-fitted.

Input: CSV or JSONL with one signal per row / line:
  time      signal time, UTC ("2026-12-04 12:40" or ISO 8601 or epoch seconds / ms)
  symbol    Bybit USDT perpetual, e.g. SOONUSDT
  side      long / short (buy / sell also accepted)
  entries   E1..En prices; CSV: separated by ';' or '|'; JSONL: a list
  stop      stop-loss price (beyond the last entry)
  optional: e1_market (true = E1 is a market entry at the signal time, default true),
            trigger_pct / trail_pct (per-signal exit settings, override the rule),
            tps (TP1..TPn prices, up to 10, like entries) - the signal then exits by its take-profits:
              a share of the position at each TP (--tp-ratios, by target number like Cornix), unfilled entries
              cancelled at TP1, the stop moved after TPs by --stop-mode or the signal's stop_mode column
              (Cornix types: breakeven, moving_target, moving_2_target, percent_below_highest,
              percent_below_triggers; trigger target:N or percent:X)

Candles come from the public Bybit API (no API key needed) and are cached on disk; --exchange binance uses
Binance USDT-M futures instead, and --candles-dir reads them from CSV files (no network at all: an AI agent can
fill them through any connector; --export-requests lists the windows needed).

Usage:
  python3 dca_backtest.py signals.csv
  python3 dca_backtest.py signals.csv --weights "40,30,20,10" --margin-pct 10 --leverage 5 \\
      --max-positions 5 --cooldown-h 4
  python3 dca_backtest.py signals.csv --trigger-mults 1,1.2,1.5 --trail-fracs 0.3,0.5,0.7
  python3 dca_backtest.py signals.jsonl --weights "even;40,30,20,10;10,20,30,40"
  python3 dca_backtest.py signals.csv --sizing risk --risk-pct 3 --bank 500 --min-order-usd 5
  python3 dca_backtest.py signals.csv --split-dates 2026-10-01,2026-11-15
  python3 dca_backtest.py signals_with_tps.csv --tp-ratios "50,30,20;34,33,33" \\
      --stop-mode "none;breakeven:target:1;moving_target;percent_below_highest:0.5:target:1"

Output (folder --out, default ./dca_backtest_out): report.md, trades.csv, equity.csv
(+ equity.png when matplotlib is installed).

Not financial advice. A backtest shows how rules behaved on past data, not what happens next.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import requests
except ImportError:                                  # pragma: no cover
    requests = None

KLINE_URL = "https://api.bybit.com/v5/market/kline"
MIN_MS = 60_000


# ======================================================
# INPUT
# ======================================================
def parse_time(v):
    if v is None or str(v).strip() == "":
        raise ValueError("empty time")
    s = str(v).strip()
    if s.replace(".", "", 1).isdigit():
        x = float(s)
        return datetime.fromtimestamp(x / 1000 if x > 1e11 else x, timezone.utc)
    s = s.replace("Z", "+00:00").replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S%z", "%Y-%m-%d %H:%M%z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            d = datetime.strptime(s, fmt)
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def parse_bool(v, default=True):
    if v is None or str(v).strip() == "":
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "y", "market")


def num(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def load_signals(path):
    path = Path(path)
    raw = []
    if path.suffix.lower() in (".jsonl", ".ndjson"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                raw.append(json.loads(line))
    elif path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        raw = data if isinstance(data, list) else data.get("signals", [])
    else:
        with path.open(encoding="utf-8-sig", newline="") as f:
            raw = list(csv.DictReader(f))
    out, bad = [], 0
    for i, r in enumerate(raw, 1):
        try:
            ent = r.get("entries")
            if isinstance(ent, str):
                ent = [x for x in ent.replace("|", ";").replace(",", ";").split(";") if x.strip()]
            entries = [float(x) for x in ent]
            side = str(r.get("side", "")).strip().lower()
            side = {"buy": "long", "sell": "short"}.get(side, side)
            if side not in ("long", "short"):
                raise ValueError(f"side '{r.get('side')}'")
            stop = float(r["stop"])
            sign = 1 if side == "long" else -1
            if any(sign * (e - stop) <= 0 for e in entries):
                raise ValueError("stop must be beyond every entry")
            # ladder must go against the trade: long -> each next entry lower
            if any(sign * (b - a) > 0 for a, b in zip(entries, entries[1:])):
                raise ValueError("entries must go against the trade (long: descending, short: ascending)")
            if len(set(entries)) != len(entries):
                print(f"[INPUT] row {i}: equal entry prices - Cornix merges them into one order, so the order "
                      f"numbers (and the entry ratios) shift", file=sys.stderr)
            tp = r.get("tps")
            if isinstance(tp, str):
                tp = [x for x in tp.replace("|", ";").replace(",", ";").split(";") if x.strip()]
            tps = [float(x) for x in (tp or [])]
            if len(tps) > 10 or len(entries) > 10:
                raise ValueError("Cornix allows at most 10 entries and 10 take-profits")
            if tps and (any(sign * (x - entries[0]) <= 0 for x in tps)
                        or any(sign * (b - a) <= 0 for a, b in zip(tps, tps[1:]))):
                raise ValueError("take-profits must be beyond E1 and go in the trade direction (TP1 nearest)")
            smode = r.get("stop_mode")
            smode = parse_stop_mode(smode) if smode not in (None, "") else "default"
            out.append({"row": i, "t0": parse_time(r.get("time")), "symbol": str(r["symbol"]).strip().upper(),
                        "side": side, "sign": sign, "entries": entries, "stop": stop,
                        "e1_market": parse_bool(r.get("e1_market"), True),
                        "trigger_pct": num(r.get("trigger_pct")), "trail_pct": num(r.get("trail_pct")),
                        "tps": tps, "stop_mode": smode})
        except Exception as e:
            bad += 1
            print(f"[INPUT] row {i} skipped: {e}", file=sys.stderr)
    out.sort(key=lambda s: s["t0"])
    return out, bad


# ======================================================
# CANDLES (public Bybit / Binance API or files, cached)
# ======================================================
BINANCE_KLINE_URL = "https://fapi.binance.com/fapi/v1/klines"
SOURCE = {"exchange": "bybit", "candles_dir": None}
_FILE_CACHE = {}


def _ts_ms(v):
    v = str(v).strip()
    if re.fullmatch(r"\d{12,14}", v):
        return int(v)
    if re.fullmatch(r"\d{9,11}", v):
        return int(v) * 1000
    return int(parse_time(v).timestamp() * 1000)


def load_candle_file(symbol, candles_dir):
    """Candles from <candles_dir>/<SYMBOL>.csv (columns ts/time, open, high, low, close; ts in ms, s or ISO UTC)
    or <SYMBOL>.json (list of [ts, o, h, l, c]). Any extra columns are ignored."""
    if symbol in _FILE_CACHE:
        return _FILE_CACHE[symbol]
    d = Path(candles_dir)
    bars = {}
    f_csv, f_json = d / f"{symbol}.csv", d / f"{symbol}.json"
    if f_csv.exists():
        with f_csv.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                r = {k.strip().lower(): v for k, v in r.items() if k}
                ts = r.get("ts") or r.get("time") or r.get("timestamp") or r.get("open_time") or r.get("time_utc")
                if ts in (None, ""):
                    continue
                t_ = _ts_ms(ts) // MIN_MS * MIN_MS
                bars[t_] = (t_, float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]))
    elif f_json.exists():
        for k in json.loads(f_json.read_text(encoding="utf-8")):
            t_ = _ts_ms(k[0]) // MIN_MS * MIN_MS
            bars[t_] = (t_, float(k[1]), float(k[2]), float(k[3]), float(k[4]))
    _FILE_CACHE[symbol] = bars
    return bars


def _fetch_chunk(session, symbol, cur, end):
    """One request of up to 1000 1m candles from the selected exchange: list of (ts, o, h, l, c)."""
    ex = SOURCE["exchange"]
    for attempt in range(4):
        try:
            if ex == "binance":
                data = session.get(BINANCE_KLINE_URL, params={"symbol": symbol, "interval": "1m", "startTime": cur,
                                                              "endTime": end + MIN_MS - 1, "limit": 1000},
                                   timeout=15).json()
                if isinstance(data, list):
                    return [(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4])) for k in data]
                err = data.get("msg", "no data")
            else:
                data = session.get(KLINE_URL, params={"category": "linear", "symbol": symbol, "interval": "1",
                                                      "start": cur, "end": end, "limit": 1000}, timeout=15).json()
                if data.get("retCode") == 0:
                    return [(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]))
                            for k in (data.get("result") or {}).get("list") or []]
                err = data.get("retMsg", "no data")
        except Exception as e:                   # network hiccup
            err = str(e)
        if "nvalid symbol" in str(err) or "not supported" in str(err):
            break
        time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"{symbol} ({ex}): {err}")


def get_1m(symbol, start, minutes, cache_dir, session, sleep=0.12):
    """1m candles [(ts_ms, o, h, l, c)] from the minute after `start`, oldest first.
    Source: --candles-dir files, else the public API of --exchange (bybit / binance), cached on disk."""
    t0 = int(start.timestamp() // 60 * 60 * 1000) + MIN_MS
    t1 = t0 + (minutes - 1) * MIN_MS
    now = int(time.time() * 1000) // MIN_MS * MIN_MS - MIN_MS
    t1 = min(t1, now)
    if t1 < t0:
        return []
    if SOURCE["candles_dir"]:
        allb = load_candle_file(symbol, SOURCE["candles_dir"])
        if not allb:
            raise RuntimeError(f"no candle file {symbol}.csv in {SOURCE['candles_dir']}")
        return [allb[k] for k in sorted(allb) if t0 <= k <= t1]
    prefix = "" if SOURCE["exchange"] == "bybit" else SOURCE["exchange"] + "_"
    path = Path(cache_dir) / f"{prefix}{symbol}_{t0}_{t1}.json"
    if path.exists():
        return [tuple(x) for x in json.loads(path.read_text())]
    if requests is None:
        raise RuntimeError("pip install requests")
    bars, cur = {}, t0
    while cur <= t1:
        end = min(t1, cur + 999 * MIN_MS)
        for b in _fetch_chunk(session, symbol, cur, end):
            if t0 <= b[0] <= t1:
                bars[b[0]] = b
        cur = end + MIN_MS
        time.sleep(sleep)
    out = [bars[t] for t in sorted(bars)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out))
    return out


# ======================================================
# REPLAY ONE TRADE
# ======================================================
def replay(bars, prices, weights, stop, trigger, trail, sign, fee, slip, e1_market=True, tp_pct=0.0,
           tp_fee_saving=0.0):
    """Replay one DCA trade on 1m bars (ts, o, h, l, c).

    weights: share of the planned position per entry (sum 1).
    trigger: % move from the CURRENT average entry that activates the trailing stop.
    trail:   trailing distance, % of price, from the best price since activation.
    tp_pct > 0: one fixed take-profit at tp_pct % from the CURRENT average instead of the trailing.
    Intra-bar order is unknown on 1m candles; the conservative order is used: adverse side
    first (fills, stop), then the favourable side (trigger / take-profit), then the close
    (trailing). pnl = % of the PLANNED position (unfilled entries count as 0)."""
    filled = [i == 0 and e1_market for i in range(len(prices))]
    best, active, tstop = None, False, None
    ref, span, worst = prices[0], abs(prices[0] - stop), prices[0]

    def result(px, reason, k):
        q = sum(w for w, f in zip(weights, filled) if f)
        if q == 0:
            return dict(pnl=0.0, reason="nofill", filled=0, depth=0.0, minutes=k)
        a = sum(p * w for p, w, f in zip(prices, weights, filled) if f) / q
        f_ = fee - (tp_fee_saving if reason == "tp" else 0.0)
        pnl = q * sign * (px / a - 1) * 100 - q * f_ - (q * slip if reason == "sl" else 0.0)
        depth = max(0.0, sign * (ref - worst)) / span if span > 0 else 0.0
        return dict(pnl=pnl, reason=reason, filled=sum(filled), depth=min(depth, 1.0), minutes=k,
                    avg_entry=a, exit=px)

    for k, (_, _, h, l, c) in enumerate(bars):
        adv = l if sign > 0 else h
        fav = h if sign > 0 else l
        if active:
            if sign * (adv - tstop) <= 0:
                return result(tstop, "trail", k)
        else:
            for i, p in enumerate(prices):
                if not filled[i] and sign * (adv - p) <= 0:
                    filled[i] = True
            if any(filled):
                worst = adv if sign * (adv - worst) < 0 else worst
                if sign * (adv - stop) <= 0:
                    worst = stop
                    return result(stop, "sl", k)
        if not any(filled):
            continue
        q = sum(w for w, f in zip(weights, filled) if f)
        a = sum(p * w for p, w, f in zip(prices, weights, filled) if f) / q
        if tp_pct > 0:
            tp_px = a * (1 + sign * tp_pct / 100)
            if sign * (fav - tp_px) >= 0:
                return result(tp_px, "tp", k)
            continue
        if not active:
            if sign * (fav / a - 1) * 100 >= trigger:
                active, best = True, fav
        else:
            best = fav if sign * (fav - best) > 0 else best
        if active:
            tstop = best * (1 - sign * trail / 100)
            if sign * (c - tstop) <= 0:
                return result(tstop, "trail", k)
    if not bars:
        return dict(pnl=0.0, reason="nodata", filled=0, depth=0.0, minutes=0)
    return result(bars[-1][4], "open", len(bars))


STOP_MODES = ("none", "breakeven", "moving_target", "moving_2_target", "percent_below_highest",
              "percent_below_triggers")


def parse_stop_mode(spec):
    """'none' | 'breakeven:target:1' | 'breakeven:percent:0.5' | 'moving_target[:target:1]' |
    'moving_2_target[:target:2]' | 'percent_below_highest:0.5:percent:1' | 'percent_below_triggers:0.4:target:1'.
    Returns (mode, trail_pct, (kind, value)) or None for none."""
    if not spec or str(spec).strip().lower() in ("none", "off", "-"):
        return None
    p = [x.strip().lower() for x in str(spec).replace(" ", "_").split(":") if x.strip()]
    mode = p[0]
    if mode not in STOP_MODES:
        raise ValueError(f"stop mode '{mode}' (use: {', '.join(STOP_MODES)})")
    pct = None
    if mode.startswith("percent_below"):
        if len(p) < 2:
            raise ValueError(f"{mode} needs its percent, e.g. {mode}:0.5:target:1")
        pct, p = float(p[1]), [mode] + p[2:]
    default = ("target", 2) if mode == "moving_2_target" else ("target", 1)
    trig = (p[1], float(p[2])) if len(p) >= 3 else default
    if trig[0] not in ("target", "percent"):
        raise ValueError(f"trigger '{trig[0]}' (target or percent)")
    if mode in ("moving_target", "moving_2_target") and trig[0] != "target":
        raise ValueError(f"{mode} needs a target trigger (Cornix)")
    if mode == "moving_2_target" and trig[1] < 2:
        raise ValueError("moving_2_target needs target 2 or higher (Cornix)")
    if trig[0] == "target":
        trig = ("target", int(trig[1]))
    return mode, pct, trig


def stop_mode_label(sm):
    if not sm:
        return "none"
    mode, pct, (k, v) = sm
    return f"{mode}{f' {pct:g}%' if pct is not None else ''} after {'TP' + str(v) if k == 'target' else f'{v:g}%'}"


def replay_tps(bars, prices, weights, stop, tps, tp_weights, sign, fee, slip, e1_market=True, stop_mode=None,
               tp_fee_saving=0.0):
    """Replay one ladder with take-profit targets the way Cornix runs them.

    tps: TP1..TPn prices (n <= 10); tp_weights: share of the position closed at each TP (sum 1, by target
    number like Cornix ratios; the last TP closes what is left). At the first TP the unfilled entries are
    cancelled (Cornix default), so the position size is fixed from then on.
    stop_mode (parse_stop_mode): how the stop moves -
      breakeven              stop -> average entry when the trigger is reached
      moving_target          after TP k (k >= trigger): stop -> TP k-1 (the average entry after TP1)
      moving_2_target        after TP k (k >= trigger): stop -> TP k-2 (the average entry after TP2)
      percent_below_highest  after the trigger: stop follows the best price at pct %
      percent_below_triggers after the trigger: stop pct % behind the last reached TP (or the % trigger price)
    Conservative intra-bar order: fills and the stop first, then TPs; a moved stop works from the next bar.
    pnl = % of the PLANNED position, fees per closed part (limit TPs save tp_fee_saving), slippage on stops."""
    n_e = len(prices)
    filled = [i == 0 and e1_market for i in range(n_e)]
    cur_stop, moved = stop, False
    ref, span, worst = prices[0], abs(prices[0] - stop), prices[0]
    hit, q_open, q_base, realized, frozen = 0, None, None, 0.0, False
    best, triggered = None, False
    mode, pct, trig = stop_mode if stop_mode else (None, None, None)

    def avg():
        q = sum(w for w, f in zip(weights, filled) if f)
        return (sum(p * w for p, w, f in zip(prices, weights, filled) if f) / q) if q else None, q

    def close(part, px, kind, a):
        f_ = fee - (tp_fee_saving if kind == "tp" else 0.0)
        return part * sign * (px / a - 1) * 100 - part * f_ - (part * slip if kind == "stop" else 0.0)

    def done(reason, k, a, px):
        depth = max(0.0, sign * (ref - worst)) / span if span > 0 else 0.0
        return dict(pnl=realized, reason=reason, filled=sum(filled), depth=min(depth, 1.0), minutes=k,
                    avg_entry=a, exit=px, tps_hit=hit)

    def raise_stop(new):
        nonlocal cur_stop, moved
        if new is not None and sign * (new - cur_stop) > 0:
            cur_stop, moved = new, True

    for k, (_, _, h, l, c) in enumerate(bars):
        adv = l if sign > 0 else h
        fav = h if sign > 0 else l
        if not frozen:
            for i, p in enumerate(prices):
                if not filled[i] and sign * (adv - p) <= 0:
                    filled[i] = True
        if not any(filled):
            continue
        a, q = avg()
        if not frozen:
            q_open = q                                   # nothing is sold before TP1
        worst = adv if sign * (adv - worst) < 0 else worst
        if sign * (adv - cur_stop) <= 0:
            if not moved:
                worst = stop
            realized += close(q_open, cur_stop, "stop", a)
            reason = "sl" if not moved else ("stop_after_tp" if hit else "moved_stop")
            return done(reason, k, a, cur_stop)
        # take-profits (favourable side of the bar)
        while hit < len(tps) and sign * (fav - tps[hit]) >= 0:
            if not frozen:
                frozen, q_base = True, q                 # Cornix cancels the unfilled entries at TP1
            part = q_open if hit == len(tps) - 1 else min(q_open, tp_weights[hit] * q_base)
            realized += close(part, tps[hit], "tp", a)
            q_open -= part
            hit += 1
            if q_open <= 1e-12:
                return done("tp", k, a, tps[hit - 1])
        # stop management (takes effect from the next bar)
        best = fav if best is None or sign * (fav - best) > 0 else best
        if mode:
            kind, val = trig
            if not triggered:
                triggered = hit >= val if kind == "target" else sign * (best / a - 1) * 100 >= val
                trig_px = a * (1 + sign * val / 100) if kind == "percent" else None
                if triggered and mode == "percent_below_triggers" and kind == "percent":
                    raise_stop(trig_px * (1 - sign * pct / 100))
            if triggered:
                if mode == "breakeven":
                    raise_stop(a)
                elif mode == "moving_target" and hit >= 1:
                    raise_stop(a if hit == 1 else tps[hit - 2])
                elif mode == "moving_2_target" and hit >= 2:
                    raise_stop(a if hit == 2 else tps[hit - 3])
                elif mode == "percent_below_highest":
                    raise_stop(best * (1 - sign * pct / 100))
                elif mode == "percent_below_triggers" and hit >= 1:
                    raise_stop(tps[hit - 1] * (1 - sign * pct / 100))
    if not bars or not any(filled):
        return dict(pnl=0.0, reason="nofill" if bars else "nodata", filled=0, depth=0.0, minutes=len(bars),
                    tps_hit=0)
    a, _ = avg()
    realized += close(q_open, bars[-1][4], "open", a)
    return done("open", len(bars), a, bars[-1][4])


# ======================================================
# PORTFOLIO
# ======================================================
def simulate(trades, bank, margin_pct, leverage, max_pos, cooldown_h, one_per_symbol=True,
             sizing="margin", risk_pct=0.0, max_margin_pct=0.0, min_order_usd=0.0):
    """trades: dicts with t0, t1, symbol, pnl (% of the planned full-ladder position) and, for risk sizing,
    risk_dist (% from the full-ladder average to the stop) and weights (share of every order).

    sizing "margin": margin = margin_pct % of the current equity, position = margin x leverage.
    sizing "risk":   position = equity x risk_pct % / risk_dist (Cornix Risk Percentage: the stop of the
                     full ladder loses risk_pct % of equity), margin = position / leverage;
                     max_margin_pct > 0 caps the margin of one trade.
    A trade is skipped when its margin does not fit into the free margin (equity minus the margin of the
    open positions) or when its smallest order is below min_order_usd (exchange minimum)."""
    eq = peak = bank
    max_dd = 0.0
    open_pos, taken, curve, last = [], [], [], {}
    skipped = defaultdict(int)
    margins = []

    def close_until(t):
        nonlocal eq, peak, max_dd
        open_pos.sort(key=lambda x: x[0]["t1"])
        while open_pos and open_pos[0][0]["t1"] <= t:
            tr, notional, _ = open_pos.pop(0)
            eq += tr["pnl"] / 100 * notional
            peak = max(peak, eq)
            max_dd = max(max_dd, (peak - eq) / peak * 100 if peak > 0 else 0)
            curve.append((tr["t1"], eq))

    for tr in sorted(trades, key=lambda x: x["t0"]):
        close_until(tr["t0"])
        if one_per_symbol and any(o[0]["symbol"] == tr["symbol"] for o in open_pos):
            skipped["same symbol open"] += 1
            continue
        prev = last.get(tr["symbol"])
        if cooldown_h and prev is not None and tr["t0"] < prev + timedelta(hours=cooldown_h):
            skipped["cooldown"] += 1
            continue
        if len(open_pos) >= max_pos:
            skipped["max positions"] += 1
            continue
        if eq <= 0:
            skipped["no equity left"] += 1
            continue
        if sizing == "risk":
            dist = tr.get("risk_dist")
            if not dist or dist <= 0:
                skipped["no stop distance"] += 1
                continue
            notional = eq * risk_pct / dist
            margin = notional / leverage
            if max_margin_pct and margin > eq * max_margin_pct / 100:
                margin = eq * max_margin_pct / 100
                notional = margin * leverage
        else:
            margin = eq * margin_pct / 100
            notional = margin * leverage
        used = sum(o[2] for o in open_pos)
        if used + margin > eq * (1 + 1e-9):
            skipped["not enough free margin"] += 1
            continue
        if min_order_usd and notional * min(tr.get("weights") or [1.0]) < min_order_usd:
            skipped["order below exchange minimum"] += 1
            continue
        open_pos.append((tr, notional, margin))
        taken.append(tr)
        margins.append(margin / eq * 100)
        last[tr["symbol"]] = tr["t0"]
    close_until(datetime.max.replace(tzinfo=timezone.utc))
    return {"eq": eq, "dd": max_dd, "taken": taken, "skipped": dict(skipped), "curve": curve,
            "margin_max": max(margins) if margins else 0.0,
            "margin_mean": sum(margins) / len(margins) if margins else 0.0}


def daily_compounded(bank, eq, t_first, t_last):
    """Average compounded change of equity per day over the period, %."""
    days = max((t_last - t_first).total_seconds() / 86400, 1.0)
    if bank <= 0 or eq <= 0:
        return None
    return ((eq / bank) ** (1 / days) - 1) * 100


def equity_at(curve, bank, t):
    """Equity right after the last trade closed before t (bank before the first one)."""
    e = bank
    for tt, v in curve:
        if tt > t:
            break
        e = v
    return e


def ladder_risk(entries, weights, stop):
    """% from the full-ladder weighted average to the stop."""
    a = sum(p * w for p, w in zip(entries, weights)) / sum(weights)
    return abs(a - stop) / a * 100


# ======================================================
# HELPERS
# ======================================================
def parse_weights(spec):
    out = []
    for part in [p.strip() for p in spec.split(";") if p.strip()]:
        if part.lower() in ("even", "equal"):
            out.append(("even", None))
            continue
        w = [float(x) for x in part.split(",") if x.strip()]
        if not w or any(x <= 0 for x in w):
            raise SystemExit(f"--weights: bad variant '{part}'")
        out.append(("/".join(f"{x:g}" for x in w), w))
    return out or [("even", None)]


def shares(w, n):
    """First n weights rescaled to 1; shorter list -> the last weight repeated; None -> equal."""
    if w is None:
        return [1.0 / n] * n
    w = (list(w) + [w[-1]] * n)[:n]
    s = sum(w)
    return [x / s for x in w]


def floats(spec):
    return [float(x) for x in str(spec).split(",") if x.strip()]


def mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


# ======================================================
# MAIN
# ======================================================
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("signals", help="CSV / JSONL / JSON file with the signals")
    ap.add_argument("--out", default="dca_backtest_out", help="output folder")
    ap.add_argument("--cache", default=str(Path.home() / ".cache" / "dca_backtest"), help="candle cache folder")
    ap.add_argument("--weights", default="even",
                    help="entry weights, variants separated by ';': 'even' or comma list (E1,E2,..), e.g. "
                         "\"40,30,20,10\". Shorter ladders take the first N weights rescaled. First = base")
    ap.add_argument("--trigger-mult", type=float, default=1.0,
                    help="trigger rule when the signal has no trigger_pct: smallest gap between entries x this")
    ap.add_argument("--trail-frac", type=float, default=0.5,
                    help="trail = this x trigger when the signal has no trail_pct (0.5 = half)")
    ap.add_argument("--trigger-mults", default="", help="compare trigger multiples, e.g. 0.8,1,1.2,1.5")
    ap.add_argument("--trail-fracs", default="", help="compare trailing widths as a fraction of the trigger, e.g. 0.3,0.5,0.7")
    ap.add_argument("--tp-pcts", default="", help="compare a fixed take-profit (%% from the average) instead of the trailing")
    ap.add_argument("--tp-ratios", default="even",
                    help="signals with take-profits (column tps): share closed at TP1..TPn, by target number like "
                         "Cornix ratios, e.g. \"50,30,20\"; fewer TPs -> first N rescaled. Variants separated by ';'")
    ap.add_argument("--stop-mode", default="none",
                    help="stop after take-profits (signals with tps), Cornix types: none | breakeven:target:1 | "
                         "breakeven:percent:0.5 | moving_target | moving_2_target | percent_below_highest:0.5:target:1 "
                         "| percent_below_triggers:0.4:target:1. Variants separated by ';' (first = base). A signal's "
                         "own stop_mode column is used in the base run")
    ap.add_argument("--ignore-tps", action="store_true",
                    help="ignore the signals' take-profits and use the trailing rule for every signal")
    ap.add_argument("--exchange", choices=("bybit", "binance"), default="bybit",
                    help="public 1m candles from Bybit (default) or Binance USDT-M futures (no API key). Prices differ "
                         "slightly between exchanges: use the exchange the signals were traded on when you can")
    ap.add_argument("--candles-dir", help="no network: read 1m candles from <dir>/<SYMBOL>.csv "
                                          "(ts,open,high,low,close; ts in ms, s or ISO UTC) or <SYMBOL>.json")
    ap.add_argument("--export-requests", help="write the candle windows the signals need (symbol, from, to, minutes) "
                                              "to this CSV and exit - fill --candles-dir from any source")
    ap.add_argument("--fee-pct", type=float, default=0.11, help="round-trip fee, %% of the position (Bybit taker 2 x 0.055)")
    ap.add_argument("--sl-slip-pct", type=float, default=0.15, help="extra slippage on stops, %% of the position")
    ap.add_argument("--tp-fee-saving", type=float, default=0.035, help="fee saved on a limit take-profit (taker-maker)")
    ap.add_argument("--horizon", type=int, default=2880, help="minutes a trade may stay open")
    ap.add_argument("--cancel-min", type=int, default=60,
                    help="when E1 is a limit (e1_market false): cancel if no entry fills within N minutes; 0 = off")
    ap.add_argument("--bank", type=float, default=100.0)
    ap.add_argument("--margin-pct", type=float, default=10.0, help="margin per trade, %% of the current equity")
    ap.add_argument("--leverage", type=float, default=5.0)
    ap.add_argument("--max-positions", type=int, default=6)
    ap.add_argument("--cooldown-h", type=float, default=0.0, help="per-symbol cooldown between trades (hours)")
    ap.add_argument("--allow-same-symbol", action="store_true", help="allow a second open trade on the same symbol")
    ap.add_argument("--sizing", choices=("margin", "risk"), default="margin",
                    help="margin = --margin-pct of equity per trade; risk = Cornix Risk Percentage: the stop of the "
                         "full ladder loses --risk-pct of equity (risk measured from the full-ladder average)")
    ap.add_argument("--risk-pct", type=float, default=3.0, help="with --sizing risk: loss at the stop, %% of equity")
    ap.add_argument("--max-margin-pct", type=float, default=0.0,
                    help="with --sizing risk: cap of the margin of one trade, %% of equity (0 = no cap)")
    ap.add_argument("--min-order-usd", type=float, default=0.0,
                    help="exchange minimum order value (e.g. 5 for many Bybit perps); a trade whose smallest order is "
                         "below it is skipped. Use with a real --bank in USDT")
    ap.add_argument("--split-dates", default="",
                    help="extra report by periods, e.g. 2026-10-01,2026-11-15 (a rule change, a new market regime)")
    args = ap.parse_args()

    sigs, bad = load_signals(args.signals)
    if not sigs:
        raise SystemExit("no valid signals")
    SOURCE["exchange"], SOURCE["candles_dir"] = args.exchange, args.candles_dir
    if args.export_requests:
        with open(args.export_requests, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["symbol", "from_utc", "to_utc", "minutes"])
            for s in sigs:
                a_ = s["t0"].replace(second=0, microsecond=0) + timedelta(minutes=1)
                w.writerow([s["symbol"], f"{a_:%Y-%m-%d %H:%M}",
                            f"{a_ + timedelta(minutes=args.horizon - 1):%Y-%m-%d %H:%M}", args.horizon])
        raise SystemExit(f"[OUT] {args.export_requests}: {len(sigs)} candle windows "
                         f"({len(set(s['symbol'] for s in sigs))} symbols, {len(sigs) * args.horizon} 1m candles)")
    wvars = parse_weights(args.weights)
    gm, tf, tps = floats(args.trigger_mults), floats(args.trail_fracs), floats(args.tp_pcts)
    tpvars = parse_weights(args.tp_ratios)
    try:
        smvars = [(stop_mode_label(m), m) for m in (parse_stop_mode(x) for x in args.stop_mode.split(";") if x.strip())]
    except ValueError as e:
        raise SystemExit(f"--stop-mode: {e}")
    smvars = smvars or [("none", None)]
    if args.ignore_tps:
        for s in sigs:
            s["tps"] = []
    session = requests.Session() if requests else None
    print(f"[LOAD] {len(sigs)} signals ({bad} skipped) | {sigs[0]['t0']:%Y-%m-%d} .. {sigs[-1]['t0']:%Y-%m-%d}")

    trades, errors = [], defaultdict(int)
    t_start = time.time()
    for n, s in enumerate(sigs, 1):
        if n % 25 == 0:
            el = time.time() - t_start
            print(f"[RUN] {n}/{len(sigs)} | {el / 60:.1f} min, ~{el / n * (len(sigs) - n) / 60:.0f} min left", flush=True)
        try:
            bars = get_1m(s["symbol"], s["t0"], args.horizon, args.cache, session)
        except Exception as e:
            errors[f"candles: {str(e)[:50]}"] += 1
            continue
        if not bars:
            errors["no candles yet"] += 1
            continue
        entries, sign = s["entries"], s["sign"]
        gaps = [abs(b / a - 1) * 100 for a, b in zip(entries, entries[1:])]
        base_gap = min(gaps) if gaps else None
        has_tp = bool(s["tps"])
        if s["trigger_pct"]:
            trig = s["trigger_pct"]
        elif base_gap:
            trig = base_gap * args.trigger_mult
        elif has_tp:
            trig = 0.0
        else:
            errors["one entry and no trigger_pct"] += 1
            continue
        trail = s["trail_pct"] or trig * args.trail_frac
        if not s["e1_market"] and args.cancel_min > 0:
            first = entries[0]
            if not any(sign * ((b[3] if sign > 0 else b[2]) - first) <= 0 for b in bars[:args.cancel_min]):
                errors[f"cancelled: limit E1 not filled in {args.cancel_min} min"] += 1
                continue
        common = dict(stop=s["stop"], sign=sign, fee=args.fee_pct, slip=args.sl_slip_pct, e1_market=s["e1_market"])
        own_sm = smvars[0][1] if s["stop_mode"] == "default" else s["stop_mode"]
        tpw0 = shares(tpvars[0][1], len(s["tps"])) if has_tp else None

        def run(w, trigger, trail_, tp_pct=0.0, tp_fee_saving=0.0, tpw=None, sm="own"):
            if has_tp and tp_pct == 0:
                return replay_tps(bars, entries, w, s["stop"], s["tps"], tpw or tpw0, sign, args.fee_pct,
                                  args.sl_slip_pct, s["e1_market"], own_sm if sm == "own" else sm,
                                  args.tp_fee_saving)
            return replay(bars, entries, w, trigger=trigger, trail=trail_, tp_pct=tp_pct,
                          tp_fee_saving=tp_fee_saving, **common)

        var = {}
        for name, w in wvars:
            var[f"w:{name}"] = run(shares(w, len(entries)), trig, trail)
        w0 = shares(wvars[0][1], len(entries))
        if base_gap:
            for m in gm:
                tg = base_gap * m
                var[f"g:{m:g}"] = run(w0, tg, tg * args.trail_frac)
        for f in tf:
            var[f"t:{f:g}"] = run(w0, trig, trig * f)
        for p in tps:
            var[f"p:{p:g}"] = run(w0, trig, trail, tp_pct=p, tp_fee_saving=args.tp_fee_saving)
        if len(tpvars) > 1:
            for name, w in tpvars:
                var[f"r:{name}"] = run(w0, trig, trail, tpw=shares(w, len(s["tps"])) if has_tp else None)
        if len(smvars) > 1:
            for name, m in smvars:
                var[f"s:{name}"] = run(w0, trig, trail, sm=m)
        res = var[f"w:{wvars[0][0]}"]
        if res["reason"] in ("nofill", "nodata"):
            errors["entries never filled"] += 1
            continue
        for name, w in wvars:
            var[f"w:{name}"]["weights"] = shares(w, len(entries))
            var[f"w:{name}"]["risk_dist"] = ladder_risk(entries, var[f"w:{name}"]["weights"], s["stop"])
        trades.append({**s, **res, "trigger": trig, "trail": trail, "variants": var,
                       "weights": w0, "risk_dist": ladder_risk(entries, w0, s["stop"]),
                       "t1": s["t0"] + timedelta(minutes=max(1, res["minutes"]))})

    if not trades:
        raise SystemExit("no trades could be replayed: " + json.dumps(dict(errors)))
    split = sorted(t["t0"] for t in trades)[len(trades) // 2]
    sim = lambda tr: simulate(tr, args.bank, args.margin_pct, args.leverage, args.max_positions,
                              args.cooldown_h, not args.allow_same_symbol, args.sizing, args.risk_pct,
                              args.max_margin_pct, args.min_order_usd)

    def vtrades(key):
        return [dict(t, pnl=t["variants"][key]["pnl"], reason=t["variants"][key]["reason"],
                     weights=t["variants"][key].get("weights", t["weights"]),
                     risk_dist=t["variants"][key].get("risk_dist", t["risk_dist"]),
                     t1=t["t0"] + timedelta(minutes=max(1, t["variants"][key]["minutes"]))) for t in trades]

    def row(label, trs):
        r = sim(trs)
        g = [t for t in r["taken"] if t["reason"] != "open"]
        st = [t for t in g if t["reason"] == "sl"]
        a = [t["pnl"] for t in g if t["t0"] < split]
        b = [t["pnl"] for t in g if t["t0"] >= split]
        return (f"| {label} | {len(g)} | {len(st)} ({100 * len(st) / max(len(g), 1):.1f}%) | "
                f"{mean([t['pnl'] for t in g]):+.3f}% | {mean(a):+.3f}% / {mean(b):+.3f}% | "
                f"{(r['eq'] / args.bank - 1) * 100:+.1f}% | {r['dd']:.1f}% |"), r

    base = sim(trades)
    done = [t for t in trades if t["reason"] != "open"]
    t_first, t_last = trades[0]["t0"], max(t["t1"] for t in trades)
    daily = daily_compounded(args.bank, base["eq"], t_first, t_last)
    fmt_pct = lambda v: "-" if v is None else f"{v:+.2f}%"
    stops = [t for t in done if t["reason"] == "sl"]
    L = [f"# DCA backtest: {Path(args.signals).name}",
         "",
         f"Period {trades[0]['t0']:%Y-%m-%d} .. {trades[-1]['t0']:%Y-%m-%d} | signals {len(sigs)} | replayed "
         f"{len(trades)} | halves: A before {split:%Y-%m-%d}, B from it",
         "",
         f"Rules: weights {wvars[0][0]} | trigger = smallest entry gap x {args.trigger_mult:g} (unless the signal "
         f"sets trigger_pct), trail = {args.trail_frac:g} x trigger | fee {args.fee_pct:g}% + stop slippage "
         f"{args.sl_slip_pct:g}% | horizon {args.horizon} min",
         f"Signals with take-profits: {sum(bool(t['tps']) for t in trades)} - exit by TP1..TPn, ratios "
         f"{tpvars[0][0]}, stop {smvars[0][0]} (a signal's own stop_mode wins), unfilled entries cancelled at TP1"
         if any(t["tps"] for t in trades) else "Exit: trailing rule (no take-profits in the signals)",
         f"Candles: " + (f"files in {args.candles_dir}" if args.candles_dir else
                         f"{args.exchange} public API, 1m"),
         f"Portfolio: bank {args.bank:g}, "
         + (f"risk {args.risk_pct:g}% of equity at the stop (from the full-ladder average)"
            + (f", margin cap {args.max_margin_pct:g}%" if args.max_margin_pct else "")
            if args.sizing == "risk" else f"margin {args.margin_pct:g}% of current equity")
         + f", x{args.leverage:g}, max {args.max_positions} positions, cooldown {args.cooldown_h:g} h"
         + ("" if args.allow_same_symbol else ", one position per symbol")
         + (f", min order {args.min_order_usd:g} USD" if args.min_order_usd else "")
         + ", free-margin check",
         ""]
    if errors:
        L += ["Not replayed: " + " | ".join(f"{k}: {v}" for k, v in errors.items()), ""]
    L += ["## Summary", "",
          "| | value |", "|---|---|",
          f"| closed trades (all signals) | {len(done)} |",
          f"| win rate | {100 * sum(t['pnl'] > 0 for t in done) / max(len(done), 1):.1f}% |",
          f"| stops | {len(stops)} ({100 * len(stops) / max(len(done), 1):.1f}%) |",
          f"| mean trade (% of planned position) | {mean([t['pnl'] for t in done]):+.3f}% |",
          f"| mean win / mean stop | {mean([t['pnl'] for t in done if t['pnl'] > 0]):+.3f}% / "
          f"{mean([t['pnl'] for t in stops]):+.3f}% |",
          f"| portfolio: taken / skipped | {len(base['taken'])} / {sum(base['skipped'].values())} "
          f"{base['skipped'] if base['skipped'] else ''} |",
          f"| portfolio: final equity | {base['eq']:.2f} ({(base['eq'] / args.bank - 1) * 100:+.1f}%) |",
          f"| portfolio: max drawdown | {base['dd']:.1f}% |",
          f"| portfolio: per day (compounded) | {fmt_pct(daily)} |",
          f"| margin per trade: mean / max | {base['margin_mean']:.1f}% / {base['margin_max']:.1f}% of equity |",
          f"| full-ladder average to stop: min / median | {min(t['risk_dist'] for t in trades):.2f}% / "
          f"{sorted(t['risk_dist'] for t in trades)[len(trades) // 2]:.2f}% |",
          f"| still open at the horizon | {sum(t['reason'] == 'open' for t in trades)} |",
          ""]
    fills = defaultdict(list)
    for t in done:
        fills[t["filled"]].append(t["pnl"])
    L += ["## By entries filled", "", "| filled | trades | stops | mean |", "|---|---|---|---|"]
    for k in sorted(fills):
        L.append(f"| {k} | {len(fills[k])} | {sum(1 for t in done if t['filled'] == k and t['reason'] == 'sl')} | "
                 f"{mean(fills[k]):+.3f}% |")
    L.append("")

    tp_tr = [t for t in done if t["tps"]]
    if tp_tr:
        L += ["## Take-profits reached (signals with tps)", "",
              "| TPs reached | trades | ended by | mean |", "|---|---|---|---|"]
        byhit = defaultdict(list)
        for t in tp_tr:
            byhit[t.get("tps_hit", 0)].append(t)
        for k in sorted(byhit):
            g = byhit[k]
            rs = defaultdict(int)
            for t in g:
                rs[t["reason"]] += 1
            L.append(f"| {k} | {len(g)} | {', '.join(f'{r} {n}' for r, n in sorted(rs.items()))} | "
                     f"{mean([t['pnl'] for t in g]):+.3f}% |")
        L += ["", "_ended by: tp = all targets, sl = original stop, stop_after_tp = moved stop after a TP, "
              "moved_stop = stop moved by a % trigger before TP1, open = still open at the horizon._", ""]
    head = ["| variant | taken | stops | mean | mean A / B | equity | max dd |", "|---|---|---|---|---|---|---|"]
    sections = []
    if len(wvars) > 1:
        sections.append(("Entry weights", [(f"weights {n}", f"w:{n}") for n, _ in wvars]))
    if gm:
        sections.append(("Trigger multiple (x smallest entry gap, trail = trail-frac x trigger)",
                         [(f"trigger {m:g}x", f"g:{m:g}") for m in gm]))
    if tf:
        sections.append(("Trailing width (fraction of the trigger)", [(f"trail {f:g}x", f"t:{f:g}") for f in tf]))
    if tps:
        sections.append(("Fixed take-profit instead of the trailing (or of the signal's TPs)",
                         [(f"TP {p:g}%", f"p:{p:g}") for p in tps]))
    if len(tpvars) > 1:
        sections.append(("Take-profit ratios (signals with tps)", [(f"TP ratios {n}", f"r:{n}") for n, _ in tpvars]))
    if len(smvars) > 1:
        sections.append(("Stop after take-profits (signals with tps)", [(n, f"s:{n}") for n, _ in smvars]))
    for title, items in sections:
        L += [f"## {title}", "", *head, row("base (as above)", trades)[0]]
        for label, key in items:
            L.append(row(label, vtrades(key))[0])
        L += ["", "_Prefer a variant only if it is better in BOTH halves (A and B) with no more stops._", ""]

    months = defaultdict(list)
    for t in done:
        months[t["t0"].strftime("%Y-%m")].append(t)
    L += ["## By month", "",
          "| month | trades | stops | mean | sum | equity at month end | month | per day |",
          "|---|---|---|---|---|---|---|---|"]
    for m in sorted(months):
        g = months[m]
        m0 = datetime.strptime(m + "-01", "%Y-%m-%d").replace(tzinfo=timezone.utc)
        m1 = (m0 + timedelta(days=32)).replace(day=1)
        e0, e1 = equity_at(base["curve"], args.bank, m0), equity_at(base["curve"], args.bank, m1)
        days = (min(m1, t_last) - max(m0, t_first)).total_seconds() / 86400
        pd_ = ((e1 / e0) ** (1 / days) - 1) * 100 if e0 > 0 and e1 > 0 and days >= 1 else None
        L.append(f"| {m} | {len(g)} | {sum(t['reason'] == 'sl' for t in g)} | {mean([t['pnl'] for t in g]):+.3f}% | "
                 f"{sum(t['pnl'] for t in g):+.2f}% | {e1:.2f} | {(e1 / e0 - 1) * 100 if e0 > 0 else 0:+.1f}% | "
                 f"{fmt_pct(pd_)} |")
    cuts = sorted(parse_time(x) for x in args.split_dates.split(",") if x.strip())
    if cuts:
        edges = [t_first] + [c for c in cuts if t_first < c < t_last] + [t_last]
        L += ["", "## By period (--split-dates)", "",
              "| period | trades | stops | mean | equity change | per day |", "|---|---|---|---|---|---|"]
        for a, b in zip(edges, edges[1:]):
            g = [t for t in done if a <= t["t0"] < b or (b == t_last and t["t0"] == b)]
            e0, e1 = equity_at(base["curve"], args.bank, a), equity_at(base["curve"], args.bank, b)
            L.append(f"| {a:%Y-%m-%d} .. {b:%Y-%m-%d} | {len(g)} | {sum(t['reason'] == 'sl' for t in g)} | "
                     f"{mean([t['pnl'] for t in g]):+.3f}% | {(e1 / e0 - 1) * 100 if e0 > 0 else 0:+.1f}% | "
                     f"{fmt_pct(daily_compounded(e0, e1, a, b))} |")
    L += ["", "## Stops", "", "| time (UTC) | symbol | side | filled | depth | pnl |", "|---|---|---|---|---|---|"]
    for t in stops[:100]:
        L.append(f"| {t['t0']:%Y-%m-%d %H:%M} | {t['symbol']} | {t['side']} | {t['filled']}/{len(t['entries'])} | "
                 f"{t['depth']:.2f} | {t['pnl']:+.2f}% |")
    L += ["", "---", "",
          "Notes: 1-minute candles do not show the order of prices inside a minute; the replay assumes the "
          "adverse move first (conservative for stops, may slightly overstate tight trailing exits). pnl = % of the "
          "planned (full-ladder) position; unfilled entries count as 0. Only the signals in the file are tested: "
          "if the live system also filters signals (setups, market filters) and the file holds only the sent ones - "
          "or old signals that never went through today's filters - the backtest measures a different set of "
          "trades than the live system would take. Backtest results are not a promise of "
          "future results. Not financial advice."]

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    with (out / "trades.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["time_utc", "symbol", "side", "entries", "stop", "filled", "reason", "pnl_pct", "minutes",
                    "trigger_pct", "trail_pct", "avg_entry", "exit", "depth", "ladder_risk_pct", "tps", "tps_hit"])
        for t in trades:
            w.writerow([f"{t['t0']:%Y-%m-%d %H:%M}", t["symbol"], t["side"], ";".join(f"{x:g}" for x in t["entries"]),
                        t["stop"], t["filled"], t["reason"], round(t["pnl"], 4), t["minutes"], round(t["trigger"], 4),
                        round(t["trail"], 4), t.get("avg_entry"), t.get("exit"), round(t["depth"], 3),
                        round(t["risk_dist"], 4), ";".join(f"{x:g}" for x in t["tps"]), t.get("tps_hit", "")])
    with (out / "equity.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["time_utc", "equity"])
        for t, e in base["curve"]:
            w.writerow([f"{t:%Y-%m-%d %H:%M}", round(e, 4)])
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(figsize=(10, 4))
        ax.plot([t for t, _ in base["curve"]], [e for _, e in base["curve"]], color="#22C55E")
        ax.set_title("Portfolio equity (backtest)")
        ax.grid(alpha=0.3)
        fig.tight_layout()
        fig.savefig(out / "equity.png", dpi=120)
    except Exception:
        pass
    print("\n".join(L[:40]))
    print(f"\n[OUT] {out / 'report.md'} | trades.csv | equity.csv")


if __name__ == "__main__":
    main()
