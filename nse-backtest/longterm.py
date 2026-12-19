#!/usr/bin/env python3
"""nse-backtest longterm: does a long-term, multi-strategy index blend beat NIFTY 50?

Tests the "four sleeves" plan (core index, quality, value, momentum and
low-volatility factor indices) on NSE's own index history. Index history is
built from each index's real past members, so this test avoids the
survivorship bias that flattered the single-stock momentum test.

    python3 longterm.py --fetch --dir data/idx            # download total-return index history (niftyindices.com)
    python3 longterm.py --dir data/idx --json out.json    # run the report

What it reports, after fund costs (expense ratio taken off every day):
- each index alone and each blend: CAGR, worst drop, longest time under water;
- every rolling 3-, 5- and 7-year window (one start a month): how often the
  blend beat NIFTY 50, its median and worst CAGR;
- a ₹10,000 monthly SIP: what it grew to, and its internal rate of return;
- a "live only" split from --live-from, because factor indices launched
  between 2014 and 2020 and their earlier history is back-calculated.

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
import urllib.request

# file name -> (niftyindices name, yearly fund cost used, approx. launch year)
INDICES = {
    "NIFTY50": ("NIFTY 50", 0.0020, 1996),
    "NEXT50": ("NIFTY NEXT 50", 0.0030, 1997),
    "MIDCAP150": ("NIFTY MIDCAP 150", 0.0030, 2016),
    "QUALITY30": ("NIFTY200 QUALITY 30", 0.0045, 2016),
    "VALUE20": ("NIFTY50 VALUE 20", 0.0040, 2017),
    "MOMENTUM30": ("NIFTY200 MOMENTUM 30", 0.0045, 2020),
    "LOWVOL30": ("NIFTY ALPHA LOW-VOLATILITY 30", 0.0045, 2017),
    "EQUAL100": ("NIFTY100 EQUAL WEIGHT", 0.0040, 2017),
}

# Blends to test. Weights sum to 1. The plan's stock sleeves are stood in for
# by indices: quality compounders -> Quality 30, growth at a reasonable price
# -> Value 20 + Midcap 150 (a rough proxy; real GARP picks can't be back-tested
# without point-in-time fundamentals).
BLENDS = {
    "plan: 4 sleeves": {"NIFTY50": 0.25, "NEXT50": 0.15, "QUALITY30": 0.25, "VALUE20": 0.10,
                        "MIDCAP150": 0.10, "MOMENTUM30": 0.075, "LOWVOL30": 0.075},
    "factor mix (Q+V+M+LV)": {"QUALITY30": 0.25, "VALUE20": 0.25, "MOMENTUM30": 0.25, "LOWVOL30": 0.25},
    "core + quality + low-vol": {"NIFTY50": 0.4, "QUALITY30": 0.3, "LOWVOL30": 0.3},
    "NIFTY 50 + Next 50 (70/30)": {"NIFTY50": 0.7, "NEXT50": 0.3},
}

BASE = "https://www.niftyindices.com"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"


# ---------------------------------------------------------------- fetching

def opener():
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    op.addheaders = [("User-Agent", UA), ("Accept-Language", "en-US,en;q=0.9")]
    try:
        op.open(BASE + "/reports/historical-data", timeout=30).read()
    except Exception as e:  # cookies are nice to have, not required
        print("warm-up failed: %s" % e, file=sys.stderr)
    return op


def post(op, path, cinfo, tries=4):
    body = json.dumps({"cinfo": json.dumps(cinfo).replace('"', "'")}).encode()
    for i in range(tries):
        try:
            req = urllib.request.Request(BASE + path, data=body, method="POST", headers={
                "Content-Type": "application/json; charset=UTF-8", "Accept": "application/json, text/javascript, */*",
                "X-Requested-With": "XMLHttpRequest", "Origin": BASE, "Referer": BASE + "/reports/historical-data"})
            with op.open(req, timeout=60) as r:
                raw = r.read().decode("utf-8", "replace")
            d = json.loads(raw).get("d", "[]")
            return json.loads(d) if isinstance(d, str) else d
        except Exception as e:
            if i == tries - 1:
                raise
            print("  retry %s (%s)" % (path, e), file=sys.stderr)
            time.sleep(3 * (i + 1))


def parse_date(s):
    s = s.strip()
    for f in ("%d %b %Y", "%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d", "%d %B %Y"):
        try:
            return dt.datetime.strptime(s, f).date()
        except ValueError:
            pass
    raise ValueError("date? %r" % s)


def rows_to_series(rows, want):
    """Pull (date, value) pairs out of niftyindices rows whatever the key names are."""
    out = {}
    for r in rows:
        dkey = next((k for k in r if "date" in k.lower()), None)
        vkey = next((k for k in r if want in k.lower().replace(" ", "")), None)
        if not dkey or not vkey:
            continue
        try:
            v = float(str(r[vkey]).replace(",", ""))
            out[parse_date(str(r[dkey]))] = v
        except ValueError:
            continue
    return out


def fetch(dirpath, start_year, end):
    os.makedirs(dirpath, exist_ok=True)
    op = opener()
    ok = 0
    for fname, (name, _, _) in INDICES.items():
        series, kind = {}, "TRI"
        for y in range(start_year, end.year + 1):
            a, b = dt.date(y, 1, 1), min(dt.date(y, 12, 31), end)
            info = {"name": name, "startDate": a.strftime("%d-%b-%Y"), "endDate": b.strftime("%d-%b-%Y"),
                    "indexName": name}
            try:
                rows = post(op, "/Backpage.aspx/getTotalReturnIndexString", info)
            except Exception as e:
                print("  %s %d TRI failed: %s" % (fname, y, e), file=sys.stderr)
                rows = []
            if rows and not series:
                print("  %s first row keys: %s" % (fname, list(rows[0].keys())))
            series.update(rows_to_series(rows, "totalreturn") or rows_to_series(rows, "tri"))
            time.sleep(0.4)
        if len(series) < 250:  # no total-return history: fall back to the price index
            kind = "PRICE"
            for y in range(start_year, end.year + 1):
                a, b = dt.date(y, 1, 1), min(dt.date(y, 12, 31), end)
                info = {"name": name, "startDate": a.strftime("%d-%b-%Y"), "endDate": b.strftime("%d-%b-%Y")}
                try:
                    rows = post(op, "/Backpage.aspx/getHistoricaldatatabletoString", info)
                except Exception as e:
                    print("  %s %d price failed: %s" % (fname, y, e), file=sys.stderr)
                    rows = []
                series.update(rows_to_series(rows, "close"))
                time.sleep(0.4)
        if not series:
            print("%-11s NO DATA" % fname)
            continue
        ok += 1
        days = sorted(series)
        with open(os.path.join(dirpath, fname + ".csv"), "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["date", "value", "kind"])
            for d in days:
                w.writerow([d.isoformat(), series[d], kind])
        print("%-11s %s %5d days %s to %s" % (fname, kind, len(days), days[0], days[-1]))
    return ok


# ---------------------------------------------------------------- analysis

def load(dirpath):
    data, kinds = {}, {}
    for fname in INDICES:
        p = os.path.join(dirpath, fname + ".csv")
        if not os.path.exists(p):
            continue
        with open(p) as f:
            rows = list(csv.DictReader(f))
        data[fname] = {dt.date.fromisoformat(r["date"]): float(r["value"]) for r in rows if float(r["value"]) > 0}
        kinds[fname] = rows[0]["kind"] if rows else "?"
    return data, kinds


def daily_returns(series, cost):
    """Daily returns after a yearly fund cost spread over trading days."""
    days = sorted(series)
    drag = cost / 248.0
    return {days[i]: series[days[i]] / series[days[i - 1]] - 1 - drag for i in range(1, len(days))}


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
    data, kinds = load(dirpath)
    if "NIFTY50" not in data:
        sys.exit("NIFTY50.csv missing: run --fetch first")
    rets = {k: daily_returns(v, INDICES[k][1]) for k, v in data.items()}
    result = {"kinds": kinds, "series": {}, "blends": {}}

    print("Data (TRI = total return incl. dividends; PRICE = no dividends):")
    for k, v in data.items():
        ds = sorted(v)
        print("  %-11s %-5s %s to %s  launched ~%d" % (k, kinds[k], ds[0], ds[-1], INDICES[k][2]))

    def evaluate(label, weights):
        if any(k not in rets for k in weights):
            print("\n%s: skipped (missing %s)" % (label, [k for k in weights if k not in rets]))
            return None
        common = sorted(set.intersection(*[set(rets[k]) for k in list(weights) + ["NIFTY50"]]))
        if len(common) < 500:
            return None
        cur = blend_curve(rets, weights, common)
        ben = blend_curve(rets, {"NIFTY50": 1.0}, common)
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
        print("\n%s  (%s to %s, %.1f years)" % (label, r["from"], r["to"], yrs))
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
    ap.add_argument("--live-from", default="2021-01-01", help="start of the period when every index was live")
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    if a.fetch:
        n = fetch(a.dir, a.start_year, dt.date.today())
        if n == 0:
            sys.exit("no index data downloaded")
    report(a.dir, dt.date.fromisoformat(a.live_from), a.json)


if __name__ == "__main__":
    main()
