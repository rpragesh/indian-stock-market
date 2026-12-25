#!/usr/bin/env python3
"""nse-backtest momentum: does holding the strongest stocks beat holding NIFTY?

A monthly portfolio, not a trade-by-trade setup. On the last trading day of
each month:

    1. rank every stock by momentum: the return from 12 months ago to 1
       month ago (12-1, the classic measure) or over the last 6 months
    2. sell holdings that dropped out of the top --keep (a buffer, so a
       stock that slips from 10th to 12th is not churned)
    3. buy the best-ranked stocks not held, equal rupee slots, whole shares,
       at the NEXT day's open (no look-ahead)

--filter nifty sells everything into cash when NIFTY closes under its
200-day average at a rebalance, and buys again when it is back above.

Costs are real: every closed position pays delivery charges for --broker
(STT both sides, stamp duty, exchange fees, GST, the DP fee on each sale)
on its actual size, plus --slip-pct on each fill. Cash earns nothing.

Reported against NIFTY bought and held over the same months (price index,
no dividends, so it slightly understates the index; the stocks are also
price only). The test period is the last part of the dates, untouched.

    python3 momentum.py --dir data/1d --top 10 --capital 50000
    python3 momentum.py --dir data/1d --top 20 --lookback 6 --filter nifty --json mom.json

Today's NIFTY 100 list is used for every past date. That flatters momentum
more than most strategies, because today's members include the stocks that
rose into the index. Treat a narrow win as no win. Not financial advice.
"""

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "nse-setup"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import charges  # noqa: E402
from swing import INDEX_FILES, load, sma  # noqa: E402


def month_ends(dates):
    out = []
    for a, b in zip(dates, dates[1:]):
        if a[:7] != b[:7]:
            out.append(a)
    return out


def run(data, nifty, a, dates):
    """Simulate the portfolio over `dates` (all trading days). Returns daily NAV and the trade log."""
    idx = {s: {b["d"]: b for b in bars} for s, bars in data.items()}
    ncl = {b["d"]: b["c"] for b in nifty}
    nd = [b["d"] for b in nifty]
    nifty_up = {}
    closes = [b["c"] for b in nifty]
    for i, d in enumerate(nd):
        s = sma(closes, i, 200)
        nifty_up[d] = bool(s and closes[i] > s)
    ends = set(month_ends(dates))
    look = 21 * a.lookback
    skip = 21 if a.lookback == 12 else 0
    cash, pos, log, nav = a.capital, {}, [], []
    charges_paid = 0.0
    pending = None
    last_px = {}
    for k, d in enumerate(dates):
        # 1. execute yesterday's decisions at today's open
        if pending is not None:
            sells, buys = pending
            for s in sells:
                p = pos.pop(s)
                bar = idx[s].get(d)
                px = (bar["o"] if bar else last_px[s]) * (1 - a.slip)
                c = charges.trade_charges(a.broker, p["px"], px, p["qty"], "delivery", "NSE")
                cash += p["qty"] * px - c["total_charges"] + 0.0
                charges_paid += c["total_charges"]
                log.append({"date": d, "symbol": s, "side": "sell", "qty": p["qty"], "px": round(px, 2),
                            "pnl_net": round(c["net_pnl"], 2)})
            slots = a.top - len(pos)
            for s in buys:
                if slots <= 0:
                    break
                bar = idx[s].get(d)
                if not bar:
                    continue
                px = bar["o"] * (1 + a.slip)
                budget = cash / slots
                qty = int(budget // px)
                slots -= 1
                if qty < 1:
                    continue
                cash -= qty * px
                pos[s] = {"qty": qty, "px": px}
                log.append({"date": d, "symbol": s, "side": "buy", "qty": qty, "px": round(px, 2)})
            pending = None
        # 2. mark to market (exit charges are paid when a position is sold)
        value = cash
        for s, p in pos.items():
            bar = idx[s].get(d)
            if bar:
                last_px[s] = bar["c"]
            px = last_px.get(s, p["px"])
            value += p["qty"] * px
        for s in data:
            bar = idx[s].get(d)
            if bar:
                last_px[s] = bar["c"]
        nav.append((d, value, ncl.get(d)))
        # 3. decide at the month's last close
        if d in ends and k + 1 < len(dates):
            if a.filter == "nifty" and not nifty_up.get(d, True):
                pending = (list(pos), [])
                continue
            scores = []
            for s in data:
                hist = [x for x in data[s] if x["d"] <= d]
                if len(hist) <= look or hist[-1]["d"] != d:
                    continue
                now, then = hist[-1 - skip]["c"], hist[-1 - look]["c"]
                if then > 0:
                    scores.append((now / then - 1, s))
            scores.sort(reverse=True)
            ranked = [s for _, s in scores]
            keep = set(ranked[:a.keep])
            sells = [s for s in pos if s not in keep]
            buys = [s for s in ranked[:a.top] if s not in pos]
            pending = (sells, buys)
    return nav, log, charges_paid, pos


def equal_weight(data, dates):
    """date -> value of Rs 1 split equally over every stock trading on the first date, held (the survivorship control)."""
    idx = {s: {b["d"]: b["c"] for b in bars} for s, bars in data.items()}
    base = {s: idx[s][dates[0]] for s in idx if dates[0] in idx[s]}
    last, out = dict(base), {}
    for d in dates:
        for s in base:
            if d in idx[s]:
                last[s] = idx[s][d]
        out[d] = sum(last[s] / base[s] for s in base) / len(base)
    return out


def ew_ret(ew, start, end):
    ds = [d for d in ew if start <= d <= end]
    return round((ew[ds[-1]] / ew[ds[0]] - 1) * 100, 1) if len(ds) > 1 else None


def perf(nav, start, end):
    seg = [x for x in nav if start <= x[0] <= end and x[2]]
    if len(seg) < 2:
        return {}
    v0, v1 = seg[0][1], seg[-1][1]
    n0, n1 = seg[0][2], seg[-1][2]
    years = len(seg) / 248.0
    peak = dd = 0.0
    npk = ndd = 0.0
    for _, v, n in seg:
        peak, npk = max(peak, v), max(npk, n)
        dd, ndd = max(dd, 1 - v / peak), max(ndd, 1 - n / npk)
    return {"from": seg[0][0], "to": seg[-1][0], "years": round(years, 2),
            "ret_pct": round((v1 / v0 - 1) * 100, 1), "cagr_pct": round(((v1 / v0) ** (1 / years) - 1) * 100, 1),
            "max_dd_pct": round(dd * 100, 1), "nifty_ret_pct": round((n1 / n0 - 1) * 100, 1),
            "nifty_cagr_pct": round(((n1 / n0) ** (1 / years) - 1) * 100, 1), "nifty_max_dd_pct": round(ndd * 100, 1)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--keep", type=int, help="sell only when a holding falls out of this rank (default 1.5x top)")
    ap.add_argument("--lookback", type=int, default=12, choices=(6, 12), help="months; 12 means 12-1")
    ap.add_argument("--filter", default="none", choices=("none", "nifty"))
    ap.add_argument("--capital", type=float, default=50000)
    ap.add_argument("--broker", default="zerodha")
    ap.add_argument("--slip-pct", type=float, default=0.1)
    ap.add_argument("--test-from", default="2025-04-01", help="first date of the untouched test period")
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    a.keep = a.keep or int(round(a.top * 1.5))
    a.slip = a.slip_pct / 100.0

    nifty = load(os.path.join(a.dir, "NIFTY.csv"))
    data = {}
    for f in sorted(os.listdir(a.dir)):
        if f.endswith(".csv") and f[:-4] not in INDEX_FILES:
            bars = load(os.path.join(a.dir, f))
            if bars:
                data[f[:-4]] = bars
    dates = [b["d"] for b in nifty]
    start = dates[min(len(dates) - 1, 21 * 12 + 5)]   # the first year only feeds the 12-month ranking
    sim = [d for d in dates if d >= start]
    nav, log, paid, held = run(data, nifty, a, sim)
    design = perf(nav, start, [d for d in sim if d < a.test_from][-1])
    test = perf(nav, a.test_from, sim[-1])
    whole = perf(nav, start, sim[-1])
    ew = equal_weight(data, sim)
    for p in (design, test, whole):
        if p:
            p["equal_weight_ret_pct"] = ew_ret(ew, p["from"], p["to"])
    buys = sum(1 for x in log if x["side"] == "buy")
    print("Momentum: top %d of %d stocks (sell below rank %d), %s, filter %s, Rs %.0f capital, broker %s delivery, "
          "slippage %.2f%%. %d buys, Rs %.0f charges paid." % (
              a.top, len(data), a.keep, "12-1 month" if a.lookback == 12 else "6 month", a.filter, a.capital,
              a.broker, a.slip_pct, buys, paid))
    for name, p in (("design", design), ("test", test), ("whole", whole)):
        if p:
            print("  %-6s %s to %s: portfolio %+6.1f%% (%+5.1f%%/yr, worst drop %4.1f%%) | NIFTY %+6.1f%% (%+5.1f%%/yr, "
                  "worst drop %4.1f%%) | all %d stocks held equally %+6.1f%% | %s" % (
                      name, p["from"], p["to"], p["ret_pct"], p["cagr_pct"], p["max_dd_pct"], p["nifty_ret_pct"],
                      p["nifty_cagr_pct"], p["nifty_max_dd_pct"], len(data), p["equal_weight_ret_pct"],
                      "beats NIFTY" if p["ret_pct"] > p["nifty_ret_pct"] else "trails NIFTY"))
    print("  'All stocks held equally' is the survivorship check: today's index members bought on day one. Momentum "
          "earns its keep only by beating that line too. Not financial advice.")
    print("  holding now: %s" % (", ".join(sorted(held)) or "cash"))
    if a.json:
        with open(a.json, "w") as fh:
            json.dump({"design": design, "test": test, "whole": whole, "trades": log, "charges": paid,
                       "nav": nav[::5]}, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
