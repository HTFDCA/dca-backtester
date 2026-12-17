"""Offline tests (no network): python3 tests/test_backtest.py"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import dca_backtest as B  # noqa: E402


def bar(i, o, h, l, c):
    return (i * 60_000, o, h, l, c)


def test_long_trailing_exit():
    # long, E1 100 (market), E2 99, stop 97; trigger 1 %, trail 0.5 %
    bars = [bar(0, 100, 100.2, 99.8, 100), bar(1, 100, 101.2, 99.9, 101.1), bar(2, 101.1, 101.6, 101.0, 101.5),
            bar(3, 101.5, 101.5, 100.9, 101.0)]
    r = B.replay(bars, [100, 99], [0.5, 0.5], 97, 1.0, 0.5, 1, 0.0, 0.0)
    assert r["reason"] == "trail", r
    assert r["filled"] == 1
    assert abs(r["exit"] - 101.6 * 0.995) < 1e-9
    assert abs(r["pnl"] - 0.5 * (101.6 * 0.995 / 100 - 1) * 100) < 1e-9


def test_long_stop_after_full_ladder():
    bars = [bar(0, 100, 100.1, 98.9, 99), bar(1, 99, 99.2, 96.5, 96.8)]
    r = B.replay(bars, [100, 99], [0.5, 0.5], 97, 1.0, 0.5, 1, 0.1, 0.2)
    assert r["reason"] == "sl" and r["filled"] == 2, r
    exp = 1.0 * (97 / 99.5 - 1) * 100 - 0.1 - 0.2
    assert abs(r["pnl"] - exp) < 1e-9


def test_short_trigger_from_average():
    # short, E1 100 market, E2 101 fills, average 100.5; trigger 1 % from the average = 99.495
    bars = [bar(0, 100, 101.1, 99.9, 101), bar(1, 101, 101, 99.6, 99.7), bar(2, 99.7, 99.7, 99.3, 99.35),
            bar(3, 99.35, 99.9, 99.3, 99.8)]
    r = B.replay(bars, [100, 101], [0.5, 0.5], 103, 1.0, 0.4, -1, 0.0, 0.0)
    assert r["reason"] == "trail" and r["filled"] == 2, r
    assert abs(r["exit"] - 99.3 * 1.004) < 1e-9


def test_limit_e1_never_filled():
    bars = [bar(0, 100, 100.5, 100.2, 100.3), bar(1, 100.3, 100.6, 100.25, 100.5)]
    r = B.replay(bars, [100, 99], [0.5, 0.5], 97, 1.0, 0.5, 1, 0.0, 0.0, e1_market=False)
    assert r["reason"] == "nofill"


def test_portfolio_limits():
    t = datetime(2026, 1, 1, tzinfo=timezone.utc)
    tr = [dict(t0=t, t1=t + timedelta(hours=2), symbol="A", pnl=10.0),
          dict(t0=t + timedelta(minutes=5), t1=t + timedelta(hours=1), symbol="A", pnl=10.0),   # same symbol open
          dict(t0=t + timedelta(hours=3), t1=t + timedelta(hours=4), symbol="A", pnl=-10.0),   # cooldown 6 h
          dict(t0=t + timedelta(minutes=10), t1=t + timedelta(hours=1), symbol="B", pnl=10.0)]
    r = B.simulate(tr, 100, 10, 5, 6, 6)
    assert len(r["taken"]) == 2, r["skipped"]
    assert abs(r["eq"] - 110) < 1e-9                       # both opened at equity 100: 2 x 10% of 50


def test_end_to_end_offline(tmp="/tmp/dca_bt_test"):
    import random
    random.seed(1)

    def fake(symbol, start, minutes, cache_dir, session, sleep=0):
        p = 100.0
        out = []
        for i in range(minutes):
            o = p
            c = p * (1 + random.gauss(0.0001, 0.002))
            out.append((i, o, max(o, c) * 1.0008, min(o, c) * 0.9992, c))
            p = c
        return out

    B.get_1m = fake
    csv = Path(tmp) / "s.csv"
    csv.parent.mkdir(parents=True, exist_ok=True)
    csv.write_text("time,symbol,side,entries,stop\n"
                   "2026-01-01 00:00,AAAUSDT,long,100;99;98,96.5\n"
                   "2026-01-02 00:00,BBBUSDT,short,100;101;102,103.5\n"
                   "2026-01-03 00:00,CCCUSDT,long,100;99.2;98.1;97,95.9\n")
    sys.argv = ["x", str(csv), "--out", tmp, "--weights", "30,30,20,20;even", "--trigger-mults", "1,1.5",
                "--trail-fracs", "0.3,0.5", "--tp-pcts", "1", "--horizon", "600"]
    B.main()
    rep = (Path(tmp) / "report.md").read_text()
    assert "## Entry weights" in rep and "## Trigger multiple" in rep and "## Fixed take-profit" in rep
    assert (Path(tmp) / "trades.csv").exists()
    # signals with take-profits, a per-signal stop_mode, TP ratio and stop-mode variants
    csv.write_text("time,symbol,side,entries,stop,tps,stop_mode\n"
                   "2026-01-01 00:00,AAAUSDT,long,100;99;98,96.5,100.6;101.2;102,\n"
                   "2026-01-02 00:00,BBBUSDT,short,100;101;102,103.5,99.4;98.8,moving_target\n"
                   "2026-01-03 00:00,CCCUSDT,long,100;99.2;98.1;97,95.9,,\n")
    sys.argv = ["x", str(csv), "--out", tmp, "--tp-ratios", "50,30,20;even",
                "--stop-mode", "none;breakeven:target:1;moving_2_target;percent_below_highest:0.3:target:1",
                "--horizon", "600"]
    B.main()
    rep = (Path(tmp) / "report.md").read_text()
    assert "## Take-profit ratios" in rep and "## Stop after take-profits" in rep and "TPs reached" in rep, rep
    assert "tps_hit" in (Path(tmp) / "trades.csv").read_text()


def test_risk_sizing_loses_risk_pct_at_stop():
    # full-ladder average to stop 5 %, risk 2 % of equity -> position 40 % of equity;
    # a stop of exactly -5 % of the position loses 2 % of equity
    t = datetime(2026, 1, 1, tzinfo=timezone.utc)
    tr = [dict(t0=t, t1=t + timedelta(hours=1), symbol="A", pnl=-5.0, risk_dist=5.0, weights=[0.5, 0.5])]
    r = B.simulate(tr, 100, 10, 5, 6, 0, sizing="risk", risk_pct=2)
    assert abs(r["eq"] - 98) < 1e-9, r
    assert abs(r["margin_max"] - 8) < 1e-9                 # 40 % position / 5x


def test_risk_sizing_margin_cap():
    t = datetime(2026, 1, 1, tzinfo=timezone.utc)
    tr = [dict(t0=t, t1=t + timedelta(hours=1), symbol="A", pnl=10.0, risk_dist=1.0, weights=[1.0])]
    r = B.simulate(tr, 100, 10, 5, 6, 0, sizing="risk", risk_pct=5, max_margin_pct=20)
    assert abs(r["margin_max"] - 20) < 1e-9                # 500 % position would need 100 % margin
    assert abs(r["eq"] - 110) < 1e-9                       # 20 margin x5 = 100 position, +10 %


def test_free_margin_and_min_order():
    t = datetime(2026, 1, 1, tzinfo=timezone.utc)
    tr = [dict(t0=t + timedelta(minutes=i), t1=t + timedelta(hours=5), symbol=s, pnl=1.0,
               risk_dist=2.0, weights=[0.5, 0.5]) for i, s in enumerate("ABC")]
    r = B.simulate(tr, 100, 10, 5, 6, 0, sizing="risk", risk_pct=4)   # 200 % position = 40 % margin each
    assert len(r["taken"]) == 2 and r["skipped"] == {"not enough free margin": 1}, r["skipped"]
    small = B.simulate(tr[:1], 10, 10, 5, 6, 0, min_order_usd=5)      # 5 USD position, orders of 2.5 USD
    assert small["taken"] == [] and small["skipped"] == {"order below exchange minimum": 1}


def test_daily_compounded_and_ladder_risk():
    t = datetime(2026, 1, 1, tzinfo=timezone.utc)
    d = B.daily_compounded(100, 121, t, t + timedelta(days=2))
    assert abs(d - 10) < 1e-9
    assert abs(B.ladder_risk([100, 98], [0.5, 0.5], 95.04) - 4.0) < 1e-9


def test_tps_partial_exits_and_cancel_entries():
    # long E1 100 market, E2 99 never fills; TP1 101 (50%), TP2 102 (50%); no stop move
    bars = [bar(0, 100, 100.5, 99.5, 100.2), bar(1, 100.2, 101.1, 100.1, 101), bar(2, 101, 101.5, 98.5, 99),
            bar(3, 99, 102.2, 99, 102)]
    r = B.replay_tps(bars, [100, 99], [0.5, 0.5], 97, [101, 102], [0.5, 0.5], 1, 0.0, 0.0)
    # E2 at 99 is touched on bar 2 but entries were cancelled at TP1 (bar 1): position stays 0.5
    assert r["reason"] == "tp" and r["tps_hit"] == 2 and r["filled"] == 1, r
    assert abs(r["pnl"] - (0.25 * 1.0 + 0.25 * 2.0)) < 1e-9, r["pnl"]


def test_tps_breakeven_after_tp1():
    bars = [bar(0, 100, 100.2, 99.9, 100), bar(1, 100, 101.2, 100, 101), bar(2, 101, 101, 99.8, 99.9)]
    sm = B.parse_stop_mode("breakeven:target:1")
    r = B.replay_tps(bars, [100], [1.0], 97, [101, 103], [0.5, 0.5], 1, 0.0, 0.0, stop_mode=sm)
    assert r["reason"] == "stop_after_tp" and r["tps_hit"] == 1 and r["exit"] == 100, r
    assert abs(r["pnl"] - 0.5) < 1e-9                    # +1 % on half, 0 on the rest
    r = B.replay_tps(bars, [100], [1.0], 97, [101, 103], [0.5, 0.5], 1, 0.0, 0.0)          # no stop move
    assert r["reason"] == "open", r


def test_tps_moving_targets_short():
    # short E1 100; TP 99 / 98 / 97 by 1/3; moving_target: after TP2 the stop is at TP1 = 99
    bars = [bar(0, 100, 100.1, 99.9, 100), bar(1, 100, 100, 98.9, 99), bar(2, 99, 99, 97.9, 98),
            bar(3, 98, 99.2, 98, 99.1)]
    th = [1 / 3] * 3
    r = B.replay_tps(bars, [100], [1.0], 103, [99, 98, 97], th, -1, 0.0, 0.0,
                     stop_mode=B.parse_stop_mode("moving_target"))
    assert r["reason"] == "stop_after_tp" and r["exit"] == 99 and r["tps_hit"] == 2, r
    assert abs(r["pnl"] - (1 + 2 + 1) / 3) < 1e-9
    # moving_2_target: after TP2 the stop is only at the entry, so the bounce to 99.2 does not close it
    r = B.replay_tps(bars, [100], [1.0], 103, [99, 98, 97], th, -1, 0.0, 0.0,
                     stop_mode=B.parse_stop_mode("moving_2_target"))
    assert r["reason"] == "open" and r["tps_hit"] == 2, r


def test_tps_percent_below_highest_and_stop_modes():
    bars = [bar(0, 100, 100.1, 99.9, 100), bar(1, 100, 101, 100, 101), bar(2, 101, 102, 101, 102),
            bar(3, 102, 102, 101.4, 101.5)]
    sm = B.parse_stop_mode("percent_below_highest:0.5:target:1")
    r = B.replay_tps(bars, [100], [1.0], 97, [101, 105], [0.5, 0.5], 1, 0.0, 0.0, stop_mode=sm)
    assert r["reason"] == "stop_after_tp" and abs(r["exit"] - 102 * 0.995) < 1e-9, r
    for bad in ("moving_target:percent:1", "moving_2_target:target:1", "percent_below_highest", "foo"):
        try:
            B.parse_stop_mode(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    assert B.parse_stop_mode("none") is None
    assert B.parse_stop_mode("percent_below_triggers:0.4:percent:1") == ("percent_below_triggers", 0.4, ("percent", 1.0))


def test_tps_stop_before_tp1():
    bars = [bar(0, 100, 100.1, 98.9, 99), bar(1, 99, 99.2, 96.5, 96.8)]
    r = B.replay_tps(bars, [100, 99], [0.5, 0.5], 97, [101, 102], [0.5, 0.5], 1, 0.1, 0.2)
    assert r["reason"] == "sl" and r["tps_hit"] == 0
    assert abs(r["pnl"] - (97 / 99.5 - 1) * 100 + 0.3) < 1e-9



def test_candles_dir_and_export_requests(tmp="/tmp/dca_bt_files"):
    import importlib
    importlib.reload(B)                                  # the end-to-end test replaced B.get_1m
    d = Path(tmp)
    (d / "candles").mkdir(parents=True, exist_ok=True)
    rows = ["ts,open,high,low,close"]
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    p = 100.0
    for i in range(1, 400):
        ts = t0 + timedelta(minutes=i)
        h = p + (1.6 if i == 30 else 0.1)
        rows.append(f"{ts:%Y-%m-%d %H:%M},{p},{h},{p - 0.1},{p}")
    (d / "candles" / "AAAUSDT.csv").write_text("\n".join(rows))
    (d / "s.csv").write_text("time,symbol,side,entries,stop,tps\n2026-01-01 00:00,AAAUSDT,long,100;99,97,101.5\n")
    sys.argv = ["x", str(d / "s.csv"), "--export-requests", str(d / "req.csv"), "--horizon", "300"]
    try:
        B.main()
    except SystemExit:
        pass
    req = (d / "req.csv").read_text().splitlines()
    assert req[1].startswith("AAAUSDT,2026-01-01 00:01,2026-01-01 05:00,300"), req
    sys.argv = ["x", str(d / "s.csv"), "--candles-dir", str(d / "candles"), "--out", str(d / "out"), "--horizon", "300"]
    B.main()
    tr = (d / "out" / "trades.csv").read_text()
    assert ",tp," in tr, tr
    assert "files in" in (d / "out" / "report.md").read_text()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
