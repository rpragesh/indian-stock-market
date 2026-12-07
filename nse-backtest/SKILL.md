---
name: nse-backtest
description: >-
  Tests whether an intraday setup really makes money after costs, on months
  of history instead of a few days. Downloads NSE candles with a plain script
  (no chat tokens), replays every setup bar by bar with slippage, any broker's
  charges, an optional NIFTY market filter and a charges-to-risk cap, and
  reports expectancy in R, profit factor, drawdown and a PASS/FAIL verdict on
  an untouched test period. Never places orders. Use when the user says
  "does this setup work", "backtest on a year of data", "edge report",
  "walk-forward", or before adding a setup to live paper trading.
argument-hint: "[--dir data/5m] [--broker zerodha]"
---

# nse-backtest

Proves or kills a setup before it is traded, even on paper.

`${CLAUDE_SKILL_DIR}` below is this skill's folder.

## 1. Get the data (on your own computer)

```bash
python3 "${CLAUDE_SKILL_DIR}/fetch.py" --out data/5m  --interval 5m  --range 60d    # free, last 60 days
python3 "${CLAUDE_SKILL_DIR}/fetch.py" --out data/60m --interval 60m --range 730d   # free, about 2 years
```

NIFTY 100 by default, plus NIFTY and India VIX. Free 5-minute history stops
at 60 days; a year of 5-minute bars needs a paid source such as Kite Connect.
Today's index list is used for past dates (a small survivorship bias).

## 2. Run the edge report

```bash
python3 "${CLAUDE_SKILL_DIR}/edge.py" --dir data/5m --config nse/config.json --broker zerodha
python3 "${CLAUDE_SKILL_DIR}/edge.py" --dir data/5m --setups orb --rr 1.5,2,3 --filter none,nifty --max-cost-share 0,0.15 --json report.json
```

- Design period: the first two thirds of the dates. Test period: the rest, untouched.
- PASS needs, in the test period alone: 150+ trades, expectancy of at least +0.15R after charges, profit factor of at least 1.2, and a positive design period.
- Fills: entry and every stop or flat exit are 0.05% worse (`--slip-pct`); a bar that opens through the stop fills at its open; targets fill at the limit.
- `--filter nifty`: longs only when NIFTY is above its open and yesterday's close at the trigger, in a 20-day uptrend.
- `--max-cost-share 0.15`: skip a trade whose round-trip charges exceed 15% of its rupee risk.
- Each signal is judged on its own (no daily cap). Short setups are what-ifs; Phase 1 does not short.

## 3. Swing setups on daily bars

```bash
python3 "${CLAUDE_SKILL_DIR}/fetch.py" --out data/1d --interval 1d --range 5y
python3 "${CLAUDE_SKILL_DIR}/swing.py" --dir data/1d --broker zerodha --rr 2 --hold 10
```

Pullback to the 20-day average in an uptrend, 55-day breakout on volume, and a
2-day RSI dip above the 200-day average. Delivery charges, 0.1% slippage, a
2 ATR stop, a time exit, and the same PASS bar as the edge report.

## 4. A momentum portfolio

```bash
python3 "${CLAUDE_SKILL_DIR}/momentum.py" --dir data/1d --top 10 --lookback 12 --capital 50000
```

Holds the top 10 (or `--top`) stocks by 12-1 month return, rebalanced monthly
at the next open, with real delivery charges on each position's size. It is
compared with NIFTY and with all the stocks held equally, which is the
survivorship check. `--filter nifty` goes to cash when NIFTY is below its
200-day average.

A backtest describes the past, not the future. Change rules between test
runs, never to fit the test period. Not financial advice.
