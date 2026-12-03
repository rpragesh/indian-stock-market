#!/usr/bin/env python3
"""nse-orderblock: order blocks, liquidity levels and an up/down read, as a strategy you can backtest.

    order block  the last down bar before a strong move up that breaks the
                 recent swing high (bullish), or the last up bar before a
                 strong fall that breaks the swing low (bearish).
    liquidity    yesterday's high and low, the opening range, today's swing
                 highs and lows: where stop orders tend to sit.
    bias         up, down or neutral, from three votes: the latest structure
                 break, price against VWAP, and the latest liquidity sweep.

The strategy:
    entry   price comes back into a block and a bar closes back out of it
            (above a bullish block, under a bearish one), in the direction
            of the stock's bias, and NIFTY's bias does not point the other way.
    stop    one tick past the far side of the block (or the retest's extreme).
    target  the next liquidity level in the trade's direction, or a multiple
            of the risk (--target 2R, 3R).
    exit    stop, target, or flat before the broker's square-off.

    python3 orderblock.py scan                        # today, bars closed by now (IST)
    python3 orderblock.py scan --date 2026-12-03 --at 11:00
    python3 orderblock.py bias --date 2026-12-03 --at 11:00
    python3 orderblock.py backtest --target liq       # every saved session, charges included
    python3 orderblock.py backtest-bias               # how often the up/down call was right

Analysis only. A block is a pattern match, not a recommendation, and nothing
here places an order. Bearish rows show what a short (or a put) would have
done; Phase 1 does not short cash. A backtest describes the past, not the
future. Not financial advice.
"""

import argparse
import glob
import math
import os
import sys
import json

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "nse-setup"))
import bars as B  # noqa: E402
import charges  # noqa: E402
import nselib  # noqa: E402
import setups as S  # noqa: E402
from nselib import market  # noqa: E402

MIN_RISK_PCT = 0.1          # same as nse-exit: a stop closer than this is inside normal wiggle
INDEX = ("NIFTY", "NIFTY50", "NIFTY 50", "BANKNIFTY")
SETUP_OF = {"long": "ob", "short": "ob_down"}
CHECKPOINTS = ("10:00", "10:30", "11:00", "11:30", "12:00", "12:30", "13:00", "13:30", "14:00")


def symbol_of(path):
    name = os.path.splitext(os.path.basename(path))[0].upper()
    for suffix in ("-5M", "_5M"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
    return name


def load_all(folder):
    files = sorted(glob.glob(os.path.join(folder, "*.csv")) + glob.glob(os.path.join(folder, "*.json")))
    return {symbol_of(f): B.sessions(B.load(f)) for f in files}


def prior(days, d, n=2):
    ds = [x for x in sorted(days) if x < d]
    return [b for x in ds[-n:] for b in days[x]]


def detector(side):
    return S.DETECTORS["ob"] if side == "long" else S.BEAR_DETECTORS["ob_down"]


# ---- scan and bias ----------------------------------------------------------

def market_bias(data, date, at, p):
    idx = next((s for s in INDEX if s in data and date in data[s]), None)
    if not idx:
        return None
    today = B.until(data[idx][date], at) if at else data[idx][date]
    return dict(S.bias(today, p, prior(data[idx], date)), symbol=idx)


def scan(cfg, data, date, at):
    p, tick = S.params(cfg), nselib.tick(cfg)
    mkt = market_bias(data, date, at, p)
    rows, skipped = [], []
    for sym, days in sorted(data.items()):
        if sym in INDEX:
            continue
        if date not in days:
            skipped.append({"symbol": sym, "skipped": "no candles for %s" % date})
            continue
        today = B.until(days[date], at) if at else days[date]
        if len(today) < 4:
            skipped.append({"symbol": sym, "skipped": "fewer than 4 closed bars"})
            continue
        hist = prior(days, date)
        bs = S.bias(today, p, hist)
        lv = S.liquidity(today, hist, p)
        last = today[-1]["c"]
        row = {"symbol": sym, "last": last, "bias": bs,
               "liquidity_above": sorted(set(round(x, 2) for _, x in lv["highs"] if x > last))[:3],
               "liquidity_below": sorted(set(round(x, 2) for _, x in lv["lows"] if x < last), reverse=True)[:3],
               "blocks": []}
        for side in ("long", "short"):
            r = detector(side)(today, p, tick, hist)
            if r:
                r = dict(r, side=side, with_bias=(bs["direction"] == ("up" if side == "long" else "down")))
                row["blocks"].append(r)
        rows.append(row)
    rank = {"triggered": 0, "forming": 1, "stale": 2, "failed": 3}
    rows.sort(key=lambda r: min([(rank[b["state"]], not b["with_bias"]) for b in r["blocks"]] or [(9, True)]))
    return {"date": date, "as_of": at, "market": mkt, "stocks": rows, "skipped": skipped}


def describe_scan(res):
    m = res["market"]
    out = ["Order blocks %s as of %s IST" % (res["date"], res["as_of"] or "close")]
    if m:
        out.append("  Market (%s): %s%s. %s" % (m["symbol"], m["direction"].upper(), " (strong)" if m["strong"] else "",
                                               m["why"]))
    for r in res["stocks"]:
        b = r["bias"]
        out.append("  %-10s last %-9.2f bias %-7s %s" % (r["symbol"], r["last"],
                                                        b["direction"] + ("*" if b["strong"] else ""), b["why"]))
        for h in r["blocks"]:
            if h["state"] in ("failed",):
                continue
            tag = ("LONG" if h["side"] == "long" else "SHORT/PE") + ("" if h["with_bias"] else ", against bias")
            out.append("  %10s %-9s %-24s %s" % ("", h["state"].upper(), tag, h["why"]))
            if h["state"] == "triggered":
                tgt = h.get("liquidity_target")
                out.append("  %10s entry %.2f, stop %.2f%s" % ("", h["entry"], h["stop"],
                                                            ", liquidity target %.2f" % tgt if tgt else ""))
        if r["liquidity_above"] or r["liquidity_below"]:
            out.append("  %10s liquidity above %s; below %s" % (
                "", ", ".join("%.2f" % x for x in r["liquidity_above"]) or "-",
                ", ".join("%.2f" % x for x in r["liquidity_below"]) or "-"))
    for s in res["skipped"]:
        out.append("  skipped %s: %s" % (s["symbol"], s["skipped"]))
    out.append("* = strong (two or more votes agree, none against). Pattern matches, not recommendations. "
               "Plan a long with nse-exit; short rows are put (PE) ideas only. Not financial advice.")
    return "\n".join(out)


# ---- the strategy backtest ----------------------------------------------------

def net(cfg, entry, exit_px, qty, side):
    buy, sell = (entry, exit_px) if side == "long" else (exit_px, entry)
    return charges.trade_charges(cfg["broker"], buy, sell, qty, cfg.get("product", "intraday"),
                                 cfg.get("exchange", "NSE"))["net_pnl"]


def sized(cfg, entry, stop, side):
    """Shares under the per-trade loss (after charges) and the position cap, like nse-budget."""
    max_loss = float(cfg["max_loss_per_trade_inr"])
    capital = float(cfg.get("paper_capital_inr", 100000))
    qty = min(int(math.floor(max_loss / abs(entry - stop))),
              int(math.floor(capital * float(cfg.get("max_position_pct", 100)) / 100.0 / entry)))
    while qty > 0 and -net(cfg, entry, stop, qty, side) > max_loss:
        qty -= 1
    return qty


def play(sess, k, entry, stop, target, side, flat_by):
    """Walk the bars after the trigger: stop, target or flat-by. A bar touching both counts as the stop."""
    px = sess[k - 1]["c"]
    for b in sess[k:]:
        if b["hm"] >= flat_by:
            break
        if (b["l"] <= stop) if side == "long" else (b["h"] >= stop):
            return "stop", stop, b["hm"]
        if (b["h"] >= target) if side == "long" else (b["l"] <= target):
            return "target", target, b["hm"]
        px = b["c"]
    return "flat", px, flat_by


def signals(cfg, data, sides=("long", "short")):
    """Every block retest that triggered, bar by bar on closed bars, with the biases at that moment."""
    p, tick = S.params(cfg), nselib.tick(cfg)
    first_entry, last_entry = cfg.get("no_entries_before", "09:30"), cfg.get("no_entries_after", "14:45")
    out = []
    for sym, days in sorted(data.items()):
        if sym in INDEX:
            continue
        dates = sorted(days)
        for d in dates[1:]:
            sess, hist = days[d], prior(days, d)
            for side in sides:
                seen = set()
                for k in range(4, len(sess) + 1):
                    hm = sess[k - 1]["hm"]
                    if hm >= last_entry:
                        break
                    r = detector(side)(sess[:k], p, tick, hist)
                    if not r or r["state"] != "triggered" or r["bar"] != hm or tuple(r["zone"]) in seen:
                        continue
                    seen.add(tuple(r["zone"]))
                    if _hm_after(hm, 5) <= first_entry:
                        continue
                    sb = S.bias(sess[:k], p, hist)
                    mb = market_bias(data, d, _hm_after(hm, 5), p)
                    out.append(dict(r, symbol=sym, date=d, side=side, k=k, stock_bias=sb["direction"],
                                    stock_strong=sb["strong"], market_bias=mb["direction"] if mb else None))
    return out


def _hm_after(hm, minutes):
    h, m = map(int, hm.split(":"))
    t = h * 60 + m + minutes
    return "%02d:%02d" % (t // 60, t % 60)


FILTERS = {
    "none": lambda s, want: True,
    "bias": lambda s, want: s["stock_bias"] == want,
    "bias+market": lambda s, want: s["stock_bias"] == want and s["market_bias"] in (want, "neutral", None),
}


def liquidity_target(cfg, data, s, qty, loss, min_rr):
    """The nearest liquidity level in the trade's direction that pays min_rr after charges, a tick short of it."""
    tick = nselib.tick(cfg)
    days = data[s["symbol"]]
    lv = S.liquidity(days[s["date"]][:s["k"]], prior(days, s["date"]), S.params(cfg))
    e, side = s["entry"], s["side"]
    if side == "long":
        levels = sorted(x for _, x in lv["highs"] if x > e)
    else:
        levels = sorted((x for _, x in lv["lows"] if x < e), reverse=True)
    for x in levels:
        t = nselib.to_tick(x - tick if side == "long" else x + tick, tick, "down" if side == "long" else "up")
        if loss > 0 and net(cfg, e, t, qty, side) / loss >= min_rr:
            return t
    return None


def trade(cfg, data, s, target_rule):
    """One signal through nse-exit's, nse-budget's and nse-risk's rules, then played out on the real bars."""
    tick = nselib.tick(cfg)
    side, e, st = s["side"], s["entry"], s["stop"]
    row = {k: s[k] for k in ("date", "symbol", "side", "bar", "entry", "stop", "zone", "stock_bias", "market_bias")}
    risk = abs(e - st)
    if risk / e * 100 < MIN_RISK_PCT:
        return dict(row, skipped="stop only %.2f away (%.3f%%): nse-exit refuses stops this tight" % (risk, risk / e * 100))
    qty = sized(cfg, e, st, side)
    row["qty"] = qty
    if qty < 1:
        return dict(row, skipped="1 share loses more than the per-trade limit at this stop")
    loss = -net(cfg, e, st, qty, side)
    min_rr = float(cfg.get("min_reward_risk", 1.5))
    if target_rule == "liq":
        t = liquidity_target(cfg, data, s, qty, loss, min_rr)
        if t is None:
            return dict(row, skipped="no liquidity level %s the entry far enough to pay %.1f:1 after charges" % (
                "above" if side == "long" else "under", min_rr))
    else:
        rr = float(target_rule.upper().rstrip("R"))
        t = nselib.to_tick(e + rr * risk if side == "long" else e - rr * risk, tick, "nearest")
    row["target"] = t
    gain = net(cfg, e, t, qty, side)
    if loss <= 0 or gain / loss < min_rr:
        return dict(row, skipped="nse-risk would BLOCK: %.2f:1 after charges, under %.1f:1" % (
            gain / loss if loss > 0 else 0, min_rr))
    flat_by = market.status(market.now_ist("%s 10:00" % s["date"]), cfg)["flat_by"]
    outcome, px, at = play(data[s["symbol"]][s["date"]], s["k"], e, st, t, side, flat_by)
    r = (px - e) / risk if side == "long" else (e - px) / risk
    return dict(row, outcome=outcome, exit=round(px, 2), exit_at=at, r=round(r, 2),
                net_inr=net(cfg, e, px, qty, side), position_inr=round(e * qty, 2))


def account(cfg, trades):
    """The same trades through the daily limits, in time order: max trades, max open positions, daily loss stop."""
    max_n, max_open = int(cfg.get("max_trades_per_day", 3)), int(cfg.get("max_open_positions", 2))
    max_day = float(cfg.get("max_daily_loss_inr", 600))
    taken = []
    for d in sorted(set(t["date"] for t in trades)):
        day = sorted([t for t in trades if t["date"] == d and "outcome" in t], key=lambda t: (t["bar"], t["symbol"]))
        n, pnl, open_ = 0, 0.0, []
        for t in day:
            open_ = [o for o in open_ if o["exit_at"] > t["bar"]]
            if n >= max_n or len(open_) >= max_open or pnl <= -max_day:
                continue
            taken.append(t)
            open_.append(t)
            n += 1
            pnl += t["net_inr"]
    return taken


def stats(rows):
    taken = [t for t in rows if "outcome" in t]
    n = len(taken)
    return {"signals": len(rows), "taken": n,
            "targets": sum(t["outcome"] == "target" for t in taken),
            "stops": sum(t["outcome"] == "stop" for t in taken),
            "flat": sum(t["outcome"] == "flat" for t in taken),
            "win_rate_pct": round(100.0 * sum(t["net_inr"] > 0 for t in taken) / n, 1) if n else None,
            "avg_r": round(sum(t["r"] for t in taken) / n, 2) if n else None,
            "net_inr": round(sum(t["net_inr"] for t in taken), 2),
            "charges_inr": None}


def backtest(cfg, data, target_rule="liq", filters=("none", "bias", "bias+market"), sides=("long", "short")):
    sig = signals(cfg, data, sides)
    out = {"target": target_rule, "sessions": sorted(set(s["date"] for s in sig)), "variants": {}}
    for f in filters:
        for side in sides:
            want = "up" if side == "long" else "down"
            rows = [trade(cfg, data, s, target_rule) for s in sig if s["side"] == side and FILTERS[f](s, want)]
            out["variants"]["%s/%s" % (side, f)] = dict(stats(rows), trades=rows,
                                                         account=stats(account(cfg, rows)))
    return out


def describe_bt(res, cfg):
    out = ["Order-block strategy backtest, target %s, %d sessions (%s)" % (
        res["target"], len(res["sessions"]), ", ".join(res["sessions"]) or "none"),
        "Capital %s, %s max loss a trade, %s%% max position, min %.1f:1 after charges, all charges included" % (
            nselib.inr(float(cfg.get("paper_capital_inr", 0))), nselib.inr(float(cfg["max_loss_per_trade_inr"])),
            cfg.get("max_position_pct", 100), float(cfg.get("min_reward_risk", 1.5)))]
    for name, v in res["variants"].items():
        a = v["account"]
        out.append("  %-18s signals %3d, taken %3d: %2d target, %2d stop, %2d flat; win %s, avg %sR, net %s | "
                   "with daily limits: %d trades, net %s" % (
                       name, v["signals"], v["taken"], v["targets"], v["stops"], v["flat"],
                       "-" if v["win_rate_pct"] is None else "%.0f%%" % v["win_rate_pct"],
                       "-" if v["avg_r"] is None else "%+.2f" % v["avg_r"], nselib.inr(v["net_inr"]),
                       a["taken"], nselib.inr(a["net_inr"])))
    out.append("A week of sessions is a small sample: read it as a sanity check, not an edge. Short rows are what a "
               "short or a put would have done; Phase 1 does not short cash. Not financial advice.")
    return "\n".join(out)


def describe_trades(res, variant):
    v = res["variants"][variant]
    out = ["Trades for %s:" % variant]
    for t in v["trades"]:
        if "outcome" in t:
            out.append("  %s %-10s %s %s at %.2f, stop %.2f, target %.2f, %d sh -> %s %.2f at %s (%+.2fR, net %s)" % (
                t["date"], t["symbol"], t["bar"], "buy" if t["side"] == "long" else "short", t["entry"], t["stop"],
                t["target"], t["qty"], t["outcome"], t["exit"], t["exit_at"], t["r"], nselib.inr(t["net_inr"])))
        else:
            out.append("  %s %-10s %s skipped: %s" % (t["date"], t["symbol"], t["bar"], t["skipped"]))
    return "\n".join(out)


# ---- how good is the up/down call? --------------------------------------------

def bias_test(cfg, data, checkpoints=CHECKPOINTS):
    """At each checkpoint, the bias on closed bars against what price did from there to the flat-by time."""
    p = S.params(cfg)
    rows = []
    for sym, days in sorted(data.items()):
        dates = sorted(days)
        for d in dates[1:]:
            sess, hist = days[d], prior(days, d)
            flat_by = market.status(market.now_ist("%s 10:00" % d), cfg)["flat_by"]
            end = [b for b in sess if b["hm"] < flat_by]
            if not end:
                continue
            close = end[-1]["c"]
            for at in checkpoints:
                today = B.until(sess, at)
                if len(today) < 4 or today[-1]["hm"] >= end[-1]["hm"]:
                    continue
                b = S.bias(today, p, hist)
                move = (close / today[-1]["c"] - 1) * 100
                rows.append({"symbol": sym, "index": sym in INDEX, "date": d, "at": at, "direction": b["direction"],
                             "strong": b["strong"], "move_pct": round(move, 3)})
    return summarise_bias(rows)


def _hits(rows):
    called = [r for r in rows if r["direction"] != "neutral"]
    right = [r for r in called if (r["move_pct"] > 0) == (r["direction"] == "up") and r["move_pct"] != 0]
    signed = [r["move_pct"] if r["direction"] == "up" else -r["move_pct"] for r in called]
    return {"calls": len(called), "right": len(right),
            "hit_rate_pct": round(100.0 * len(right) / len(called), 1) if called else None,
            "avg_move_in_call_dir_pct": round(sum(signed) / len(signed), 3) if signed else None,
            "neutral": len(rows) - len(called)}


def summarise_bias(rows):
    stocks = [r for r in rows if not r["index"]]
    idx = [r for r in rows if r["index"]]
    ups = [r for r in stocks if r["move_pct"] > 0]
    return {"rows": len(rows),
            "stocks_all": _hits(stocks),
            "stocks_strong": _hits([r for r in stocks if r["strong"]]),
            "index_all": _hits(idx),
            "index_strong": _hits([r for r in idx if r["strong"]]),
            "base_rate_up_pct": round(100.0 * len(ups) / len(stocks), 1) if stocks else None,
            "by_checkpoint": {at: _hits([r for r in stocks if r["at"] == at]) for at in CHECKPOINTS},
            "detail": rows}


def describe_bias_test(res):
    def line(name, h):
        if not h["calls"]:
            return "  %-22s no calls" % name
        return "  %-22s %4d calls, right %4d (%.0f%%), average move in the called direction %+.3f%%, %d neutral" % (
            name, h["calls"], h["right"], h["hit_rate_pct"], h["avg_move_in_call_dir_pct"], h["neutral"])
    out = ["Up/down bias vs what price did from the call to the flat-by time (%d readings)" % res["rows"],
           line("stocks, every call", res["stocks_all"]), line("stocks, strong calls", res["stocks_strong"]),
           line("NIFTY, every call", res["index_all"]), line("NIFTY, strong calls", res["index_strong"]),
           "  Base rate: stocks closed higher after %.0f%% of readings (a coin flip is about 50%%)." % (
               res["base_rate_up_pct"] or 0),
           "  By time of day (stocks):"]
    for at, h in res["by_checkpoint"].items():
        out.append("  " + line(at, h).strip())
    out.append("A week of sessions is a small sample. Not financial advice.")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Order blocks, liquidity and an up/down bias: scan or backtest.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("scan", "bias", "backtest", "backtest-bias"):
        s = sub.add_parser(name)
        s.add_argument("--dir", help="candle folder (default nse/candles); NIFTY.csv there gives the market bias")
        s.add_argument("--config", help="config.json to use (default nse/config.json)")
        s.add_argument("--json", action="store_true")
    for name in ("scan", "bias"):
        sub.choices[name].add_argument("--date")
        sub.choices[name].add_argument("--at", help="HH:MM: only bars closed by then")
        sub.choices[name].add_argument("--now", help='"YYYY-MM-DD HH:MM" IST')
    bt = sub.choices["backtest"]
    bt.add_argument("--target", default="liq", help="liq (next liquidity level), or a risk multiple like 2R or 3R")
    bt.add_argument("--trades", default=None, help="also list the trades of one variant, e.g. long/bias")
    a = ap.parse_args(argv)
    cfg = market.load_config(a.config) if a.config else nselib.config()
    data = load_all(a.dir or nselib.path("candles"))
    if not data:
        print("No candles saved. Fetch 5-minute candles (today and the previous session) and save them to nse/candles.")
        return 1
    if a.cmd in ("scan", "bias"):
        now = market.now_ist(a.now)
        latest = max(max(days) for days in data.values() if days)
        date = a.date or min(now.strftime("%Y-%m-%d"), latest)
        at = a.at
        if not at and date == now.strftime("%Y-%m-%d") and market.status(now, cfg)["phase"] == "open":
            at = now.strftime("%H:%M")
        res = scan(cfg, data, date, at)
        if a.cmd == "bias":
            res = {"date": date, "as_of": at, "market": res["market"],
                   "stocks": [{"symbol": r["symbol"], "last": r["last"], "bias": r["bias"]} for r in res["stocks"]]}
            if not a.json:
                m = res["market"]
                lines = ["Bias %s as of %s IST" % (date, at or "close")]
                if m:
                    lines.append("  Market (%s): %s%s. %s" % (m["symbol"], m["direction"].upper(),
                                                            " (strong)" if m["strong"] else "", m["why"]))
                ups = sum(r["bias"]["direction"] == "up" for r in res["stocks"])
                downs = sum(r["bias"]["direction"] == "down" for r in res["stocks"])
                lines.append("  Breadth: %d up, %d down, %d neutral" % (ups, downs, len(res["stocks"]) - ups - downs))
                for r in res["stocks"]:
                    b = r["bias"]
                    lines.append("  %-10s %-7s %s" % (r["symbol"], b["direction"] + ("*" if b["strong"] else ""), b["why"]))
                lines.append("A read of the bars so far, not a forecast. Not financial advice.")
                print("\n".join(lines))
                return 0
        print(json.dumps(res, indent=2) if a.json else describe_scan(res))
        return 0
    if a.cmd == "backtest-bias":
        res = bias_test(cfg, data)
        if a.json:
            res.pop("detail")
        print(json.dumps(res, indent=2) if a.json else describe_bias_test(res))
        return 0
    if a.target != "liq":
        try:
            float(a.target.upper().rstrip("R"))
        except ValueError:
            print("--target must be liq, or look like 2R or 3R")
            return 2
    res = backtest(cfg, data, a.target)
    print(json.dumps(res, indent=2) if a.json else describe_bt(res, cfg))
    if a.trades and not a.json:
        if a.trades not in res["variants"]:
            print("No variant %s (have: %s)" % (a.trades, ", ".join(res["variants"])))
            return 2
        print(describe_trades(res, a.trades))
    return 0


if __name__ == "__main__":
    sys.exit(main())
