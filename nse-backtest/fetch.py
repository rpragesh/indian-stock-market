#!/usr/bin/env python3
"""nse-backtest fetch: download NSE candle history to CSV with a plain script.

Candles come straight from a data source into files, never through the chat,
so a year of history costs no tokens. Run it on your own computer: cloud
sandboxes often can't reach these hosts.

    python3 fetch.py --out data/5m  --interval 5m  --range 60d          # free (Yahoo): 5-min bars, last 60 days
    python3 fetch.py --out data/60m --interval 60m --range 730d         # free (Yahoo): 1-hour bars, about 2 years
    python3 fetch.py --out data/1d  --interval 1d  --range 5y           # free (Yahoo): daily bars
    python3 fetch.py --universe nifty100 ...                            # NIFTY 100 from niftyindices.com (default)
    python3 fetch.py --universe nifty500 ...                            # or nifty200 / nifty500, for "stocks in play" tests
    python3 fetch.py --symbols INFY,SBIN,HDFCBANK ...                    # or your own list

NIFTY 50 itself is saved as NIFTY.csv. Files use the pack's candle format
(time,open,high,low,close,volume in IST, oldest first), so nse-trap,
nse-orderblock and edge.py read them as they are.

Yahoo caps history by interval: 1m 7 days, 5m/15m 60 days, 60m 730 days.
Longer 5-minute history needs a paid source such as Kite Connect.

Today's index list is used for every past date, which flatters results a
little (survivorship bias): stocks that fell out of the index are missing.
Not financial advice.
"""

import argparse
import csv
import datetime as dt
import io
import json
import os
import sys
import time
import urllib.request

UA = {"User-Agent": "Mozilla/5.0 (compatible; nse-backtest/1.0)"}
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
INDEX_LIST_URL = "https://niftyindices.com/IndexConstituent/ind_%slist.csv"
INDEX_LISTS = {"nifty100": 90, "nifty200": 180, "nifty500": 450}  # list name -> fewest rows we accept
FALLBACK = ["ADANIGREEN", "AXISBANK", "BHARTIARTL", "ETERNAL", "HAL", "HDFCBANK", "ICICIBANK", "INFY", "LT",
            "MOTHERSON", "NTPC", "POWERGRID", "RELIANCE", "SBIN", "TATACONSUM", "TATASTEEL", "TECHM"]
INDEX = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK", "INDIAVIX": "^INDIAVIX"}


def get(url, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except Exception:  # network hiccup or rate limit: back off and retry
            if i == tries - 1:
                raise
            time.sleep(2 * (i + 1))


def universe(name):
    if name in INDEX_LISTS:
        try:
            text = get(INDEX_LIST_URL % name).decode("utf-8", "replace")
            syms = [row["Symbol"].strip() for row in csv.DictReader(io.StringIO(text)) if row.get("Symbol")]
            if len(syms) >= INDEX_LISTS[name]:
                return syms
        except Exception as e:
            print("%s list unavailable (%s); using the 17-stock paper list" % (name, e), file=sys.stderr)
    return list(FALLBACK)


def yahoo(symbol, interval, rng):
    ticker = INDEX.get(symbol, symbol + ".NS")
    url = "https://query1.finance.yahoo.com/v8/finance/chart/%s?interval=%s&range=%s" % (
        urllib.request.quote(ticker), interval, rng)
    data = json.loads(get(url))
    res = (data.get("chart") or {}).get("result") or []
    if not res:
        raise ValueError((data.get("chart") or {}).get("error") or "no data")
    res = res[0]
    ts = res.get("timestamp") or []
    q = res["indicators"]["quote"][0]
    rows = []
    for i, t in enumerate(ts):
        o, h, l, c, v = (q[k][i] for k in ("open", "high", "low", "close", "volume"))
        if None in (o, h, l, c):
            continue  # a gap in the feed: leave it out, never fill it
        when = dt.datetime.fromtimestamp(t, IST)
        stamp = when.strftime("%Y-%m-%d") if interval in ("1d", "1wk") else when.strftime("%Y-%m-%d %H:%M")
        if interval not in ("1d", "1wk") and not ("09:15" <= stamp[11:] <= "15:29"):
            continue
        rows.append((stamp, round(o, 2), round(h, 2), round(l, 2), round(c, 2), int(v or 0)))
    return rows


def write(path, rows):
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time", "open", "high", "low", "close", "volume"])
        w.writerows(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, help="folder for SYMBOL.csv files")
    ap.add_argument("--interval", default="5m", help="5m, 15m, 60m or 1d")
    ap.add_argument("--range", default="60d", help="60d, 730d, 1y, 5y ...")
    ap.add_argument("--universe", default="nifty100", help="nifty100, nifty200, nifty500, or paper (the 17 stocks)")
    ap.add_argument("--symbols", help="comma-separated NSE symbols; overrides --universe")
    ap.add_argument("--no-index", action="store_true", help="skip NIFTY and India VIX")
    ap.add_argument("--pause", type=float, default=0.4, help="seconds between requests")
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    syms = [s.strip().upper() for s in a.symbols.split(",")] if a.symbols else universe(a.universe)
    if not a.no_index:
        syms = ["NIFTY", "INDIAVIX"] + [s for s in syms if s not in ("NIFTY", "INDIAVIX")]
    ok, bad = 0, []
    for s in syms:
        try:
            rows = yahoo(s, a.interval, a.range)
            if not rows:
                raise ValueError("empty")
            write(os.path.join(a.out, s + ".csv"), rows)
            ok += 1
            print("%-12s %6d bars  %s to %s" % (s, len(rows), rows[0][0], rows[-1][0]))
        except Exception as e:
            bad.append(s)
            print("%-12s failed: %s" % (s, e), file=sys.stderr)
        time.sleep(a.pause)
    print("saved %d of %d to %s%s" % (ok, len(syms), a.out, (" (failed: %s)" % ", ".join(bad)) if bad else ""))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
