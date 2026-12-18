"""Stocks in play: which stocks are unusually active today, from candles alone.

Opening-range breakouts are known to work, when they work at all, on
"stocks in play": the few names trading far more than usual in the first
minutes, often because of news. On an ordinary large cap on an ordinary day
the same breakout is close to a coin flip, and charges turn it into a loss
(see backtest/edge-2026-12-04.md). The idea and its numbers come from
Zarattini, Barbon and Aziz, "A Profitable Day Trading Strategy for the U.S.
Equity Market" (2024), which traded only the top 20 US stocks by opening
relative volume, with a stop at 10% of the 14-day ATR. It is a US result; the
nse-backtest edge report tests it on NSE data before anyone trusts it here.

All numbers use only bars that had closed by the time asked about:

    open_rvol   volume of today's first `bars` bars / the average volume of the
                same bars over the previous `n` sessions (2.0 = twice usual)
    gap_pct     today's open vs yesterday's close, in percent
    atr_daily   average true range of the previous `n` sessions, built from
                the intraday bars (no daily file needed)

Not financial advice. A stock in play moves more both ways.
"""

import bars as B

DEFAULTS = {"inplay_bars": 1, "inplay_lookback": 14, "inplay_min_rvol": 1.0, "inplay_top": 20}


def daily(days):
    """{date: session bars} -> [(date, open, high, low, close, volume)], oldest first."""
    out = []
    for d in sorted(days):
        s = days[d]
        if s:
            out.append((d, s[0]["o"], max(b["h"] for b in s), min(b["l"] for b in s), s[-1]["c"], sum(b["v"] for b in s)))
    return out


def atr_daily(days, date, n=14):
    """ATR(n) of the n full sessions before `date`, or None with fewer than n."""
    prior = [x for x in daily(days) if x[0] < date][-(n + 1):]
    if len(prior) < n + 1:
        return None
    trs = [max(h - l, abs(h - prior[i][4]), abs(l - prior[i][4])) for i, (_, _, h, l, _, _) in enumerate(prior[1:])]
    return sum(trs) / len(trs)


def open_rvol(days, date, bars=1, n=14):
    """Volume of the first `bars` bars today vs the same bars' average over the previous n sessions."""
    today = days.get(date) or []
    if len(today) < bars:
        return None
    prior = [d for d in sorted(days) if d < date][-n:]
    past = [sum(b["v"] for b in days[d][:bars]) for d in prior if len(days[d]) >= bars]
    if len(past) < max(5, n // 2):
        return None
    avg = sum(past) / len(past)
    return sum(b["v"] for b in today[:bars]) / avg if avg > 0 else None


def gap_pct(days, date):
    prior = [d for d in sorted(days) if d < date]
    today = days.get(date) or []
    if not prior or not today or not days[prior[-1]]:
        return None
    pc = days[prior[-1]][-1]["c"]
    return (today[0]["o"] / pc - 1) * 100 if pc else None


def stats(days, date, p=None):
    """In-play numbers for one stock on one date. `days` is B.sessions(...) of its candles."""
    p = dict(DEFAULTS, **(p or {}))
    k, n = int(p["inplay_bars"]), int(p["inplay_lookback"])
    rv = open_rvol(days, date, k, n)
    gp = gap_pct(days, date)
    at = atr_daily(days, date, n)
    first = (days.get(date) or [])[:k]
    direction = None
    if first:
        o, c = first[0]["o"], first[-1]["c"]
        direction = "up" if c > o else ("down" if c < o else "flat")
    return {"open_rvol": round(rv, 2) if rv is not None else None,
            "gap_pct": round(gp, 2) if gp is not None else None,
            "atr_daily": round(at, 2) if at is not None else None,
            "first_bars": direction}


def rank(rows, p=None):
    """{symbol: stats} -> the symbols in play, best first: open_rvol >= min, top N by open_rvol."""
    p = dict(DEFAULTS, **(p or {}))
    ok = [(s, r) for s, r in rows.items() if r.get("open_rvol") is not None and r["open_rvol"] >= float(p["inplay_min_rvol"])]
    ok.sort(key=lambda x: -x[1]["open_rvol"])
    return [s for s, _ in ok[:int(p["inplay_top"])]]


def of_bars(bars_, date, p=None):
    return stats(B.sessions(bars_), date, p)
