#!/usr/bin/env python3
"""nse-backtest edge: does a setup make money after costs, out of sample?

Replays every setup bar by bar on saved candles (closed bars only), the same
detectors the scanner uses, and reports the numbers a trading desk asks for:

    trades, win rate, average win and loss in R, expectancy in R after
    charges, profit factor, net rupees, charges paid, worst drawdown

for each setup, target and filter, split into a design period (the first
part of the dates) and an untouched test period (the rest). A setup PASSes
only if the test period alone clears the bar:

    at least --min-trades trades, expectancy >= +0.15R after charges,
    profit factor >= 1.2, and the design period also positive.

Realism the older backtests left out:
    slippage   entry and every non-limit exit fill --slip-pct worse, and a
               bar that opens through the stop fills at its open
    costs      any broker in brokers.json (--broker), and --max-cost-share
               skips trades whose round-trip charges exceed that share of
               the rupee risk (0.15 = charges under 15% of risk)
    market     --filter nifty takes a long only when NIFTY is above its own
               open and yesterday's close at the trigger, and yesterday's
               NIFTY close was above its 20-day average
    in play    --filter inplay keeps a signal only if its stock is among the
               day's --inplay-top stocks by opening relative volume (first
               5-minute bar vs its 14-session average, at least
               --inplay-min-rvol). Filters combine with "+": nifty+inplay.
    stops      --stops setup,atr0.1: the setup's own stop, or entry minus
               0.1 x the 14-session daily ATR (the "stocks in play" paper)
    targets    --rr takes "eod" for no target: hold to the flat-by time

Each signal is judged on its own (no daily trade cap), so trades are not
crowded out by earlier ones. Shorts are reported as what-ifs only.

    python3 edge.py --dir data/5m --config nse/config.json
    python3 edge.py --dir data/5m --broker zerodha --rr 1.5,2,3 --filter none,nifty --max-cost-share 0,0.15
    python3 edge.py --dir data/5m --json report.json

A backtest describes the past, not the future. Not financial advice.
"""

import argparse
import importlib.util
import itertools
import json
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "nse-setup"))

import bars as B  # noqa: E402
import charges  # noqa: E402
import inplay as IP  # noqa: E402
import nselib  # noqa: E402
import setups as S  # noqa: E402
from nselib import market  # noqa: E402

MIN_RISK_PCT = 0.1
ALL = dict(S.DETECTORS, **S.BEAR_DETECTORS, **S.EXPERIMENTAL)
INDEX_FILES = ("NIFTY", "INDIAVIX", "BANKNIFTY")
PASS_EXP_R, PASS_PF = 0.15, 1.2


def side_of(name):
    return "short" if name in S.BEAR_DETECTORS else "long"


def first_trigger(sess, prev, name, p, tick, last_entry):
    for k in range(1, len(sess) + 1):
        if sess[k - 1]["hm"] >= last_entry:
            return None
        r = ALL[name](sess[:k], p, tick, prev)
        if r and r["state"] == "triggered" and r.get("bar") == sess[k - 1]["hm"]:
            return k, r
    return None


def costs(cfg, entry, exit_px, qty, side):
    buy, sell = (entry, exit_px) if side == "long" else (exit_px, entry)
    return charges.trade_charges(cfg["broker"], buy, sell, qty, cfg.get("product", "intraday"),
                                 cfg.get("exchange", "NSE"))


def size(cfg, entry, stop, side):
    risk = abs(entry - stop)
    max_loss = float(cfg["max_loss_per_trade_inr"])
    capital = float(cfg.get("paper_capital_inr", 100000))
    qty = min(int(math.floor(max_loss / risk)),
              int(math.floor(capital * float(cfg.get("max_position_pct", 100)) / 100.0 / entry)))
    while qty > 0 and -costs(cfg, entry, stop, qty, side)["net_pnl"] > max_loss:
        qty -= 1
    return qty


def play(sess, k, entry, stop, target, side, flat_by, slip):
    """Walk the bars after the trigger. Stop before target in the same bar; a gap through the stop fills at the open.
    target None: no target, hold to flat_by."""
    worse = (lambda px: px * (1 - slip)) if side == "long" else (lambda px: px * (1 + slip))
    px = sess[k - 1]["c"]
    for b in sess[k:]:
        if b["hm"] >= flat_by:
            break
        if side == "long":
            if b["l"] <= stop:
                return "stop", worse(min(stop, b["o"])), b["hm"]
            if target is not None and b["h"] >= target:
                return "target", target, b["hm"]
        else:
            if b["h"] >= stop:
                return "stop", worse(max(stop, b["o"])), b["hm"]
            if target is not None and b["l"] <= target:
                return "target", target, b["hm"]
        px = b["c"]
    return "flat", worse(px), flat_by


def nifty_context(folder):
    """date -> {'bars': session, 'prev_close', 'trend_up'} from NIFTY.csv, or {} when it is missing."""
    path = os.path.join(folder, "NIFTY.csv")
    if not os.path.exists(path):
        return {}
    days = B.sessions(B.load(path))
    dates = sorted(days)
    closes = [days[d][-1]["c"] for d in dates]
    out = {}
    for i, d in enumerate(dates):
        prev = closes[i - 1] if i else None
        past = closes[max(0, i - 20):i]
        out[d] = {"bars": days[d], "prev_close": prev,
                  "trend_up": bool(prev and len(past) >= 20 and prev > sum(past) / len(past)),
                  "day_pct": (closes[i] / prev - 1) * 100 if prev else 0.0}
    return out


def nifty_ok(ctx, d, hm, side):
    c = ctx.get(d)
    if not c or c["prev_close"] is None:
        return False
    seen = [b for b in c["bars"] if b["hm"] <= hm]
    if not seen:
        return False
    last, opened = seen[-1]["c"], c["bars"][0]["o"]
    up = last > opened and last > c["prev_close"] and c["trend_up"]
    return up if side == "long" else (last < opened and last < c["prev_close"] and not c["trend_up"])


def day_type(ctx, d):
    c = ctx.get(d)
    if not c:
        return "unknown"
    return "up" if c["day_pct"] > 0.3 else ("down" if c["day_pct"] < -0.3 else "flat")


def signals(cfg, folder, setups_):
    """Every first trigger per stock, day and setup. Computed once, reused by every variant."""
    p, tick = S.params(cfg), nselib.tick(cfg)
    last_entry = cfg.get("no_entries_after", "14:45")
    out, all_dates, rvol = [], set(), {}
    files = sorted(f for f in os.listdir(folder) if f.endswith(".csv") and f[:-4] not in INDEX_FILES)
    for n, f in enumerate(files, 1):
        sym = f[:-4]
        days = B.sessions(B.load(os.path.join(folder, f)))
        dates = sorted(days)
        all_dates.update(dates)
        for i, d in enumerate(dates):
            if i == 0 or len(days[d]) < 3:
                continue
            ip = IP.stats(days, d)
            if ip["open_rvol"] is not None:
                rvol.setdefault(d, []).append((ip["open_rvol"], sym))
            prev = [b for dd in dates[max(0, i - 2):i] for b in days[dd]]
            for name in setups_:
                fired = first_trigger(days[d], prev, name, p, tick, last_entry)
                if fired:
                    k, r = fired
                    out.append({"symbol": sym, "date": d, "setup": name, "k": k, "bar": r["bar"],
                                "entry": r["entry"], "stop": r["stop"], "sess": days[d],
                                "rvol": ip["open_rvol"], "atr_d": ip["atr_daily"], "gap": ip["gap_pct"]})
        print("  scanned %d/%d %s" % (n, len(files), sym), file=sys.stderr)
    ranks = {d: sorted(v, reverse=True) for d, v in rvol.items()}
    return out, sorted(all_dates), ranks


def in_play(ranks, d, sym, top, min_rvol):
    """Is sym among the day's `top` stocks by opening relative volume, at min_rvol or more?"""
    for n, (rv, s) in enumerate(ranks.get(d, [])):
        if n >= top or rv < min_rvol:
            return False
        if s == sym:
            return True
    return False


def stop_for(s, side, stop_mode, tick):
    """The setup's own stop, or entry -/+ m x daily ATR for stop_mode 'atrM' (e.g. atr0.1)."""
    if stop_mode == "setup":
        return s["stop"]
    m = float(stop_mode[3:])
    if not s.get("atr_d"):
        return None
    d = m * s["atr_d"]
    return nselib.to_tick(s["entry"] - d, tick, "down") if side == "long" else nselib.to_tick(s["entry"] + d, tick, "up")


def run_variant(cfg, sigs, ctx, rr, filt, max_cost_share, slip, flat_by, stop_mode="setup", ranks=None,
                top=20, min_rvol=1.0):
    tick = nselib.tick(cfg)
    min_rr = float(cfg.get("min_reward_risk", 1.5))
    trades, skipped = [], {}

    def skip(why):
        skipped[why] = skipped.get(why, 0) + 1

    for s in sigs:
        side = side_of(s["setup"])
        e, st = s["entry"], stop_for(s, side, stop_mode, tick)
        if st is None:
            skip("no stop")
            continue
        risk = abs(e - st)
        if risk <= 0 or (st >= e if side == "long" else st <= e):
            skip("stop on the wrong side")
            continue
        if risk / e * 100 < MIN_RISK_PCT:
            skip("stop under 0.1%")
            continue
        fs = set(filt.split("+"))
        if "nifty" in fs and not nifty_ok(ctx, s["date"], s["bar"], side):
            skip("against the market")
            continue
        if "inplay" in fs and not in_play(ranks or {}, s["date"], s["symbol"], top, min_rvol):
            skip("not in play")
            continue
        fill = e * (1 + slip) if side == "long" else e * (1 - slip)
        t = None if rr is None else nselib.to_tick(e + rr * risk if side == "long" else e - rr * risk, tick, "nearest")
        qty = size(cfg, fill, st, side)
        if qty < 1:
            skip("size under 1 share")
            continue
        at_stop = costs(cfg, fill, st, qty, side)
        loss = -at_stop["net_pnl"]
        if loss <= 0:
            skip("stop inside the charges")
            continue
        if t is not None and costs(cfg, fill, t, qty, side)["net_pnl"] / loss < min_rr:
            skip("under %.1f:1 after charges" % min_rr)
            continue
        risk_inr = abs(fill - st) * qty
        if max_cost_share and at_stop["total_charges"] > max_cost_share * risk_inr:
            skip("charges over %d%% of risk" % round(max_cost_share * 100))
            continue
        outcome, px, at = play(s["sess"], s["k"], fill, st, t, side, flat_by, slip)
        c = costs(cfg, fill, px, qty, side)
        trades.append({"symbol": s["symbol"], "date": s["date"], "setup": s["setup"], "side": side, "bar": s["bar"],
                       "entry": round(fill, 2), "stop": st, "target": t, "qty": qty, "outcome": outcome,
                       "exit": round(px, 2), "exit_at": at, "gross": round(c["gross_pnl"], 2),
                       "charges": round(c["total_charges"], 2), "net": round(c["net_pnl"], 2),
                       "r": round(c["net_pnl"] / risk_inr, 3), "risk_inr": round(risk_inr, 2),
                       "day": day_type(ctx, s["date"]), "rvol": s.get("rvol")})
    return trades, skipped


def stats(ts):
    n = len(ts)
    if not n:
        return {"n": 0}
    wins = [t for t in ts if t["net"] > 0]
    losses = [t for t in ts if t["net"] <= 0]
    gw, gl = sum(t["net"] for t in wins), -sum(t["net"] for t in losses)
    eq = peak = dd = 0.0
    for t in sorted(ts, key=lambda t: (t["date"], t["bar"])):
        eq += t["net"]
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {"n": n, "win_pct": round(100.0 * len(wins) / n, 1),
            "avg_win_r": round(sum(t["r"] for t in wins) / len(wins), 2) if wins else None,
            "avg_loss_r": round(sum(t["r"] for t in losses) / len(losses), 2) if losses else None,
            "exp_r": round(sum(t["r"] for t in ts) / n, 3),
            "pf": round(gw / gl, 2) if gl > 0 else None,
            "gross": round(sum(t["gross"] for t in ts), 2), "charges": round(sum(t["charges"] for t in ts), 2),
            "net": round(sum(t["net"] for t in ts), 2), "max_dd": round(dd, 2),
            "targets": sum(t["outcome"] == "target" for t in ts), "stops": sum(t["outcome"] == "stop" for t in ts),
            "flat": sum(t["outcome"] == "flat" for t in ts)}


def verdict(design, test, min_trades):
    if test.get("n", 0) < min_trades:
        return "TOO FEW"
    ok = (test["exp_r"] >= PASS_EXP_R and (test["pf"] or 0) >= PASS_PF and design.get("n", 0) > 0
          and design["exp_r"] > 0)
    return "PASS" if ok else "FAIL"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", required=True, help="folder of SYMBOL.csv intraday candles (NIFTY.csv for the filter)")
    ap.add_argument("--config", default=os.path.join("nse", "config.json"))
    ap.add_argument("--broker", help="override the config's broker, e.g. zerodha or groww")
    ap.add_argument("--setups", default="orb,flag,bounce,bear_trap,ob,orb_down,bull_trap")
    ap.add_argument("--rr", default="1.5,2,3", help="targets in R; eod = no target, hold to the flat-by time")
    ap.add_argument("--filter", default="none,nifty", help="none, nifty, inplay, or combined: nifty+inplay")
    ap.add_argument("--stops", default="setup", help="setup (the setup's own stop) and/or atrM, e.g. setup,atr0.1")
    ap.add_argument("--inplay-top", type=int, default=20, help="in play: the day's top N stocks by opening relative volume")
    ap.add_argument("--inplay-min-rvol", type=float, default=1.0, help="in play: opening volume at least this x usual")
    ap.add_argument("--max-cost-share", default="0,0.15", help="0 = off")
    ap.add_argument("--slip-pct", type=float, default=0.05, help="slippage per fill, in percent")
    ap.add_argument("--design-share", type=float, default=0.67, help="first share of dates used to design")
    ap.add_argument("--min-rr", type=float, help="override the config's min reward:risk after charges")
    ap.add_argument("--min-trades", type=int, default=150, help="test-period trades needed for a verdict")
    ap.add_argument("--json", help="write the full report, with every trade, here")
    a = ap.parse_args(argv)

    cfg = nselib.load_config(a.config) if hasattr(nselib, "load_config") else json.load(open(a.config))
    if a.broker:
        cfg["broker"] = a.broker
    if a.min_rr is not None:
        cfg["min_reward_risk"] = a.min_rr
    setups_ = [s.strip() for s in a.setups.split(",") if s.strip()]
    ctx = nifty_context(a.dir)
    sigs, dates, ranks = signals(cfg, a.dir, setups_)
    if not dates:
        print("no candles in %s" % a.dir)
        return 1
    cut = dates[min(len(dates) - 1, max(1, int(len(dates) * a.design_share)))]
    flat_by = market.status(market.now_ist("%s 10:00" % dates[-1]), cfg)["flat_by"]
    slip = a.slip_pct / 100.0

    head = ("Edge report: %d sessions %s to %s, %d stocks, broker %s, slippage %.2f%% a fill, flat by %s. "
            "Design %s to %s, test %s to %s." % (
                len(dates), dates[0], dates[-1], len(set(s["symbol"] for s in sigs)), cfg["broker"], a.slip_pct,
                flat_by, dates[0], [d for d in dates if d < cut][-1], cut, dates[-1]))
    print(head)
    if not ctx:
        print("NIFTY.csv missing: the nifty filter and day types are off.")
    print("%-10s %4s %-12s %-7s %4s | %-30s | %-48s | %s" % (
        "setup", "R", "filter", "stop", "cost", "design: n  win  expR    PF",
        "test: n  win  expR    PF   net Rs  charges  maxDD", "verdict"))
    rows = []
    for name in setups_:
        sub = [s for s in sigs if s["setup"] == name]
        rrs = [None if x.strip() == "eod" else float(x) for x in a.rr.split(",")]
        stops = [x.strip() for x in a.stops.split(",")]
        caps = [float(x) for x in a.max_cost_share.split(",")]
        for rr, stop_mode, filt, mcs in itertools.product(rrs, stops, a.filter.split(","), caps):
            if "nifty" in filt.split("+") and not ctx:
                continue
            trades, skipped = run_variant(cfg, sub, ctx, rr, filt, mcs, slip, flat_by, stop_mode, ranks,
                                          a.inplay_top, a.inplay_min_rvol)
            d = stats([t for t in trades if t["date"] < cut])
            t = stats([t for t in trades if t["date"] >= cut])
            allp = stats(trades)
            by_day = {k: stats([x for x in trades if x["day"] == k]) for k in ("up", "flat", "down")}
            v = verdict(d, t, a.min_trades)
            if side_of(name) == "short":
                v += " (short, what-if)"
            rows.append({"setup": name, "rr": rr if rr is not None else "eod", "filter": filt, "stop": stop_mode,
                         "max_cost_share": mcs, "signals": len(sub),
                         "skipped": skipped, "design": d, "test": t, "all": allp, "by_day": by_day,
                         "verdict": v, "trades": trades})

            def f(s):
                if not s.get("n"):
                    return "0"
                return "%3d %4.0f%% %+.2f %5s" % (s["n"], s["win_pct"], s["exp_r"],
                                                  "-" if s["pf"] is None else "%.2f" % s["pf"])
            tt = ("%s %8.0f %8.0f %6.0f" % (f(t), t["net"], t["charges"], t["max_dd"])) if t.get("n") else "0"
            print("%-10s %4s %-12s %-7s %4s | %-30s | %-48s | %s" % (
                name, "eod" if rr is None else "%g" % rr, filt, stop_mode,
                "%d%%" % round(mcs * 100) if mcs else "off", f(d), tt, v))
    print("PASS needs, in the test period alone: %d+ trades, expectancy >= +%.2fR after charges, profit factor >= %.1f, "
          "and a positive design period. Each signal is judged on its own (no daily cap). Not financial advice."
          % (a.min_trades, PASS_EXP_R, PASS_PF))
    if a.json:
        with open(a.json, "w") as fh:
            json.dump({"header": head, "cut": cut, "dates": dates, "rows": rows}, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
