#!/usr/bin/env python3
"""nse-backtest fno: do our setups work on NIFTY and BANKNIFTY, traded as F&O?

Runs the scanner's own detectors on the index candles (no stocks), takes
every first trigger per index, day and setup, and books each one four ways:

    points    the index move itself, before any cost: is there an edge at all?
    futures   1 lot of the index future, with futures charges (what-if only:
              one NIFTY lot needs about Rs 1.9 lakh of margin)
    option    1 lot of the at-the-money call (bullish setup) or put (bearish),
              bought, priced with Black-Scholes from the day's India VIX
    spread    1 lot of a debit spread: buy the ATM option, sell the one at
              the target, so the most it can lose is the net premium paid

Exits are the underlying's stop, target or the flat-by time, whichever comes
first, the same rules as edge.py. Option prices come from a model, not from
real quotes (free data has no option history), so every fill also pays
--opt-slip-pct of the premium for the spread. On expiry day the next expiry is
used, as nse-options does.

Time to expiry is counted in market minutes (252 sessions a year).

Expiries: NIFTY weekly, Thursday until 29 Aug 2025 and Tuesday after.
BANKNIFTY weekly on Wednesday until 13 Nov 2024, then monthly (last Thursday,
last Tuesday from Sep 2025). Holidays that move an expiry are ignored.
BANKNIFTY's volatility is India VIX x --bank-iv-mult.

A setup PASSes only on the option row (what Rs 50,000 can buy), on both
indices together, in the test period alone: --min-trades trades, expectancy
>= +0.15R after charges, profit factor >= 1.2, and a positive design period.

    python3 fno.py --dir data/60m --vix data/1d/INDIAVIX.csv --broker zerodha
    python3 fno.py --dir data/5m --vix data/1d/INDIAVIX.csv --json out/fno-5m.json

A backtest describes the past, not the future. Not financial advice.
"""

import argparse
import datetime as dt
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import edge as E  # noqa: E402  (also puts nse-setup on the path)
import bars as B  # noqa: E402
import charges  # noqa: E402
import nselib  # noqa: E402
import setups as S  # noqa: E402
from nselib import market  # noqa: E402

UNDERLYINGS = {"NIFTY": {"lot": 65, "step": 50}, "BANKNIFTY": {"lot": 30, "step": 100}}
RATE = 0.06
# Futures, per side, percent of turnover (Apr 2026 onward). NSE's own futures charge.
FUT = {"stt_sell": 0.05, "exch": 0.00173, "sebi": 0.0001, "ipft": 0.0001, "stamp_buy": 0.002, "gst": 18.0}
BROKERAGE = {"zerodha": lambda v: min(20.0, v * 0.0003), "groww": lambda v: 20.0}


# ---- expiries and option prices -------------------------------------------

def _last_weekday(y, m, wd):
    d = (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1))
    while d.weekday() != wd:
        d -= dt.timedelta(days=1)
    return d


def expiry(und, day):
    """Nearest expiry strictly after `day` (expiry day itself rolls to the next one)."""
    d = day + dt.timedelta(days=1)
    for _ in range(80):
        if und == "NIFTY":
            wd = 3 if d < dt.date(2025, 9, 1) else 1
            if d.weekday() == wd:
                return d
        else:
            if d <= dt.date(2024, 11, 13):
                if d.weekday() == 2:
                    return d
            else:
                wd = 3 if d < dt.date(2025, 9, 1) else 1
                if d == _last_weekday(d.year, d.month, wd):
                    return d
        d += dt.timedelta(days=1)
    raise ValueError("no expiry found after %s" % day)


def _ncdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs(spot, strike, years, vol, kind):
    years = max(years, 15.0 / 375 / 252)  # at least 15 market minutes left
    sd = vol * math.sqrt(years)
    d1 = (math.log(spot / strike) + (RATE + vol * vol / 2) * years) / sd
    d2 = d1 - sd
    if kind == "CE":
        return spot * _ncdf(d1) - strike * math.exp(-RATE * years) * _ncdf(d2)
    return strike * math.exp(-RATE * years) * _ncdf(-d2) - spot * _ncdf(-d1)


def years_left(day, hm, exp):
    """Trading time to expiry, in years of 252 sessions of 375 minutes.

    Time is counted in market minutes, not calendar time, so an option loses
    most of a day's value during the session (as traded premiums do) and
    weekends cost nothing. Holidays are ignored.
    """
    h, m = map(int, hm.split(":"))
    left_today = max(0.0, (15 * 60 + 30) - (h * 60 + m)) / 375.0
    full = 0
    d = day + dt.timedelta(days=1)
    while d <= exp:
        if d.weekday() < 5:
            full += 1
        d += dt.timedelta(days=1)
    return (left_today + full) / 252.0


def bar_end(sess, k):
    """Time the trigger bar closes (entry happens then)."""
    step = B.interval_minutes(sess) if len(sess) > 1 else 5
    h, m = map(int, sess[k - 1]["hm"].split(":"))
    t = h * 60 + m + step
    return "%02d:%02d" % (t // 60, t % 60)


# ---- costs ------------------------------------------------------------------

def fut_charges(broker, buy, sell, qty):
    bv, sv = buy * qty, sell * qty
    brk = BROKERAGE[broker](bv) + BROKERAGE[broker](sv)
    exch = (bv + sv) * FUT["exch"] / 100
    sebi = (bv + sv) * FUT["sebi"] / 100
    ipft = (bv + sv) * FUT["ipft"] / 100
    tot = brk + exch + sebi + ipft + sv * FUT["stt_sell"] / 100 + bv * FUT["stamp_buy"] / 100
    tot += (brk + exch + sebi + ipft) * FUT["gst"] / 100
    return tot


def opt_net(broker, buy, sell, qty):
    """Net rupees of one bought option leg, after charges."""
    c = charges.trade_charges(broker, max(buy, 0.05), max(sell, 0.05), qty, "options", "NSE")
    return c["net_pnl"], c["total_charges"]


# ---- data -------------------------------------------------------------------

def load_vix(path):
    """date -> previous session's India VIX close, as a fraction."""
    rows = sorted((b["d"], b["c"]) for b in B.load(path))
    closes = {}
    for d, c in rows:
        closes[d] = c
    dates = sorted(closes)
    return {d: closes[dates[i - 1]] / 100.0 for i, d in enumerate(dates) if i}


def context(path):
    """Like edge.nifty_context, for any index file."""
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
    return days, out


def nearest_vix(vix, d):
    if d in vix:
        return vix[d]
    earlier = [k for k in vix if k < d]
    return vix[max(earlier)] if earlier else None


# ---- the trade, four ways -----------------------------------------------------

def book(cfg, a, und, s, side, rr, vix_frac, flat_by):
    lot, step = UNDERLYINGS[und]["lot"], UNDERLYINGS[und]["step"]
    broker = cfg["broker"]
    e, st = s["entry"], s["stop"]
    risk = abs(e - st)
    sign = 1 if side == "long" else -1
    t = e + sign * rr * risk
    outcome, upx, at = E.play(s["sess"], s["k"], e, st, t, side, flat_by, 0.0)
    if outcome == "flat":
        at = flat_by
    day = dt.date.fromisoformat(s["date"])
    t0 = bar_end(s["sess"], s["k"])
    exp = expiry(und, day)
    y0, y1 = years_left(day, t0, exp), years_left(day, at, exp)
    vol = vix_frac * (a.bank_iv_mult if und == "BANKNIFTY" else 1.0)
    kind = "CE" if side == "long" else "PE"
    k_atm = round(e / step) * step
    width = max(step, math.ceil(rr * risk / step) * step)
    k_far = k_atm + sign * width
    slip = a.opt_slip_pct / 100.0
    fut_slip = a.slip_pct / 100.0
    out = {}

    # points: the move itself, no costs, no slippage
    out["points"] = {"net": sign * (upx - e), "risk": risk, "charges": 0.0, "gross": sign * (upx - e)}

    # futures: 1 lot, index level as the future's price (basis ignored), slippage both ways
    fe, fx = e * (1 + sign * fut_slip), upx * (1 - sign * fut_slip)
    buy, sell = (fe, fx) if side == "long" else (fx, fe)
    ch = fut_charges(broker, buy, sell, lot)
    ch_stop = fut_charges(broker, *((fe, st) if side == "long" else (st, fe)), lot)
    out["futures"] = {"gross": sign * (fx - fe) * lot, "charges": ch, "net": sign * (fx - fe) * lot - ch,
                      "risk": abs(fe - st) * lot + ch_stop}

    # option: buy 1 lot ATM
    p0 = bs(e, k_atm, y0, vol, kind) * (1 + slip)
    p1 = bs(upx, k_atm, y1, vol, kind) * (1 - slip)
    ps = bs(st, k_atm, y0, vol, kind) * (1 - slip)          # if the stop hit at once
    net, chg = opt_net(broker, p0, p1, lot)
    loss_at_stop = -opt_net(broker, p0, ps, lot)[0]
    out["option"] = {"gross": (p1 - p0) * lot, "charges": chg, "net": net, "risk": loss_at_stop,
                     "premium": round(p0, 2), "cost": round(p0 * lot, 0),
                     "fits": loss_at_stop <= float(cfg["max_loss_per_trade_inr"]) and p0 * lot <= a.capital}

    # debit spread: buy ATM, sell the strike at the target
    q0 = bs(e, k_far, y0, vol, kind) * (1 - slip)
    q1 = bs(upx, k_far, y1, vol, kind) * (1 + slip)
    qs = bs(st, k_far, y0, vol, kind) * (1 + slip)
    n_buy, c_buy = opt_net(broker, p0, p1, lot)
    n_sell, c_sell = opt_net(broker, q1, q0, lot)            # sold at q0, bought back at q1
    risk_sp = -(opt_net(broker, p0, ps, lot)[0] + opt_net(broker, qs, q0, lot)[0])
    debit = (p0 - q0) * lot
    out["spread"] = {"gross": (p1 - p0 - q1 + q0) * lot, "charges": c_buy + c_sell, "net": n_buy + n_sell,
                     "risk": risk_sp, "cost": round(debit, 0),
                     "fits": risk_sp <= float(cfg["max_loss_per_trade_inr"]) and debit <= a.capital}
    # capped spread: the nearest-the-money 1-step-wide debit spread whose worst case,
    # after charges, fits max_loss_per_trade_inr (None when none does within 10 steps)
    cap = float(cfg["max_loss_per_trade_inr"])
    out["capspread"] = {"gross": 0.0, "charges": 0.0, "net": 0.0, "risk": 0.0, "cost": 0, "fits": False}
    for i in range(0, 11):
        k1 = k_atm + sign * i * step
        k2 = k1 + sign * step
        b0 = bs(e, k1, y0, vol, kind) * (1 + slip)
        s0 = bs(e, k2, y0, vol, kind) * (1 - slip)
        if b0 - s0 <= 0.05:
            break
        worst = -(opt_net(broker, b0, 0.05, lot)[0] + opt_net(broker, 0.05, s0, lot)[0])
        if worst <= cap:
            b1 = bs(upx, k1, y1, vol, kind) * (1 - slip)
            s1 = bs(upx, k2, y1, vol, kind) * (1 + slip)
            nb, cb = opt_net(broker, b0, b1, lot)
            ns, cs = opt_net(broker, s1, s0, lot)
            out["capspread"] = {"gross": (b1 - b0 - s1 + s0) * lot, "charges": cb + cs, "net": nb + ns,
                                "risk": worst, "cost": round((b0 - s0) * lot, 0), "fits": True,
                                "strikes": [k1, k2], "otm_steps": i}
            break
    meta = {"und": und, "date": s["date"], "setup": s["setup"], "side": side, "bar": s["bar"], "entry": e,
            "stop": st, "target": round(t, 2), "outcome": outcome, "exit": round(upx, 2), "exit_at": at,
            "expiry": exp.isoformat(), "vol": round(vol, 4), "strike": k_atm, "far_strike": k_far}
    return meta, out



# ---- premium selling: an intraday iron fly ------------------------------------

WINGS = {"NIFTY": 200, "BANKNIFTY": 500}


def iron_fly(cfg, a, und, sess, day, vix_frac, flat_by, stop_mult, same_day=False):
    """Sell the ATM call and put at the second bar's open, buy wings WINGS away, close at flat_by.

    stop_mult > 0 closes early once the open loss reaches stop_mult x the credit (checked on bar closes).
    """
    if len(sess) < 3:
        return None
    lot, step, w = UNDERLYINGS[und]["lot"], UNDERLYINGS[und]["step"], WINGS[und]
    broker, slip = cfg["broker"], a.opt_slip_pct / 100.0
    vol = vix_frac * (a.bank_iv_mult if und == "BANKNIFTY" else 1.0)
    exp = expiry(und, day - dt.timedelta(days=1)) if same_day else expiry(und, day)
    if same_day and exp != day:
        return None
    s0, t0 = sess[1]["o"], sess[1]["hm"]
    k = round(s0 / step) * step
    legs = [("CE", k, -1), ("PE", k, -1), ("CE", k + w, 1), ("PE", k - w, 1)]

    def value(spot, hm):
        y = years_left(day, hm, exp)
        return [bs(spot, kk, y, vol, kind) for kind, kk, _ in legs]

    open_px = [px * (1 - slip) if q < 0 else px * (1 + slip) for px, (_, _, q) in zip(value(s0, t0), legs)]
    credit = sum(-q * px for px, (_, _, q) in zip(open_px, legs))
    if credit <= 0:
        return None
    exit_spot, exit_hm, why = None, flat_by, "flat"
    for b in sess[2:]:
        if b["hm"] >= flat_by:
            exit_spot = b["o"]
            break
        if stop_mult:
            v = value(b["c"], b["hm"])
            cost = sum(-q * px for px, (_, _, q) in zip(v, legs))
            if cost - credit >= stop_mult * credit:
                exit_spot, exit_hm, why = b["c"], b["hm"], "stop"
                break
        exit_spot = b["c"]
    close_px = [px * (1 + slip) if q < 0 else px * (1 - slip) for px, (_, _, q) in zip(value(exit_spot, exit_hm), legs)]
    net, chg = 0.0, 0.0
    for o, c, (_, _, q) in zip(open_px, close_px, legs):
        n, ch = opt_net(broker, c, o, lot) if q < 0 else opt_net(broker, o, c, lot)
        net, chg = net + n, chg + ch
    max_loss = (w - credit) * lot + chg
    return {"und": und, "date": day.isoformat(), "bar": t0, "strike": k, "expiry": exp.isoformat(),
            "expiry_day_next": (exp - day).days <= 1, "credit": round(credit, 2), "exit": why,
            "net": round(net, 2), "gross": round(net + chg, 2), "charges": round(chg, 2), "risk": round(max_loss, 2),
            "r": round(net / max_loss, 3) if max_loss > 0 else 0.0, "outcome": why}


def premium_report(cfg, a, days_by, vix, cut, flat_by):
    print("Iron fly (sell ATM straddle, buy wings NIFTY +/-%d, BANKNIFTY +/-%d), in at the 2nd bar, out by %s."
          % (WINGS["NIFTY"], WINGS["BANKNIFTY"], flat_by))
    print("%-10s %-14s %-5s | %-24s | %-24s | %s" % ("index", "days", "stop", "design: n win expR PF",
                                                     "test: n win expR PF", "test net Rs / charges / median max loss"))
    out = []
    for und, days in days_by.items():
        for which in ("all", "day before expiry", "expiry day"):
            for sm in (0.0, 1.0):
                ts = []
                for d, sess in days.items():
                    v = nearest_vix(vix, d)
                    if not v:
                        continue
                    r = iron_fly(cfg, a, und, sess, dt.date.fromisoformat(d), v, flat_by, sm,
                                 same_day=(which == "expiry day"))
                    if r and (which in ("all", "expiry day") or r["expiry_day_next"]):
                        ts.append(r)
                ds, tt = E.stats([t for t in ts if t["date"] < cut]), E.stats([t for t in ts if t["date"] >= cut])

                def f(s):
                    return "0" if not s.get("n") else "%3d %3.0f%% %+.2f %5s" % (
                        s["n"], s["win_pct"], s["exp_r"], "-" if s["pf"] is None else "%.2f" % s["pf"])
                ml = sorted(t["risk"] for t in ts) or [0]
                print("%-10s %-14s %-5s | %-24s | %-24s | %s" % (
                    und, which[:14], "%gx" % sm if sm else "off", f(ds), f(tt),
                    ("%.0f / %.0f / %.0f" % (tt["net"], tt["charges"], ml[len(ml) // 2])) if tt.get("n") else "-"))
                out.append({"und": und, "days": which, "stop_mult": sm, "design": ds, "test": tt, "trades": ts})
    return out


def trend_ok(ctx, d, hm, side):
    c = ctx.get(d)
    if not c or c["prev_close"] is None:
        return False
    seen = [b for b in c["bars"] if b["hm"] <= hm]
    if not seen:
        return False
    last, opened = seen[-1]["c"], c["bars"][0]["o"]
    if side == "long":
        return last > opened and last > c["prev_close"] and c["trend_up"]
    return last < opened and last < c["prev_close"] and not c["trend_up"]


def stats(rows, inst):
    ts = [{"net": r[inst]["net"], "r": r[inst]["net"] / r[inst]["risk"] if r[inst]["risk"] > 0 else 0.0,
           "gross": r[inst]["gross"], "charges": r[inst]["charges"], "outcome": r["meta"]["outcome"],
           "date": r["meta"]["date"], "bar": r["meta"]["bar"]} for r in rows if r[inst]["risk"] > 0]
    return E.stats(ts)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", required=True, help="folder with NIFTY.csv and BANKNIFTY.csv intraday candles")
    ap.add_argument("--vix", required=True, help="daily INDIAVIX.csv")
    ap.add_argument("--config", default=os.path.join(HERE, "paper-config.json"))
    ap.add_argument("--broker", default="zerodha")
    ap.add_argument("--capital", type=float, default=50000)
    ap.add_argument("--setups", default="orb,flag,bounce,bear_trap,ob,orb_down,bear_flag,fade,bull_trap,ob_down")
    ap.add_argument("--rr", default="1.5,2,3")
    ap.add_argument("--filter", default="none,trend")
    ap.add_argument("--slip-pct", type=float, default=0.02, help="futures slippage per fill, percent of price")
    ap.add_argument("--opt-slip-pct", type=float, default=0.5, help="option slippage per fill, percent of premium")
    ap.add_argument("--bank-iv-mult", type=float, default=1.2)
    ap.add_argument("--design-share", type=float, default=0.67)
    ap.add_argument("--min-trades", type=int, default=150)
    ap.add_argument("--json")
    a = ap.parse_args(argv)

    cfg = json.load(open(a.config))
    cfg["broker"] = a.broker
    p, tick = S.params(cfg), nselib.tick(cfg)
    last_entry = cfg.get("no_entries_after", "14:45")
    vix = load_vix(a.vix)
    setups_ = [x.strip() for x in a.setups.split(",") if x.strip()]

    sigs, ctxs, all_dates = [], {}, set()
    for und in UNDERLYINGS:
        path = os.path.join(a.dir, und + ".csv")
        if not os.path.exists(path):
            print("missing %s" % path, file=sys.stderr)
            continue
        days, ctxs[und] = context(path)
        dates = sorted(days)
        all_dates.update(dates)
        for i, d in enumerate(dates):
            if i == 0 or len(days[d]) < 3:
                continue
            prev = [b for dd in dates[max(0, i - 2):i] for b in days[dd]]
            for name in setups_:
                fired = E.first_trigger(days[d], prev, name, p, tick, last_entry)
                if fired:
                    k, r = fired
                    if r.get("stop") is None:
                        continue
                    sigs.append({"und": und, "date": d, "setup": name, "k": k, "bar": r["bar"],
                                 "entry": r["entry"], "stop": r["stop"], "sess": days[d]})
    dates = sorted(all_dates)
    if not dates:
        print("no candles")
        return 1
    cut = dates[min(len(dates) - 1, max(1, int(len(dates) * a.design_share)))]
    flat_by = market.status(market.now_ist("%s 10:00" % dates[-1]), cfg)["flat_by"]
    print("F&O edge report: %d sessions %s to %s, NIFTY lot %d, BANKNIFTY lot %d, broker %s, flat by %s. "
          "Design %s to %s, test %s to %s. Option slippage %.1f%% of premium a fill."
          % (len(dates), dates[0], dates[-1], UNDERLYINGS["NIFTY"]["lot"], UNDERLYINGS["BANKNIFTY"]["lot"],
             a.broker, flat_by, dates[0], [d for d in dates if d < cut][-1], cut, dates[-1], a.opt_slip_pct))

    def f(s):
        if not s.get("n"):
            return "%-24s" % "0"
        return "%3d %3.0f%% %+.2f %5s" % (s["n"], s["win_pct"], s["exp_r"], "-" if s["pf"] is None else "%.2f" % s["pf"])

    print("%-9s %3s %-5s | %-20s | %-20s | %-20s | %-32s | %-20s | %s" % (
        "setup", "R", "filt", "points (test)", "futures (test)", "spread (test)", "option, design | test",
        "option net/charges", "verdict"))
    rows_out = []
    for name in setups_:
        side = E.side_of(name)
        sub = [s for s in sigs if s["setup"] == name]
        for rr in [float(x) for x in a.rr.split(",")]:
            for filt in a.filter.split(","):
                booked = []
                for s in sub:
                    risk = abs(s["entry"] - s["stop"])
                    if risk <= 0 or (s["stop"] >= s["entry"] if side == "long" else s["stop"] <= s["entry"]):
                        continue
                    if risk / s["entry"] * 100 < E.MIN_RISK_PCT:
                        continue
                    if filt == "trend" and not trend_ok(ctxs[s["und"]], s["date"], s["bar"], side):
                        continue
                    v = nearest_vix(vix, s["date"])
                    if not v:
                        continue
                    meta, res = book(cfg, a, s["und"], s, side, rr, v, flat_by)
                    res["meta"] = meta
                    booked.append(res)
                des = [r for r in booked if r["meta"]["date"] < cut]
                tst = [r for r in booked if r["meta"]["date"] >= cut]
                sd = {i: stats(des, i) for i in ("points", "futures", "option", "spread", "capspread")}
                stt = {i: stats(tst, i) for i in ("points", "futures", "option", "spread", "capspread")}
                fits = [r for r in tst if r["option"]["fits"]]
                v = E.verdict(sd["option"], stt["option"], a.min_trades)
                o = stt["option"]
                money = ("%7.0f %6.0f" % (o["net"], o["charges"])) if o.get("n") else "0"
                print("%-9s %3g %-5s | %s | %s | %s | %s | %s | %-20s | %s" % (
                    name, rr, filt, f(stt["points"]), f(stt["futures"]), f(stt["spread"]),
                    f(sd["option"]), f(o), money, v))
                cd, ct = sd["capspread"], stt["capspread"]
                print("%-9s %3g %-5s   capped spread (worst case <= Rs %d): design %s | test %s | test net %s"
                      % (name, rr, filt, cfg["max_loss_per_trade_inr"], f(cd), f(ct),
                         "%.0f" % ct["net"] if ct.get("n") else "-"))
                rows_out.append({"setup": name, "side": side, "rr": rr, "filter": filt, "design": sd, "test": stt,
                                 "by_index_test": {u: stats([r for r in tst if r["meta"]["und"] == u], "option")
                                                   for u in UNDERLYINGS},
                                 "option_fits_cap_test": {"n": len(fits), "stats": stats(fits, "option")},
                                 "spread_fits_cap_test": stats([r for r in tst if r["spread"]["fits"]], "spread"),
                                 "verdict": v,
                                 "trades": [dict(r["meta"], **{k: {kk: (round(vv, 2) if isinstance(vv, float) else vv)
                                                                   for kk, vv in r[k].items()}
                                                               for k in ("points", "futures", "option", "spread", "capspread")})
                                            for r in booked]})
    cost = [r["option"]["cost"] for row in rows_out for r in row["trades"] if row["rr"] == 2]
    risk = [r["option"]["risk"] for row in rows_out for r in row["trades"] if row["rr"] == 2]
    if cost:
        cost.sort()
        risk.sort()
        print("1 lot ATM option at entry: median cost Rs %.0f, median loss at the stop Rs %.0f; "
              "%d%% of trades lose more than Rs %s at the stop."
              % (cost[len(cost) // 2], risk[len(risk) // 2],
                 100 * sum(x > float(cfg["max_loss_per_trade_inr"]) for x in risk) / len(risk),
                 cfg["max_loss_per_trade_inr"]))
    print("Columns: n, win rate, expectancy in R after charges, profit factor. Points has no costs. "
          "Option prices are modelled (Black-Scholes on India VIX), not real quotes. PASS is judged on the option "
          "row: %d+ test trades, >= +%.2fR, PF >= %.1f, positive design. Not financial advice."
          % (a.min_trades, E.PASS_EXP_R, E.PASS_PF))
    days_by = {u: B.sessions(B.load(os.path.join(a.dir, u + ".csv"))) for u in UNDERLYINGS
               if os.path.exists(os.path.join(a.dir, u + ".csv"))}
    prem = premium_report(cfg, a, days_by, vix, cut, flat_by)
    print("Iron fly prices are modelled too; real near-expiry premiums often run richer than India VIX implies.")
    if a.json:
        with open(a.json, "w") as fh:
            json.dump({"cut": cut, "dates": dates, "rows": rows_out, "premium": prem}, fh)
    return 0


if __name__ == "__main__":
    sys.exit(main())
