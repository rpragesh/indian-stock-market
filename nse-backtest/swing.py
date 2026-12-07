#!/usr/bin/env python3
"""nse-backtest swing: do simple swing setups on daily bars make money after costs?

Holds for days, not minutes, so delivery charges (STT both sides, stamp duty,
DP fee) are a small share of each trade. Three classic setups, with rules
fixed before testing:

    pullback   uptrend (close > 50-day > 200-day average) and today's low
               touched the 20-day average; buy next day's open
    breakout   close at a new 55-day high on volume at least 1.5x its
               20-day average; buy next day's open
    rsi2       close above the 200-day average and 2-day RSI under 10
               (a sharp dip in an uptrend); buy next day's open, sell on
               the first close above the 5-day average

Stop 2 ATR(14) under the entry (3 ATR for rsi2). Target --rr R (none for
rsi2). Time exit after --hold trading days at the close. A gap through the
stop fills at the open. Every fill --slip-pct worse. Delivery charges for
--broker. Sizing: --risk rupees at the stop, at most --max-pos-pct of
capital in one stock.

--filter nifty takes a signal only when NIFTY closed above its 200-day
average that day.

    python3 swing.py --dir data/1d --broker zerodha
    python3 swing.py --dir data/1d --json swing.json

Each signal is judged on its own, like edge.py. A backtest describes the
past, not the future. Not financial advice.
"""

import argparse
import csv
import json
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "nse-setup"))

import charges  # noqa: E402

INDEX_FILES = ("NIFTY", "INDIAVIX", "BANKNIFTY")
PASS_EXP_R, PASS_PF = 0.15, 1.2


def load(path):
    out = []
    with open(path) as fh:
        for r in csv.DictReader(fh):
            try:
                out.append({"d": r["time"][:10], "o": float(r["open"]), "h": float(r["high"]),
                            "l": float(r["low"]), "c": float(r["close"]), "v": float(r["volume"] or 0)})
            except (ValueError, KeyError):
                continue
    return [b for b in out if b["o"] > 0 and b["h"] >= b["l"]]


def sma(xs, i, n):
    if i + 1 < n:
        return None
    return sum(xs[i + 1 - n:i + 1]) / n


def atr(bars, i, n=14):
    if i < n:
        return None
    trs = [max(bars[k]["h"] - bars[k]["l"], abs(bars[k]["h"] - bars[k - 1]["c"]), abs(bars[k]["l"] - bars[k - 1]["c"]))
           for k in range(i + 1 - n, i + 1)]
    return sum(trs) / n


def rsi(closes, i, n=2):
    if i < n:
        return None
    gains = losses = 0.0
    for k in range(i + 1 - n, i + 1):
        ch = closes[k] - closes[k - 1]
        gains += max(ch, 0)
        losses += max(-ch, 0)
    if losses == 0:
        return 100.0
    return 100 - 100 / (1 + gains / losses)


def signal(name, bars, closes, i):
    """True when `name` fires on bar i's close (all inputs known at that close)."""
    b = bars[i]
    if name == "pullback":
        s20, s50, s200 = sma(closes, i, 20), sma(closes, i, 50), sma(closes, i, 200)
        return bool(s200 and b["c"] > s50 > s200 and b["l"] <= s20 <= b["h"] and b["c"] >= s20)
    if name == "breakout":
        if i < 55:
            return False
        hi = max(x["h"] for x in bars[i - 55:i])
        vavg = sum(x["v"] for x in bars[i - 20:i]) / 20
        return b["c"] > hi and vavg > 0 and b["v"] >= 1.5 * vavg
    if name == "rsi2":
        s200, r = sma(closes, i, 200), rsi(closes, i, 2)
        return bool(s200 and r is not None and b["c"] > s200 and r < 10)
    raise ValueError(name)


def cost(broker, buy, sell, qty):
    return charges.trade_charges(broker, buy, sell, qty, "delivery", "NSE")


def trade(name, bars, closes, i, a):
    """Enter at bar i+1's open; walk forward to stop, target, rsi2 exit or the time exit."""
    if i + 1 >= len(bars):
        return None
    a_ = atr(bars, i)
    if not a_:
        return None
    slip = a.slip_pct / 100.0
    entry = bars[i + 1]["o"] * (1 + slip)
    stop = entry - (3 if name == "rsi2" else 2) * a_
    if stop <= 0:
        return None
    risk = entry - stop
    target = None if name == "rsi2" else entry + a.rr * risk
    qty = min(int(math.floor(a.risk / risk)), int(math.floor(a.capital * a.max_pos_pct / 100.0 / entry)))
    if qty < 1:
        return None
    exit_px, why, j = None, "time", i + 1
    last = min(len(bars) - 1, i + a.hold)
    for j in range(i + 1, last + 1):
        bar = bars[j]
        if bar["l"] <= stop:
            exit_px, why = min(stop, bar["o"]) * (1 - slip), "stop"
            break
        if target and bar["h"] >= target:
            exit_px, why = max(target, bar["o"]), "target"
            break
        if name == "rsi2" and j > i + 1 and bar["c"] > sma(closes, j, 5):
            exit_px, why = bar["c"] * (1 - slip), "rule"
            break
    if exit_px is None:
        if last == len(bars) - 1 and last < i + a.hold:
            return None  # still open at the end of the data
        exit_px = bars[last]["c"] * (1 - slip)
    c = cost(a.broker, entry, exit_px, qty)
    risk_inr = risk * qty
    return {"date": bars[i]["d"], "entry_date": bars[i + 1]["d"], "exit_date": bars[j]["d"], "entry": round(entry, 2),
            "stop": round(stop, 2), "target": round(target, 2) if target else None, "qty": qty, "exit": round(exit_px, 2),
            "outcome": why, "days": j - i, "gross": round(c["gross_pnl"], 2), "charges": round(c["total_charges"], 2),
            "net": round(c["net_pnl"], 2), "r": round(c["net_pnl"] / risk_inr, 3), "cost_share": round(c["total_charges"] / risk_inr, 3)}


def stats(ts):
    n = len(ts)
    if not n:
        return {"n": 0}
    wins = [t for t in ts if t["net"] > 0]
    gw, gl = sum(t["net"] for t in wins), -sum(t["net"] for t in ts if t["net"] <= 0)
    eq = peak = dd = 0.0
    for t in sorted(ts, key=lambda t: t["entry_date"]):
        eq += t["net"]
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {"n": n, "win_pct": round(100.0 * len(wins) / n, 1), "exp_r": round(sum(t["r"] for t in ts) / n, 3),
            "pf": round(gw / gl, 2) if gl > 0 else None, "net": round(sum(t["net"] for t in ts), 2),
            "gross": round(sum(t["gross"] for t in ts), 2), "charges": round(sum(t["charges"] for t in ts), 2),
            "cost_share": round(sum(t["cost_share"] for t in ts) / n, 3), "max_dd": round(dd, 2),
            "avg_days": round(sum(t["days"] for t in ts) / n, 1)}


def verdict(d, t, min_trades):
    if t.get("n", 0) < min_trades:
        return "TOO FEW"
    return "PASS" if (t["exp_r"] >= PASS_EXP_R and (t["pf"] or 0) >= PASS_PF and d.get("n") and d["exp_r"] > 0) else "FAIL"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", required=True, help="folder of SYMBOL.csv daily candles (NIFTY.csv for the filter)")
    ap.add_argument("--setups", default="pullback,breakout,rsi2")
    ap.add_argument("--broker", default="zerodha")
    ap.add_argument("--capital", type=float, default=50000)
    ap.add_argument("--risk", type=float, default=500, help="rupees lost at the stop")
    ap.add_argument("--max-pos-pct", type=float, default=50)
    ap.add_argument("--rr", type=float, default=2.0)
    ap.add_argument("--hold", type=int, default=10, help="time exit, in trading days")
    ap.add_argument("--slip-pct", type=float, default=0.1)
    ap.add_argument("--filter", default="none,nifty")
    ap.add_argument("--design-share", type=float, default=0.6)
    ap.add_argument("--min-trades", type=int, default=150)
    ap.add_argument("--json")
    a = ap.parse_args(argv)

    nifty_up = {}
    npath = os.path.join(a.dir, "NIFTY.csv")
    nifty = load(npath) if os.path.exists(npath) else []
    ncl = [b["c"] for b in nifty]
    for i, b in enumerate(nifty):
        s = sma(ncl, i, 200)
        nifty_up[b["d"]] = bool(s and b["c"] > s)

    data = {}
    for f in sorted(os.listdir(a.dir)):
        if f.endswith(".csv") and f[:-4] not in INDEX_FILES:
            bars = load(os.path.join(a.dir, f))
            if len(bars) > 220:
                data[f[:-4]] = bars
    dates = sorted({b["d"] for bars in data.values() for b in bars})
    if not dates:
        print("no daily candles in %s" % a.dir)
        return 1
    start = dates[min(200, len(dates) - 1)]   # the first 200 days only warm up the averages
    live = [d for d in dates if d >= start]
    cut = live[int(len(live) * a.design_share)]
    bench = ""
    if nifty:
        n0 = next((b["c"] for b in nifty if b["d"] >= cut), None)
        if n0:
            bench = " NIFTY over the test period: %+.1f%%." % ((nifty[-1]["c"] / n0 - 1) * 100)
    head = ("Swing report: %d stocks, daily bars %s to %s, broker %s delivery, slippage %.2f%% a fill, Rs %.0f risk a "
            "trade, %gR target, %d-day time exit. Design %s to %s, test %s to %s.%s" % (
                len(data), start, dates[-1], a.broker, a.slip_pct, a.risk, a.rr, a.hold, start,
                [d for d in live if d < cut][-1], cut, dates[-1], bench))
    print(head)
    print("%-9s %-6s | %-34s | %-62s | %s" % ("setup", "filter", "design: n  win  expR    PF  cost",
                                             "test: n  win  expR    PF  cost/risk  days   net Rs  charges  maxDD", "verdict"))
    rows = []
    for name in a.setups.split(","):
        trades = []
        for sym, bars in data.items():
            closes = [b["c"] for b in bars]
            i = 0
            while i < len(bars) - 1:
                if bars[i]["d"] >= start and signal(name, bars, closes, i):
                    t = trade(name, bars, closes, i, a)
                    if t:
                        t["symbol"] = sym
                        t["nifty_up"] = nifty_up.get(bars[i]["d"], False)
                        trades.append(t)
                        i += t["days"]   # one position per stock at a time
                        continue
                i += 1
        for filt in a.filter.split(","):
            ts = [t for t in trades if filt != "nifty" or t["nifty_up"]]
            d = stats([t for t in ts if t["date"] < cut])
            te = stats([t for t in ts if t["date"] >= cut])
            v = verdict(d, te, a.min_trades)
            rows.append({"setup": name, "filter": filt, "design": d, "test": te, "verdict": v, "trades": ts})

            def f(s):
                return "0" if not s.get("n") else "%4d %4.0f%% %+.2f %5s" % (
                    s["n"], s["win_pct"], s["exp_r"], "-" if s["pf"] is None else "%.2f" % s["pf"])
            print("%-9s %-6s | %-28s %4.0f%% | %-24s %8.0f%% %5.1f %8.0f %8.0f %6.0f | %s" % (
                name, filt, f(d), 100 * d.get("cost_share", 0), f(te), 100 * te.get("cost_share", 0),
                te.get("avg_days", 0), te.get("net", 0), te.get("charges", 0), te.get("max_dd", 0), v))
    print("PASS needs, in the test period alone: %d+ trades, expectancy >= +%.2fR after charges, profit factor >= %.1f, "
          "and a positive design period. Not financial advice." % (a.min_trades, PASS_EXP_R, PASS_PF))
    if a.json:
        with open(a.json, "w") as fh:
            json.dump({"header": head, "cut": cut, "rows": rows}, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
