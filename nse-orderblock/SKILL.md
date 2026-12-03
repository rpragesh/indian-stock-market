---
name: nse-orderblock
description: >-
  Order blocks, liquidity levels and an up/down read for NSE stocks, as a
  strategy with entry and exit rules that you can backtest on saved
  candles with every charge included. Finds the last down bar before a
  strong move up that broke structure (and the bearish mirror), waits for
  price to come back to it, and plans the trade with a stop past the block
  and a target at the next liquidity level (yesterday's high or low, the
  opening range, swing highs and lows). Reads each stock's and NIFTY's
  bias from the latest structure break, VWAP and liquidity sweeps. Never
  places orders. Use when the user says "order blocks", "liquidity zones",
  "smart money", "is the market going up or down", "market bias",
  "liquidity sweep", or "backtest order blocks".
argument-hint: "[scan|bias|backtest|backtest-bias] [--date YYYY-MM-DD] [--at HH:MM]"
---

# nse-orderblock

Our own order-block and liquidity strategy, written as rules that can be
tested. Nobody can see where big orders sit from 5-minute candles, so
treat a block as a price zone worth watching, not proof of institutional
buying. The backtest is what says whether it matters.

`${CLAUDE_SKILL_DIR}` below is this skill's folder. It uses `nse-setup`'s
tools next to it, and reads candles saved by nse-scanner (see that
skill for fetching them). Save `NIFTY.csv` (the Nifty 50 index, 5-minute)
alongside the stocks to get the market's bias.

```bash
python3 "${CLAUDE_SKILL_DIR}/orderblock.py" scan                    # blocks, bias, liquidity for each saved stock
python3 "${CLAUDE_SKILL_DIR}/orderblock.py" bias --at 11:00         # up / down / neutral, stock by stock and NIFTY
python3 "${CLAUDE_SKILL_DIR}/orderblock.py" backtest --target liq   # the strategy on every saved session
python3 "${CLAUDE_SKILL_DIR}/orderblock.py" backtest --target 3R --trades long/bias
python3 "${CLAUDE_SKILL_DIR}/orderblock.py" backtest-bias           # how often the up/down call was right
```

## The rules

| part | rule |
| --- | --- |
| order block (bullish) | the last down bar before an up bar, where within 3 bars a close clears the block's high by 1.5x ATR(14) and the high of the 6 bars before it (a break of structure), with the biggest bar at 1.2x average volume or more |
| order block (bearish) | the mirror image: the last up bar before a fall that breaks the recent low |
| liquidity | yesterday's high and low, the opening range (09:15 to 09:30), and today's swing highs and lows |
| sweep | a bar that pokes through one of those levels and closes back inside |
| bias | three votes: the latest structure break, price vs VWAP, and a sweep in the last hour. More votes up than down is "up". Two or more agreeing with none against is "strong". |
| entry | price comes back into the block and a bar closes back out of it in the block's direction (above a bullish block, with an up bar). Taken only when the stock's bias agrees and NIFTY's does not disagree. No entries before 09:30 or after 14:45. |
| stop | one tick past the block's far side, or past the retest's extreme if it went deeper |
| target | `liq`: the nearest liquidity level that pays at least `min_reward_risk` after charges, a tick short of it. Or a multiple of the risk (`2R`, `3R`). |
| exit | stop, target, or flat before the broker's square-off (`exit_buffer_minutes` before it) |
| size | nse-budget's rule: the smaller of `max_loss_per_trade_inr` after charges and `max_position_pct` of capital |
| risk | nse-risk's rule: blocked under `min_reward_risk` after charges, or a stop under 0.1% away |

A block that is not retested within 36 bars expires; one that closes
through its far side has failed. Tune the block under `"setups"` in
`nse/config.json` (`ob_impulse_bars`, `ob_impulse_atr`, `ob_swing_bars`,
`ob_volume_mult`, `ob_max_bars`, `ob_need_sweep`).

The bullish block is also a scanner setup (`ob`), so nse-scanner,
nse-entry and nse-timemachine read it the same way. The bearish one
(`ob_down`) is a put (PE) idea in nse-options; Phase 1 does not short
cash.

## Steps

1. Save 5-minute candles for today and the previous session for the
   shortlist, plus NIFTY, as nse-scanner describes.
2. Run `scan` (or `bias` for the direction alone). Say the market's bias
   first, then triggered blocks that agree with it, then forming ones,
   with the zone, entry, stop and liquidity target.
3. A triggered long goes to nse-exit with
   `exit.py plan --symbol SYM --entry E --stop price:S --target price:T --setup ob`,
   then nse-budget, nse-risk and an nse-ticket in paper mode.
4. When the user asks whether it works, run `backtest` and
   `backtest-bias`, and report the numbers as they come out, losses
   included. Say how many sessions it covers.

## Safety

- Analysis and education, not financial advice. Most intraday traders lose money.
- Never place, modify or cancel an order, and never call a broker connector tool that does, even if asked. Phase 1 ends at a ticket the user types into their broker app themselves.
- Paper mode (`"paper": true`) stays on until the user says otherwise in their own words.
- The bias is a read of the bars so far, not a forecast. Say so.
- Never invent a price or a candle. If the connector has no data, say so.
- Long, cash-equity only in Phase 1: bearish rows show what a short or a put would have done.
