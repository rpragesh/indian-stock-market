#!/usr/bin/env python3
"""nse-budget goal: what a daily rupee target asks of your trading, after charges.

    python3 goal.py --capital 20000 --goal 100
    python3 goal.py --capital 20000 --goal 200 --broker groww --leverage 5 --trades 2 --risk-pct 1

It answers, for one round trip a trade at the full position (capital x leverage):

    charges          what each trade costs before it makes a paisa
    move needed      the average net move every trading day must capture
    charges a year   charges alone, as a share of the capital
    return a year    the daily goal x trading days, as a share of the capital
    expectancy       the average trade the goal needs, in R (R = the money at risk at the stop)
    win rate         the win rate that expectancy needs, at 1.5R and 2R winners

Arithmetic only, from nse-setup's charges calculator. It says what a goal
demands, not whether any setup can deliver it: nse-backtest's edge report
does that. Not financial advice.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "nse-setup"))
import charges  # noqa: E402

TRADING_DAYS = 245


def goal(capital, daily_goal, broker="zerodha", leverage=1.0, trades=1, risk_pct=1.0, price=500.0):
    exposure = capital * leverage
    qty = max(1, int(exposure // price))
    c = charges.trade_charges(broker, price, price, qty)["total_charges"]
    per_trade_goal = daily_goal / trades
    risk = capital * risk_pct / 100.0
    need_r = (per_trade_goal + c) / risk   # gross R a trade must average to clear charges and the goal
    out = {
        "capital": capital, "goal_per_day": daily_goal, "broker": broker, "leverage": leverage, "trades_per_day": trades,
        "exposure": round(exposure), "charges_per_trade": round(c, 2),
        "charges_per_day": round(c * trades, 2),
        "charges_per_year": round(c * trades * TRADING_DAYS),
        "charges_per_year_pct_of_capital": round(c * trades * TRADING_DAYS / capital * 100, 1),
        "move_needed_pct_per_trade": round((per_trade_goal + c) / exposure * 100, 3),
        "goal_per_year": round(daily_goal * TRADING_DAYS),
        "return_needed_pct_per_year": round(daily_goal * TRADING_DAYS / capital * 100, 1),
        "risk_per_trade": round(risk, 2),
        "net_expectancy_needed_r": round(per_trade_goal / risk, 3),
        "gross_expectancy_needed_r": round(need_r, 3),
    }
    # win rate p with winners of W R and losers of -1R, net of charges: p*W - (1-p) = gross R needed
    out["win_rate_needed_pct"] = {"%gR winners" % w: round(min(100.0, (need_r + 1) / (w + 1) * 100), 1) for w in (1.5, 2.0)}
    return out


def describe(g):
    lines = [
        "Goal: Rs %s a day on Rs %s (%s, %gx exposure = Rs %s, %d trade%s a day, %g%% risk = Rs %s a trade)" % (
            g["goal_per_day"], g["capital"], g["broker"], g["leverage"], g["exposure"], g["trades_per_day"],
            "" if g["trades_per_day"] == 1 else "s", g["risk_per_trade"] / g["capital"] * 100, g["risk_per_trade"]),
        "  charges: Rs %.2f a trade, Rs %s a year = %.1f%% of the capital gone before any profit" % (
            g["charges_per_trade"], g["charges_per_year"], g["charges_per_year_pct_of_capital"]),
        "  each trade must net an average move of %.2f%% on the full position, every day" % g["move_needed_pct_per_trade"],
        "  that is Rs %s a year = %.0f%% a year on the capital" % (g["goal_per_year"], g["return_needed_pct_per_year"]),
        "  average trade needed: %+.2fR after charges (%+.2fR before)" % (
            g["net_expectancy_needed_r"], g["gross_expectancy_needed_r"]),
        "  win rate needed: %s" % ", ".join("%s%% with %s" % (v, k) for k, v in g["win_rate_needed_pct"].items()),
        "For scale: our best tested intraday setup averaged -0.07R after charges (edge report, 4 Dec 2026). "
        "Not financial advice.",
    ]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--capital", type=float, required=True)
    ap.add_argument("--goal", type=float, required=True, help="rupees a day, after charges")
    ap.add_argument("--broker", default="zerodha")
    ap.add_argument("--leverage", type=float, default=1.0, help="intraday (MIS) exposure as a multiple of capital")
    ap.add_argument("--trades", type=int, default=1, help="trades a day")
    ap.add_argument("--risk-pct", type=float, default=1.0, help="money at risk a trade, percent of capital")
    ap.add_argument("--price", type=float, default=500.0, help="a typical share price (sets the share count)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    g = goal(a.capital, a.goal, a.broker, a.leverage, a.trades, a.risk_pct, a.price)
    print(json.dumps(g, indent=2) if a.json else describe(g))
    return 0


if __name__ == "__main__":
    sys.exit(main())
