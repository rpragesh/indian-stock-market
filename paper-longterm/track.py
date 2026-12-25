#!/usr/bin/env python3
"""Long-term paper portfolio: buy at the start date's close (first run), then mark to market.

    python3 track.py --portfolio portfolio.json --state state.json

First run (no state file, or no entries yet): buys whole shares up to each
holding's target at the start-date close, with delivery charges, and writes
the state. Later runs price every holding at the latest close and print value,
P&L and the comparison with NIFTY 50 since the start. Paper only: it never
places orders. Not financial advice.
"""
import argparse
import datetime as dt
import json
import time
import urllib.parse
import urllib.request

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def closes(sym):
    t = sym if sym.startswith("^") else sym + ".NS"
    url = "https://query1.finance.yahoo.com/v8/finance/chart/%s?interval=1d&range=3mo" % urllib.parse.quote(t)
    for i in range(4):
        try:
            res = json.loads(urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30).read())
            break
        except Exception:
            if i == 3:
                raise
            time.sleep(2 * (i + 1))
    r = res["chart"]["result"][0]
    out = {}
    for ts, c in zip(r.get("timestamp") or [], r["indicators"]["quote"][0]["close"]):
        if c:
            out[dt.datetime.fromtimestamp(ts, IST).date().isoformat()] = round(c, 2)
    return out


def buy_charges(value):
    # Zerodha delivery buy: no brokerage; STT 0.1%, stamp 0.015%, exchange ~0.00297%, SEBI 0.0001%, GST 18% on fees
    stt, stamp, exch, sebi = 0.001 * value, 0.00015 * value, 0.0000297 * value, 0.000001 * value
    return round(stt + stamp + exch + sebi + 0.18 * (exch + sebi), 2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--portfolio", default="paper-longterm/portfolio.json")
    ap.add_argument("--state", default="paper-longterm/state.json")
    a = ap.parse_args()
    pf = json.load(open(a.portfolio))
    try:
        st = json.load(open(a.state))
    except FileNotFoundError:
        st = {"positions": []}
    start = pf["start"]
    nifty = closes("^NSEI")
    if not st["positions"]:
        cash = pf["capital"]
        for h in pf["holdings"]:
            c = closes(h["symbol"])
            day = max(d for d in c if d <= start)
            px = c[day]
            qty = int(h["target"] // px)
            cost = qty * px
            fee = buy_charges(cost)
            cash -= cost + fee
            st["positions"].append({"symbol": h["symbol"], "sleeve": h["sleeve"], "qty": qty, "entry": px,
                                    "entry_day": day, "charges": fee})
            time.sleep(0.3)
        st["cash"] = round(cash, 2)
        st["nifty_entry"] = nifty[max(d for d in nifty if d <= start)]
    total, rows = st["cash"], []
    for p in st["positions"]:
        c = closes(p["symbol"])
        last = max(c)
        v = p["qty"] * c[last]
        total += v
        rows.append((p, c[last], last, v))
        time.sleep(0.3)
    nlast = max(nifty)
    print("%-11s %-32s %4s %9s %9s %10s %8s" % ("symbol", "sleeve", "qty", "entry", "last", "value", "P&L%"))
    for p, px, last, v in rows:
        print("%-11s %-32s %4d %9.2f %9.2f %10.2f %+7.1f%%" % (p["symbol"], p["sleeve"], p["qty"], p["entry"], px, v,
                                                              100 * (px / p["entry"] - 1)))
    print("cash %.2f | total %.2f | P&L %+.2f (%+.2f%%) | NIFTY 50 %+.2f%% since %s (as of %s)" % (
        st["cash"], total, total - pf["capital"], 100 * (total / pf["capital"] - 1),
        100 * (nifty[nlast] / st["nifty_entry"] - 1), start, nlast))
    st["last_mark"] = {"date": nlast, "total": round(total, 2), "nifty": nifty[nlast]}
    json.dump(st, open(a.state, "w"), indent=1)
    print("STATE_JSON " + json.dumps(st, separators=(",", ":")))


if __name__ == "__main__":
    main()
