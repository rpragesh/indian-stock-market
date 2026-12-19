#!/usr/bin/env python3
"""nse-backtest quality_screen: long-term stock screens in the Buffett and Jhunjhunwala styles.

Downloads up to four years of annual results for every NIFTY 500 stock from
Yahoo's fundamentals feed and the price from Yahoo's chart feed, then runs two
screens:

  quality   Buffett after Munger: high return on equity every year, little
            debt, steady growth, profits that turn into cash, a sane price.
  garp      Jhunjhunwala-style growth at a reasonable price: fast profit and
            sales growth, decent return on equity, PEG at most 1.5.

Banks, NBFCs and insurers are judged on return on equity and growth only:
debt and operating cash flow mean something different for a lender.

    python3 quality_screen.py --out screen.json            # NIFTY 500
    python3 quality_screen.py --symbols TITAN,INFY --out s.json

Free data has gaps: only about four annual reports, no promoter pledge data,
no ten-year valuation history. Treat the result as a shortlist to check by
hand (pledge, ASM/GSM lists, governance), not as picks. Analysis only: it never
places orders. Not financial advice.
"""

import argparse
import csv
import datetime as dt
import io
import json
import sys
import time
import urllib.parse
import urllib.request

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}
LIST_URL = "https://niftyindices.com/IndexConstituent/ind_nifty500list.csv"
TYPES = ["annualNetIncome", "annualOperatingRevenue", "annualTotalRevenue", "annualStockholdersEquity",
         "annualOperatingCashFlow", "annualTotalDebt", "annualOrdinarySharesNumber", "annualShareIssued"]
FIN_WORDS = ("financial", "bank", "insurance", "nbfc")

QUALITY = {"roe_min": 0.15, "debt_eq_max": 0.5, "growth_min": 0.10, "cash_conv_min": 0.8, "pe_max": 60}
GARP = {"profit_growth_min": 0.20, "sales_growth_min": 0.12, "roe_min": 0.12, "peg_max": 1.5, "debt_eq_max": 1.0}


def get(url, tries=4):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return r.read()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(2 * (i + 1))


def universe():
    text = get(LIST_URL).decode("utf-8", "replace")
    return [(r["Symbol"].strip(), r.get("Industry", "").strip(), r.get("Company Name", "").strip())
            for r in csv.DictReader(io.StringIO(text)) if r.get("Symbol")]


def annuals(sym):
    p2 = int(time.time())
    p1 = p2 - 6 * 366 * 86400
    url = ("https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/%s.NS"
           "?type=%s&period1=%d&period2=%d" % (urllib.parse.quote(sym), ",".join(TYPES), p1, p2))
    res = json.loads(get(url))["timeseries"]["result"]
    out = {}
    for block in res:
        t = block.get("meta", {}).get("type", [None])[0]
        rows = [x for x in block.get(t) or [] if x and x.get("reportedValue")]
        out[t] = {x["asOfDate"]: x["reportedValue"]["raw"] for x in rows}
    return out


def price(sym):
    d = json.loads(get("https://query1.finance.yahoo.com/v8/finance/chart/%s.NS?interval=1d&range=5d"
                       % urllib.parse.quote(sym)))["chart"]["result"][0]
    return d["meta"]["regularMarketPrice"]


def cagr(series):
    ys = sorted(series)
    if len(ys) < 3:
        return None
    a, b = series[ys[0]], series[ys[-1]]
    n = (dt.date.fromisoformat(ys[-1]) - dt.date.fromisoformat(ys[0])).days / 365.25
    if a <= 0 or b <= 0 or n <= 0:
        return None
    return (b / a) ** (1 / n) - 1


def metrics(sym, industry):
    a = annuals(sym)
    ni, eq = a.get("annualNetIncome", {}), a.get("annualStockholdersEquity", {})
    rev = a.get("annualOperatingRevenue") or a.get("annualTotalRevenue") or {}
    cfo, debt = a.get("annualOperatingCashFlow", {}), a.get("annualTotalDebt", {})
    shares = a.get("annualOrdinarySharesNumber") or a.get("annualShareIssued") or {}
    years = sorted(set(ni) & set(eq))
    if len(years) < 3:
        return None
    roes = [ni[y] / eq[y] for y in years if eq[y] > 0]
    last = years[-1]
    px = price(sym)
    sh = shares.get(last) or (shares[max(shares)] if shares else None)
    pe = px * sh / ni[last] if sh and ni[last] > 0 else None  # price over the last full year's profit per share
    pg = cagr({y: ni[y] for y in years})
    m = {
        "symbol": sym, "industry": industry, "years": len(years), "last_fy": last, "price": round(px, 2),
        "roe_min": min(roes) if roes else None, "roe_avg": sum(roes) / len(roes) if roes else None,
        "sales_growth": cagr(rev), "profit_growth": pg, "pe": pe,
        "peg": pe / (100 * pg) if pe and pg and pg > 0 else None,
        "debt_eq": debt.get(last, 0) / eq[last] if eq.get(last, 0) > 0 else None,
        "cash_conv": (sum(cfo[y] for y in years if y in cfo) / sum(ni[y] for y in years if y in cfo)
                      if any(y in cfo for y in years) and sum(ni[y] for y in years if y in cfo) > 0 else None),
        "financial": any(w in industry.lower() for w in FIN_WORDS),
    }
    return m


def ok(v, test):
    return v is not None and test(v)


def screen(m):
    f = m["financial"]
    q = (ok(m["roe_min"], lambda x: x >= QUALITY["roe_min"])
         and (ok(m["sales_growth"], lambda x: x >= QUALITY["growth_min"]) or (f and m["sales_growth"] is None))
         and ok(m["profit_growth"], lambda x: x >= QUALITY["growth_min"])
         and ok(m["pe"], lambda x: x <= QUALITY["pe_max"])
         and (f or (ok(m["debt_eq"], lambda x: x <= QUALITY["debt_eq_max"])
                    and ok(m["cash_conv"], lambda x: x >= QUALITY["cash_conv_min"]))))
    g = (ok(m["profit_growth"], lambda x: x >= GARP["profit_growth_min"])
         and (ok(m["sales_growth"], lambda x: x >= GARP["sales_growth_min"]) or (f and m["sales_growth"] is None))
         and ok(m["roe_avg"], lambda x: x >= GARP["roe_min"])
         and ok(m["peg"], lambda x: x <= GARP["peg_max"])
         and (f or ok(m["debt_eq"], lambda x: x <= GARP["debt_eq_max"])))
    return q, g


def score_quality(m):
    # higher return on equity and growth, lower price: a simple sum of ranks would need the whole list; use a blend
    return m["roe_avg"] + 0.5 * m["profit_growth"] + 2.0 / m["pe"]


def score_garp(m):
    return m["profit_growth"] / max(m["peg"], 0.2)


def pct(x):
    return "   n/a" if x is None else "%+5.0f%%" % (100 * x)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", help="comma-separated NSE symbols instead of NIFTY 500")
    ap.add_argument("--out", default="screen.json")
    a = ap.parse_args(argv)
    if a.symbols:
        names = [(s.strip().upper(), "", "") for s in a.symbols.split(",") if s.strip()]
    else:
        names = universe()
    print("universe: %d stocks" % len(names))
    rows, fails = [], 0
    for i, (sym, ind, name) in enumerate(names):
        try:
            m = metrics(sym, ind)
        except Exception as e:
            fails += 1
            print("  %s: %s" % (sym, str(e)[:80]), file=sys.stderr)
            continue
        if m:
            m["name"] = name
            m["quality"], m["garp"] = screen(m)
            rows.append(m)
        time.sleep(0.25)
        if i % 100 == 99:
            print("  %d done" % (i + 1))
    print("with 3+ years of results: %d (failed %d)" % (len(rows), fails))
    for k in ("roe_min", "sales_growth", "profit_growth", "pe", "peg", "debt_eq", "cash_conv"):
        print("  missing %-13s %d" % (k, sum(m[k] is None for m in rows)))
    for m in rows[:3]:
        print("  sample", json.dumps({k: v for k, v in m.items()}, default=str)[:400])
    q = sorted([m for m in rows if m["quality"]], key=score_quality, reverse=True)
    g = sorted([m for m in rows if m["garp"]], key=score_garp, reverse=True)
    for title, lst in (("QUALITY", q), ("GARP", g)):
        print("\n=== %s: %d pass ===" % (title, len(lst)))
        print("%-12s %-32s %6s %6s %6s %6s %6s %5s %5s %8s" % ("symbol", "industry", "ROEmin", "ROEavg", "sales",
                                                               "profit", "PE", "PEG", "D/E", "price"))
        for m in lst[:40]:
            print("%-12s %-32s %6s %6s %6s %6s %6.1f %5s %5s %8.1f" % (
                m["symbol"], m["industry"][:32], pct(m["roe_min"]), pct(m["roe_avg"]), pct(m["sales_growth"]),
                pct(m["profit_growth"]), m["pe"] or 0, "%.2f" % m["peg"] if m["peg"] else "n/a",
                "%.2f" % m["debt_eq"] if m["debt_eq"] is not None else "n/a", m["price"]))
    keep = ("symbol", "name", "industry", "price", "roe_min", "roe_avg", "sales_growth", "profit_growth", "pe", "peg",
            "debt_eq", "cash_conv", "financial", "last_fy", "years", "quality", "garp")
    short = [{k: (round(m[k], 4) if isinstance(m[k], float) else m[k]) for k in keep} for m in q + g]
    print("\nPASSING_JSON " + json.dumps(short, separators=(",", ":")))  # one line, readable from the run log
    with open(a.out, "w") as f:
        json.dump({"date": dt.date.today().isoformat(), "quality_rules": QUALITY, "garp_rules": GARP,
                   "rows": rows}, f, indent=1)


if __name__ == "__main__":
    main()
