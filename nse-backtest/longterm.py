#!/usr/bin/env python3
"""nse-backtest longterm: does a long-term, multi-strategy index blend beat NIFTY 50?

Tests the "four sleeves" plan (core index, quality, value, momentum and
low-volatility) on the daily NAVs of real index funds and ETFs (mfapi.in).
A fund NAV is what you could really have bought: after the fund's costs, with
dividends reinvested, and only from its launch, so there is no back-filled
index history. Indices are built from their real past members, so this also
avoids the survivorship bias that flattered the single-stock momentum test.
NIFTY 50 and Next 50 also get a longer price-only history from Yahoo.

    python3 longterm.py --fetch --dir data/idx            # download fund NAVs and index history
    python3 longterm.py --dir data/idx --json out.json    # run the report

What it reports:
- each fund alone and each blend: CAGR, worst drop, longest time under water;
- every rolling 3-, 5- and 7-year window (one start a month): how often the
  blend beat NIFTY 50, its median and worst CAGR;
- a ₹10,000 monthly SIP: what it grew to, and its internal rate of return;
- a split from --live-from, the stretch when every fund existed.

Blends are rebalanced to target weights once a year. Taxes are ignored.
Analysis only: it never places orders. Not financial advice.
"""

import argparse
import csv
import datetime as dt
import http.cookiejar
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request

# file name -> (search words for a real index fund or ETF on mfapi.in, label).
# Fund NAVs are used instead of index values: they are what you could really
# have bought, already after the fund's costs and tracking error, with
# dividends reinvested, and they only exist from launch (no back-filled history).
FUNDS = {
    "NIFTY50": ("nifty 50 index|uti nifty 50|uti nifty index|icici prudential nifty 50 index|hdfc nifty 50 index|nifty 50 index fund", "NIFTY 50 index fund"),
    "NEXT50": ("nifty next 50 index", "NIFTY Next 50 index fund"),
    "MIDCAP150": ("midcap 150 index", "NIFTY Midcap 150 index fund"),
    "QUALITY30": ("quality 30", "Quality 30 (NIFTY 100 or 200) fund"),
    "VALUE20": ("value 20", "NIFTY50 Value 20 fund"),
    "MOMENTUM30": ("momentum 30", "NIFTY200 Momentum 30 fund"),
    "LOWVOL30": ("low volatility 30", "NIFTY100 Low Volatility 30 fund"),
    "EQUAL100": ("nifty 100 equal weight", "NIFTY100 Equal Weight fund"),
}
# Long price-only history from Yahoo (no dividends), for the core sleeve only.
YAHOO = {"NIFTY50_LONG": "^NSEI", "NEXT50_LONG": "^NSMIDCP", "NIFTY100_LONG": "^CNX100"}
INDICES = {k: (v[1], 0.0) for k, v in FUNDS.items()}
INDICES.update({k: (v, 0.0020) for k, v in YAHOO.items()})  # price index: take off a typical index-fund cost

# Blends to test. Weights sum to 1. The plan's stock sleeves are stood in for
# by indices: quality compounders -> Quality 30, growth at a reasonable price
# -> Value 20 + Midcap 150 (a rough proxy; real GARP picks can't be back-tested
# without point-in-time fundamentals).
BLENDS = {
    "plan: 4 sleeves": {"NIFTY50": 0.25, "NEXT50": 0.15, "QUALITY30": 0.25, "VALUE20": 0.10,
                        "MIDCAP150": 0.10, "MOMENTUM30": 0.075, "LOWVOL30": 0.075},
    "plan, value + low-vol in place of quality (from 2019)": {"NIFTY50": 0.30, "NEXT50": 0.15, "VALUE20": 0.15,
                                                              "MIDCAP150": 0.20, "LOWVOL30": 0.20},
    "core + value + low-vol (from 2018)": {"NIFTY50": 0.40, "NEXT50": 0.15, "VALUE20": 0.20, "LOWVOL30": 0.25},
    "factor mix (quality + value + low-vol)": {"QUALITY30": 1 / 3, "VALUE20": 1 / 3, "LOWVOL30": 1 / 3},
    "NIFTY 50 + Next 50 (70/30)": {"NIFTY50": 0.7, "NEXT50": 0.3},
    "long: NIFTY 50 + Next 50 (70/30)": {"NIFTY50_LONG": 0.7, "NEXT50_LONG": 0.3},
}

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}
SKIP = ("idcw", "dividend", "regular", "fof", "fund of fund", "bonus", "payout", "sdl", "gilt", "debt", "alpha low")


# ---------------------------------------------------------------- fetching

def get(url, tries=4):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return r.read()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(3 * (i + 1))


def nav_history(code):
    data = json.loads(get("https://api.mfapi.in/mf/%s" % code))
    out = {}
    for r in data.get("data") or []:
        try:
            v = float(r["nav"])
        except (KeyError, ValueError):
            continue
        if v > 0:
            out[dt.datetime.strptime(r["date"], "%d-%m-%Y").date()] = v
    return data.get("meta", {}).get("scheme_name", ""), out


def pick_fund(queries):
    """The oldest fund matching one of the |-separated searches, in a growth/direct or ETF form, with steady daily NAVs."""
    found, seen = [], set()
    for words in queries.split("|"):
        for x in json.loads(get("https://api.mfapi.in/mf/search?q=" + urllib.parse.quote(words))):
            if x["schemeCode"] not in seen:
                seen.add(x["schemeCode"])
                found.append((words, x))
    best = None
    for words, x in found:
        name = x["schemeName"].lower().replace("-", " ")
        if any(w not in name for w in words.split()) or any(s in name for s in SKIP):
            continue
        if "next" in name and "next" not in words:
            continue
        if "etf" not in name and not ("direct" in name and "growth" in name):
            continue
        try:
            full, nav = nav_history(x["schemeCode"])
        except Exception as e:
            print("  %s: %s" % (x["schemeCode"], e), file=sys.stderr)
            continue
        days = sorted(nav)
        if len(days) < 500 or (dt.date.today() - days[-1]).days > 10:
            continue
        span = (days[-1] - days[0]).days / 365.25
        if len(days) / span < 100:  # too gappy (some ETFs publish rarely); smaller gaps are carried forward
            continue
        if best is None or days[0] < best[2][0]:
            best = (x["schemeCode"], full, days, nav)
        time.sleep(0.3)
    return best


def yahoo(ticker, start_year):
    p1 = int(dt.datetime(start_year, 1, 1, tzinfo=dt.timezone.utc).timestamp())
    p2 = int(time.time())
    url = "https://query1.finance.yahoo.com/v8/finance/chart/%s?interval=1d&period1=%d&period2=%d" % (
        urllib.parse.quote(ticker), p1, p2)
    res = json.loads(get(url))["chart"]["result"][0]
    closes = res["indicators"]["quote"][0]["close"]
    out = {}
    for t, c in zip(res.get("timestamp") or [], closes):
        if c:
            out[dt.datetime.fromtimestamp(t, IST).date()] = float(c)
    return out


IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def save(dirpath, fname, series, kind, source):
    days = sorted(series)
    with open(os.path.join(dirpath, fname + ".csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "value", "kind", "source"])
        for d in days:
            w.writerow([d.isoformat(), series[d], kind, source])
    print("%-14s %-5s %5d days %s to %s  %s" % (fname, kind, len(days), days[0], days[-1], source))


def fetch(dirpath, start_year, end):
    os.makedirs(dirpath, exist_ok=True)
    ok = 0
    for fname, (words, _) in FUNDS.items():
        try:
            best = pick_fund(words)
        except Exception as e:
            print("%-14s search failed: %s" % (fname, e))
            continue
        if not best:
            print("%-14s NO FUND FOUND" % fname)
            continue
        code, full, days, nav = best
        save(dirpath, fname, nav, "NAV", "%s %s" % (code, full))
        ok += 1
    for fname, ticker in YAHOO.items():
        try:
            s = {d: v for d, v in yahoo(ticker, start_year).items() if d.year >= start_year}
            save(dirpath, fname, s, "PRICE", "Yahoo " + ticker)
            ok += 1
        except Exception as e:
            print("%-14s Yahoo %s failed: %s" % (fname, ticker, e))
    return ok


# ---------------------------------------------------------------- analysis

def load(dirpath):
    data, kinds, sources = {}, {}, {}
    for fname in INDICES:
        p = os.path.join(dirpath, fname + ".csv")
        if not os.path.exists(p):
            continue
        with open(p) as f:
            rows = list(csv.DictReader(f))
        data[fname] = {dt.date.fromisoformat(r["date"]): float(r["value"]) for r in rows if float(r["value"]) > 0}
        kinds[fname] = rows[0]["kind"] if rows else "?"
        sources[fname] = rows[0].get("source", "") if rows else ""
    return data, kinds, sources


SPLIT = 0.25  # a one-day move beyond 25% is an ETF unit split or bad print, not a market move (NSE bands are 10-20%)


def daily_returns(series, cost, cal, label=""):
    """Returns on the calendar `cal` (NAV carried forward over days a fund didn't publish), after a yearly cost."""
    drag = cost / 248.0
    known = sorted(series)
    out, j, prev = {}, 0, None
    for d in cal:
        while j < len(known) and known[j] <= d:
            j += 1
        v = series[known[j - 1]] if j else None
        if v is not None and prev is not None:
            r = v / prev - 1
            if abs(r) > SPLIT:
                print("  %s %s: %+.0f%% one-day jump treated as a unit split" % (label, d, 100 * r))
                r = 0.0
            out[d] = r - drag
        prev = v if v is not None else prev
    return out


def blend_curve(rets, weights, days):
    """Value of ₹1 in a blend rebalanced to target weights each new calendar year."""
    hold = dict(weights)
    v, year, curve = 1.0, None, {}
    for d in days:
        if year is not None and d.year != year:
            hold = {k: v * w for k, w in weights.items()}  # yearly rebalance
        elif year is None:
            hold = {k: w for k, w in weights.items()}
        year = d.year
        hold = {k: x * (1 + rets[k].get(d, 0.0)) for k, x in hold.items()}
        v = sum(hold.values())
        curve[d] = v
    return curve


def cagr(a, b, years):
    return (b / a) ** (1 / years) - 1 if years > 0 and a > 0 else float("nan")


def drawdown(curve, days):
    peak, worst, under, longest, start = 0, 0, None, 0, None
    for d in days:
        v = curve[d]
        if v >= peak:
            peak = v
            if start is not None:
                longest = max(longest, (d - start).days)
            start = None
        else:
            start = start or d
            worst = min(worst, v / peak - 1)
    if start is not None:
        longest = max(longest, (days[-1] - start).days)
    return worst, longest / 365.25


def month_starts(days):
    out, seen = [], set()
    for d in days:
        if (d.year, d.month) not in seen:
            seen.add((d.year, d.month))
            out.append(d)
    return out


def rolling(curve, bench, days, years):
    """Each monthly start with `years` of data after it: (strategy CAGR, benchmark CAGR)."""
    starts = month_starts(days)
    idx = {d: i for i, d in enumerate(days)}
    res = []
    for s in starts:
        target = dt.date(s.year + years, s.month, min(s.day, 28))
        j = next((k for k in range(idx[s], len(days)) if days[k] >= target), None)
        if j is None:
            break
        e = days[j]
        res.append((s, cagr(curve[s], curve[e], years), cagr(bench[s], bench[e], years)))
    return res


def sip(curve, days, monthly=10000.0):
    units, flows = 0.0, []
    for s in month_starts(days):
        units += monthly / curve[s]
        flows.append((s, -monthly))
    end = days[-1]
    value = units * curve[end]
    flows.append((end, value))
    lo, hi = -0.99, 1.0  # IRR by bisection
    for _ in range(100):
        mid = (lo + hi) / 2
        npv = sum(f / (1 + mid) ** ((d - flows[0][0]).days / 365.25) for d, f in flows)
        lo, hi = (mid, hi) if npv > 0 else (lo, mid)
    return monthly * (len(flows) - 1), value, (lo + hi) / 2


def median(xs):
    xs = sorted(xs)
    n = len(xs)
    return float("nan") if not n else (xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2)


def pct(x):
    return "n/a" if x is None or (isinstance(x, float) and math.isnan(x)) else "%+.1f%%" % (100 * x)


def report(dirpath, live_from, out_json):
    data, kinds, sources = load(dirpath)
    if "NIFTY50" not in data and "NIFTY50_LONG" not in data:
        sys.exit("NIFTY50.csv missing: run --fetch first")
    first = {k: min(v) for k, v in data.items()}
    result = {"kinds": kinds, "series": {}, "blends": {}}

    print("Data (NAV = real fund, after its costs, dividends reinvested; PRICE = index level, no dividends):")
    for k, v in data.items():
        ds = sorted(v)
        print("  %-14s %-5s %s to %s  %s" % (k, kinds[k], ds[0], ds[-1], sources.get(k, "")))

    def evaluate(label, weights):
        if any(k not in data for k in weights):
            print("\n%s: skipped (missing %s)" % (label, [k for k in weights if k not in data]))
            return None
        bench = "NIFTY50_LONG" if any(k.endswith("_LONG") for k in weights) else "NIFTY50"
        if bench not in data:
            return None
        start = max(first[k] for k in list(weights) + [bench])
        cal = sorted(d for d in data[bench] if d >= start)
        keys = set(weights) | {bench}
        rets = {k: daily_returns(data[k], INDICES[k][1], cal, k) for k in keys}
        common = cal[1:]
        if len(common) < 500:
            return None
        cur = blend_curve(rets, weights, common)
        ben = blend_curve(rets, {bench: 1.0}, common)
        cur[cal[0]] = ben[cal[0]] = 1.0
        common = cal
        yrs = (common[-1] - common[0]).days / 365.25
        r = {"from": common[0].isoformat(), "to": common[-1].isoformat(),
             "cagr": cagr(1, cur[common[-1]], yrs), "nifty_cagr": cagr(1, ben[common[-1]], yrs)}
        r["max_dd"], r["underwater_yrs"] = drawdown(cur, common)
        r["nifty_max_dd"], _ = drawdown(ben, common)
        for n in (3, 5, 7):
            rw = rolling(cur, ben, common, n)
            if rw:
                r["roll%d" % n] = {"windows": len(rw), "beat_share": sum(a > b for _, a, b in rw) / len(rw),
                                   "median": median([a for _, a, _ in rw]), "worst": min(a for _, a, _ in rw),
                                   "nifty_median": median([b for _, _, b in rw]),
                                   "median_gap": median([a - b for _, a, b in rw])}
        paid, val, irr = sip(cur, common)
        _, nval, nirr = sip(ben, common)
        r["sip"] = {"paid": paid, "value": val, "irr": irr, "nifty_value": nval, "nifty_irr": nirr}
        live = [d for d in common if d >= live_from]
        if len(live) > 250:
            ly = (live[-1] - live[0]).days / 365.25
            r["live"] = {"from": live[0].isoformat(), "cagr": cagr(cur[live[0]], cur[live[-1]], ly),
                         "nifty_cagr": cagr(ben[live[0]], ben[live[-1]], ly)}
            r["live"]["max_dd"], _ = drawdown(cur, live)
        print("\n%s  (%s to %s, %.1f years; benchmark %s)" % (label, r["from"], r["to"], yrs, bench))
        print("  CAGR %s vs NIFTY 50 %s | worst drop %s (NIFTY %s) | longest under water %.1f years" % (
            pct(r["cagr"]), pct(r["nifty_cagr"]), pct(r["max_dd"]), pct(r["nifty_max_dd"]), r["underwater_yrs"]))
        for n in (3, 5, 7):
            x = r.get("roll%d" % n)
            if x:
                print("  rolling %dy (%d windows): beat NIFTY %.0f%% of the time | median %s vs %s | worst %s" % (
                    n, x["windows"], 100 * x["beat_share"], pct(x["median"]), pct(x["nifty_median"]), pct(x["worst"])))
        print("  SIP ₹10,000/month: paid ₹%s -> ₹%s (IRR %s) vs NIFTY ₹%s (IRR %s)" % (
            format(int(paid), ","), format(int(val), ","), pct(irr), format(int(nval), ","), pct(nirr)))
        if "live" in r:
            print("  live period from %s: CAGR %s vs NIFTY %s, worst drop %s" % (
                r["live"]["from"], pct(r["live"]["cagr"]), pct(r["live"]["nifty_cagr"]), pct(r["live"]["max_dd"])))
        return r

    print("\n=== Single indices, after fund costs ===")
    for k in data:
        result["series"][k] = evaluate(k, {k: 1.0})
    print("\n=== Blends, rebalanced yearly ===")
    for label, w in BLENDS.items():
        result["blends"][label] = evaluate(label, w)
    if out_json:
        with open(out_json, "w") as f:
            json.dump(result, f, indent=1, default=str)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", default="data/idx")
    ap.add_argument("--fetch", action="store_true", help="download index history first")
    ap.add_argument("--start-year", type=int, default=2005)
    ap.add_argument("--live-from", default="2021-04-01", help="start of the period when every fund existed")
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    if a.fetch:
        n = fetch(a.dir, a.start_year, dt.date.today())
        if n == 0:
            sys.exit("no index data downloaded")
    report(a.dir, dt.date.fromisoformat(a.live_from), a.json)


if __name__ == "__main__":
    main()
