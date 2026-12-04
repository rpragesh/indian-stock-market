---
name: nse-trap
description: >-
  Trap trading on NSE stocks: finds bull traps and bear traps, breakouts of
  a level everyone watches (the opening-range high or low, yesterday's high
  or low) that fail and close back inside within a few 5-minute bars. A bear
  trap (failed breakdown) is a long and flows through the whole pack:
  scanner, entry, exit, budget, risk, time machine, ticket. A bull trap
  (failed breakout) is bearish: a put (PE) idea through nse-options, since
  Phase 1 never shorts cash. Also backtests both traps on every saved
  session with Indian charges, to compare with the other setups. Never
  places orders. Not financial advice. Use when the user says "trap
  trading", "bull trap", "bear trap", "failed breakout", "fakeout", "stop
  hunt", "false breakdown", or "backtest the traps".
argument-hint: "[scan|backtest] [--at HH:MM] [--target 3R]"
---

# nse-trap

## What trap trading is

A **trap** is a breakout that fails. Many traders put buy orders just over a
level everyone can see (the first 15 minutes' high, yesterday's high) and
stops just under the obvious lows. When price pushes through the level, they
pile in; if it then closes back inside, they are trapped on the wrong side.
Their stop-losses and exits feed a move the other way. A trap trader waits
for that failure and trades the reversal, with the stop just past the
extreme of the failed break.

| trap | what happens | trade | stop |
| --- | --- | --- | --- |
| **bear trap** (failed breakdown) | a 5-minute close **under** the opening-range low or yesterday's low, then a close back **above** it within 3 bars | long (buy) | a tick under the lowest low since the break (`trap-low`) |
| **bull trap** (failed breakout) | a close **over** the opening-range high or yesterday's high, then a close back **under** it within 3 bars | bearish: a put (PE), or a short if you ever allow one | a tick over the highest high since the break (`trap-high`) |

Rules the detector uses (in `nse-setup/setups.py`, tunable under `"setups"`
in `nse/config.json`):

- Only closed bars count, and only breaks after the opening range (09:30 on
  15 minutes). A gap that opens past the level is not a break.
- The reclaim must come within `trap_max_bars` (3) bars. Longer, and the
  break **held**: the setup has **failed**.
- If price runs more than `trap_max_depth_pct` (1%) past the level, it was a
  real move, not a trap: **failed**.
- A trap that fired more than 3 bars ago is **stale**: don't chase it.
- Volume: a break on light volume (under 1.5x the average bar) makes a trap
  more believable; the scan says light or heavy, and ranks light first.
- `trap_min_stop_pct` (0 by default) can widen a too-tight stop to at
  least that % from the entry. Trap stops are often very close, and with a
  small account the charges can eat most of a tight-stop trade; nse-risk
  then BLOCKs it, which is correct.

Target: the same R rule as every setup (2R by default; the paper run uses
3R), out by the flat-by time before square-off.

`${CLAUDE_SKILL_DIR}` below is this skill's folder. It uses `nse-setup`'s
tools and `nse-scanner` next to it.

```bash
python3 "${CLAUDE_SKILL_DIR}/trap.py" scan                          # both traps, bars closed by now (IST)
python3 "${CLAUDE_SKILL_DIR}/trap.py" scan --date 2026-11-30 --at 12:00
python3 "${CLAUDE_SKILL_DIR}/trap.py" backtest --target 3R          # every saved session, after charges
python3 "${CLAUDE_SKILL_DIR}/trap.py" backtest --setups bear_trap,bull_trap,orb,orb_down --target 3R
```

## Steps

1. Get candles as nse-scanner does: today's and the previous session's
   5-minute candles for the shortlist, saved to `nse/candles/SYMBOL.csv`.
   Yesterday's bars give yesterday's high and low; without them only the
   opening-range traps are checked.
2. Run `trap.py scan`. Show triggered traps first, then forming ones, with
   the level, whether the break was on light or heavy volume, the entry
   and the stop.
3. A **bear trap** is a normal long from here: `nse-scanner` and
   `nse-brief` already list it as `bear_trap`, `nse-entry --setup bear_trap`
   watches a forming one, and the scan prints the `nse-exit` command. Then
   nse-budget, nse-risk, nse-timemachine and nse-ticket as usual.
4. A **bull trap** on an index or F&O stock goes to `nse-options` as a put
   (PE) idea; `nse-brief` picks it up when option data is saved. Cash
   shorting is off (`allow_short: false`) in Phase 1, so for other stocks it
   is a level to note, not a trade.
5. To judge the setup, run `trap.py backtest` on the saved sessions and
   compare it with the breakout setups. Say plainly how few sessions it
   covers.

## Read this before trusting a trap

- A trap trade is a bet that a move fails. Many breaks that look like traps
  turn into real moves a few bars later; the stop is what protects you.
- The backtest uses the first trigger per stock per day, fills at the
  trigger bar's close, counts a bar touching both stop and target as the
  stop, sizes to your per-trade loss after charges, and skips what nse-exit
  or nse-risk would refuse. It ignores slippage and does not model liquidity.
- Paper first, and your explicit yes before anything else. This skill will
  never place, modify or cancel an order; you place every order yourself.

Not financial advice. Most intraday traders lose money.
