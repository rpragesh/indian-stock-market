#!/usr/bin/env python3
"""nse-trap: find bull and bear traps in saved NSE candles, and backtest them.

A trap is a breakout (or breakdown) of a level everyone watches that fails:
price closes past the level, then closes back inside within a few bars. The
traders who chased the break are now on the wrong side, and their exits can
push price the other way.

    bear trap: a close UNDER the opening-range low or yesterday's low, then a
               close back above it. A long. Flows through the whole pack.
    bull trap: a close OVER the opening-range high or yesterday's high, then a
               close back under it. Bearish: a put (PE) idea in nse-options,
               or a short. Cash shorting is off in Phase 1 (allow_short).

    python3 trap.py scan                               # today, bars closed by now (IST)
    python3 trap.py scan --date 2026-11-30 --at 11:00
    python3 trap.py backtest --target 3R               # every saved session, charges included
    python3 trap.py backtest --dir PATH --setups bear_trap,bull_trap,orb --json

Analysis only. A trap is a pattern match, not a recommendation, and nothing
here places an order. A backtest describes the past, not the future. Not
financial advice.
"""

import argparse
import glob
import importlib.util
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "nse-setup"))
import bars as B  # noqa: E402
import charges  # noqa: E402
import nselib  # noqa: E402
import setups as S  # noqa: E402
from nselib import market  # noqa: E402


def _load(folder, name):
    spec = importlib.util.spec_from_file_location("trap_" + name, os.path.join(ROOT, folder, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


scan = _load("nse-scanner", "scan")

TRAPS = ("bear_trap", "bull_trap")
MIN_RISK_PCT = 0.1   # same as nse-exit: a stop closer than this is inside normal wiggle
ALL = dict(S.DETECTORS, **S.BEAR_DETECTORS)


def files_in(folder):
    return sorted(glob.glob(os.path.join(folder, "*.csv")) + glob.glob(os.path.join(folder, "*.json")))


def side_of(setup):
    return "short" if setup in S.BEAR_DETECTORS else "long"


# ---- scan -------------------------------------------------------------------

def scan_traps(cfg, files, date, at):
    """Both kinds of trap on every saved stock, as of `at`."""
    p, tick = S.params(cfg), nselib.tick(cfg)
    rows, skipped = [], []
    for f in files:
        sym = scan.symbol_of(f)
        days = B.sessions(B.load(f))
        if date not in days:
            skipped.append({"symbol": sym, "skipped": "no candles for %s" % date})
            continue
        today = B.until(days[date], at) if at else days[date]
        prior = [d for d in days if d < date]
        hist = [b for d in prior[-2:] for b in days[d]]
        if not prior:
            skipped.append({"symbol": sym, "skipped": "no previous session saved: yesterday's high and low unknown, "
                                                       "only opening-range traps checked"})
        for name in TRAPS:
            r = ALL[name](today, p, tick, hist) if today else None
            if r:
                rows.append(dict(r, symbol=sym, side=side_of(name), last=today[-1]["c"]))
    rows.sort(key=lambda h: (scan.RANK[h["state"]], not h.get("weak_break"), h["symbol"]))
    return {"date": date, "as_of": at, "scanned": len(files), "traps": rows, "skipped": skipped,
            "allow_short": bool(cfg.get("allow_short", False))}


def describe_scan(res):
    out = ["Traps %s as of %s IST: %d stocks" % (res["date"], res["as_of"] or "close", res["scanned"])]
    live = [h for h in res["traps"] if h["state"] in ("triggered", "forming")]
    if not live:
        out.append("  None live.")
    for h in live:
        kind = "BEAR TRAP (long)" if h["setup"] == "bear_trap" else "BULL TRAP (bearish)"
        out.append("  %-10s %-19s %-9s last %.2f  %s" % (h["symbol"], kind, h["state"].upper(), h["last"], h["why"]))
        if h["setup"] == "bear_trap":
            nxt = ("exit.py plan --symbol %s --entry %.2f --stop price:%.2f --setup bear_trap" % (
                h["symbol"], h["entry"], h["stop"]) if h["state"] == "triggered" else
                "entry.py watch --symbol %s --setup bear_trap" % h["symbol"])
            out.append("  %10s entry %s, stop %.2f -> %s" % (
                "", "%.2f" % h["entry"] if h["entry"] else "on a close above %.2f" % h["trigger"], h["stop"], nxt))
        else:
            how = "a put (PE) via nse-options if it is an F&O name" + (
                "" if res["allow_short"] else "; cash shorting is off (allow_short false)")
            out.append("  %10s short entry %s, stop %.2f -> %s" % (
                "", "%.2f" % h["entry"] if h["entry"] else "on a close under %.2f" % h["trigger"], h["stop"], how))
    quiet = [h for h in res["traps"] if h["state"] in ("stale", "failed")]
    if quiet:
        out.append("  Also: " + "; ".join("%s %s %s" % (h["symbol"], h["setup"], h["state"]) for h in quiet))
    out.append("Pattern matches, not recommendations. Paper first; you place every order yourself. "
               "Not financial advice.")
    return "\n".join(out)


# ---- backtest ---------------------------------------------------------------

def first_trigger(sess, prev, name, p, tick, last_entry):
    """The first bar of a session where `name` triggers, read bar by bar on closed bars only."""
    for k in range(1, len(sess) + 1):
        if sess[k - 1]["hm"] >= last_entry:
            return None
        r = ALL[name](sess[:k], p, tick, prev)
        if r and r["state"] == "triggered" and r.get("bar") == sess[k - 1]["hm"]:
            return k, r
    return None


def sized(cfg, entry, stop, side):
    """Shares for this trade under the per-trade loss (after charges) and position caps, like nse-budget."""
    risk = abs(entry - stop)
    max_loss = float(cfg["max_loss_per_trade_inr"])
    capital = float(cfg.get("paper_capital_inr", 100000))
    qty = min(int(math.floor(max_loss / risk)),
              int(math.floor(capital * float(cfg.get("max_position_pct", 100)) / 100.0 / entry)))
    while qty > 0 and -net(cfg, entry, stop, qty, side) > max_loss:
        qty -= 1
    return qty


def net(cfg, entry, exit_px, qty, side):
    buy, sell = (entry, exit_px) if side == "long" else (exit_px, entry)
    return charges.trade_charges(cfg["broker"], buy, sell, qty, cfg.get("product", "intraday"),
                                 cfg.get("exchange", "NSE"))["net_pnl"]


def play(sess, k, entry, stop, target, side, flat_by):
    """Walk the bars after the trigger: stop, target or flat-by. A bar touching both counts as the stop."""
    px, outcome, at = sess[k - 1]["c"], "flat", flat_by
    for b in sess[k:]:
        if b["hm"] >= flat_by:
            break
        hit_stop = b["l"] <= stop if side == "long" else b["h"] >= stop
        hit_tgt = b["h"] >= target if side == "long" else b["l"] <= target
        if hit_stop:
            return "stop", stop, b["hm"]
        if hit_tgt:
            return "target", target, b["hm"]
        px = b["c"]
    return outcome, px, at


def backtest(cfg, files, setups_, rr):
    p, tick = S.params(cfg), nselib.tick(cfg)
    last_entry = cfg.get("no_entries_after", "14:45")
    min_rr = float(cfg.get("min_reward_risk", 1.5))
    trades = []
    for f in files:
        sym = scan.symbol_of(f)
        days = B.sessions(B.load(f))
        dates = sorted(days)
        for i, d in enumerate(dates):
            if i == 0:
                continue   # needs the previous session for yesterday's high and low
            prev = [b for dd in dates[max(0, i - 2):i] for b in days[dd]]
            flat_by = market.status(market.now_ist("%s 10:00" % d), cfg)["flat_by"]
            for name in setups_:
                fired = first_trigger(days[d], prev, name, p, tick, last_entry)
                if not fired:
                    continue
                k, r = fired
                side = side_of(name)
                e, s = r["entry"], r["stop"]
                row = {"symbol": sym, "date": d, "setup": name, "side": side, "bar": r["bar"], "entry": e, "stop": s,
                       "why": r["why"]}
                risk = abs(e - s)
                if s is None or risk <= 0 or (s >= e if side == "long" else s <= e):
                    row["skipped"] = "stop on the wrong side of the entry"
                    trades.append(row)
                    continue
                if risk / e * 100 < MIN_RISK_PCT:
                    row["skipped"] = "stop only %.2f away (%.3f%%): nse-exit refuses stops this tight" % (
                        risk, risk / e * 100)
                    trades.append(row)
                    continue
                t = nselib.to_tick(e + rr * risk if side == "long" else e - rr * risk, tick, "nearest")
                qty = sized(cfg, e, s, side)
                row.update(target=t, qty=qty)
                if qty < 1:
                    row["skipped"] = "1 share loses more than the per-trade limit at this stop"
                    trades.append(row)
                    continue
                loss, gain = -net(cfg, e, s, qty, side), net(cfg, e, t, qty, side)
                row["rr_net"] = round(gain / loss, 2) if loss > 0 else None
                if loss <= 0 or gain / loss < min_rr:
                    row["skipped"] = "nse-risk would BLOCK: %.2f:1 after charges, under %.1f:1" % (
                        gain / loss if loss > 0 else 0, min_rr)
                    trades.append(row)
                    continue
                outcome, px, at = play(days[d], k, e, s, t, side, flat_by)
                gross_r = (px - e) / risk if side == "long" else (e - px) / risk
                row.update(outcome=outcome, exit=round(px, 2), exit_at=at, r=round(gross_r, 2),
                           net_inr=net(cfg, e, px, qty, side))
                trades.append(row)
    return summarise(trades, setups_, rr)


def summarise(trades, setups_, rr):
    by = {}
    for name in setups_:
        taken = [t for t in trades if t["setup"] == name and "outcome" in t]
        n = len(taken)
        wins = [t for t in taken if t["net_inr"] > 0]
        by[name] = {
            "fired": len([t for t in trades if t["setup"] == name]),
            "taken": n,
            "skipped": len([t for t in trades if t["setup"] == name and "skipped" in t]),
            "targets": len([t for t in taken if t["outcome"] == "target"]),
            "stops": len([t for t in taken if t["outcome"] == "stop"]),
            "flat": len([t for t in taken if t["outcome"] == "flat"]),
            "win_rate_pct": round(100.0 * len(wins) / n, 1) if n else None,
            "avg_r": round(sum(t["r"] for t in taken) / n, 2) if n else None,
            "net_inr": round(sum(t["net_inr"] for t in taken), 2),
        }
    sessions = sorted(set(t["date"] for t in trades))
    return {"target_r": rr, "sessions": sessions, "by_setup": by, "trades": trades}


def describe_bt(res, cfg):
    out = ["Trap backtest at %gR on %d saved sessions (%s), %s risk a trade, charges included" % (
        res["target_r"], len(res["sessions"]), ", ".join(res["sessions"]) or "none",
        nselib.inr(float(cfg["max_loss_per_trade_inr"])))]
    for name, s in res["by_setup"].items():
        out.append("  %-10s fired %d, taken %d (skipped %d): %d target, %d stop, %d flat; win %s, avg %sR, net %s" % (
            name, s["fired"], s["taken"], s["skipped"], s["targets"], s["stops"], s["flat"],
            "-" if s["win_rate_pct"] is None else "%.0f%%" % s["win_rate_pct"],
            "-" if s["avg_r"] is None else "%+.2f" % s["avg_r"], nselib.inr(s["net_inr"])))
    for t in res["trades"]:
        if "outcome" in t:
            out.append("    %s %-10s %-9s %s %s at %.2f, stop %.2f, target %.2f, %d sh -> %s %.2f at %s (%+.2fR, net %s)" % (
                t["date"], t["symbol"], t["setup"], t["bar"], "buy" if t["side"] == "long" else "short", t["entry"],
                t["stop"], t["target"], t["qty"], t["outcome"], t["exit"], t["exit_at"], t["r"], nselib.inr(t["net_inr"])))
        else:
            out.append("    %s %-10s %-9s %s skipped: %s" % (t["date"], t["symbol"], t["setup"], t["bar"], t["skipped"]))
    out.append("A few sessions is a small sample: read it as a sanity check, not an edge. Bull-trap rows are "
               "what a short would have done; Phase 1 does not short cash. Not financial advice.")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Bull and bear traps: scan saved candles, or backtest them.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("scan", "backtest"):
        s = sub.add_parser(name)
        s.add_argument("--dir", help="candle folder (default nse/candles)")
        s.add_argument("--json", action="store_true")
        s.add_argument("--config", help="config.json to use (default nse/config.json)")
    sc = sub.choices["scan"]
    sc.add_argument("--date")
    sc.add_argument("--at", help="HH:MM: only bars closed by then")
    sc.add_argument("--now", help='"YYYY-MM-DD HH:MM" IST')
    bt = sub.choices["backtest"]
    bt.add_argument("--target", default="2R", help="target as a multiple of the risk, e.g. 3R")
    bt.add_argument("--setups", default=",".join(TRAPS), help="comma list; any scanner setup works, to compare")
    a = ap.parse_args(argv)
    cfg = market.load_config(a.config) if a.config else nselib.config()
    files = files_in(a.dir or nselib.path("candles"))
    if not files:
        print("No candles saved. Fetch 5-minute candles for today and the previous session and save them to nse/candles.")
        return 1
    if a.cmd == "scan":
        now = market.now_ist(a.now)
        date, at = a.date, a.at
        if not date:
            latest = max(B.load(f)[-1]["d"] for f in files if B.load(f))
            date = min(now.strftime("%Y-%m-%d"), latest)
        if not at and date == now.strftime("%Y-%m-%d") and market.status(now, cfg)["phase"] == "open":
            at = now.strftime("%H:%M")
        res = scan_traps(cfg, files, date, at)
        print(json.dumps(res, indent=2) if a.json else describe_scan(res))
        return 0
    names = [x.strip() for x in a.setups.split(",") if x.strip()]
    bad = [x for x in names if x not in ALL]
    if bad:
        print("Unknown setup(s): %s (have: %s)" % (", ".join(bad), ", ".join(ALL)))
        return 2
    try:
        rr = float(a.target.upper().rstrip("R"))
    except ValueError:
        print("--target must look like 2R or 3R")
        return 2
    res = backtest(cfg, files, names, rr)
    print(json.dumps(res, indent=2) if a.json else describe_bt(res, cfg))
    return 0


if __name__ == "__main__":
    sys.exit(main())
