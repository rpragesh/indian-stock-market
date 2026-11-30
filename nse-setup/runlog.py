#!/usr/bin/env python3
"""runlog: what the skills did during a paper day, for the dashboard.

Writes under NSE_DIR (default nse/):

    runs/YYYY-MM-DD/HHMM-brief.json   one per market check (a copy of brief.json)
    runs/YYYY-MM-DD/events.jsonl      one JSON line per step, in time order

An event line looks like:

    {"time": "09:42", "skill": "nse-entry", "symbol": "INFY", "event": "entered",
     "detail": "bull flag triggered above 1176.45, 8 shares"}

Events: scan, plan, sized, pass, block, watch, entered, skipped, exited, alert, note.
Trades themselves stay in state/journal.json (nse-ticket). Nothing here places orders.

    python3 runlog.py event --skill nse-entry --symbol INFY --event entered --detail "..."
    python3 runlog.py event --date 2026-12-01 --time 09:42 --skill nse-exit --event exited --symbol INFY --detail "stop 1166.65"
"""

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nselib  # noqa: E402
from nselib import market  # noqa: E402

EVENTS = ("scan", "plan", "sized", "pass", "block", "watch", "entered", "skipped", "exited", "alert", "note")


def day_dir(date):
    return nselib.path("runs", date)


def event(skill, kind, symbol="", detail="", time=None, date=None, now=None, **extra):
    """Append one event line. time/date default to now (IST)."""
    if kind not in EVENTS:
        raise ValueError("event must be one of %s" % ", ".join(EVENTS))
    now = now or market.now_ist()
    date = date or now.strftime("%Y-%m-%d")
    row = {"time": time or now.strftime("%H:%M"), "skill": skill, "symbol": (symbol or "").upper(),
           "event": kind, "detail": detail}
    row.update(extra)
    os.makedirs(day_dir(date), exist_ok=True)
    with open(os.path.join(day_dir(date), "events.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    return row


def _inr(x):
    return "Rs %.2f" % x if x is not None else "-"


def brief_events(b, target="2R"):
    """The steps one market check took, as event lines (scanner, exit, budget, time machine, risk)."""
    t = b["as_of"]
    m = b.get("market") or {}
    out = [dict(time=t, skill="nse-brief", symbol="", event="scan",
                detail="market check: NIFTY %s%s, %d scanned, %d setups" % (
                    m.get("nifty", "-"),
                    " (%+.2f%%)" % m["nifty_change_pct"] if m.get("nifty_change_pct") is not None else "",
                    b.get("scanned", 0), len(b.get("top") or [])))]
    for r in b.get("top") or []:
        s = r["symbol"]
        out.append(dict(time=t, skill="nse-scanner", symbol=s, event="scan",
                        detail="%s %s: %s" % (r["setup"], r["state"], r["why"])))
        out.append(dict(time=t, skill="nse-exit", symbol=s, event="plan",
                        detail="buy above %.2f, stop %.2f (%s), target %s %.2f, flat by %s" % (
                            r["entry"], r["stop"], r.get("stop_rule", ""), target, r["target"], r["flat_by"])))
        out.append(dict(time=t, skill="nse-budget", symbol=s, event="sized",
                        detail="%d shares (%s), loses %s at stop, makes %s at target after charges (%.2f:1)" % (
                            r["qty"], _inr(r["value"]), _inr(r["loss_at_stop"]), _inr(r["gain_at_target"]),
                            r.get("reward_risk_net") or 0)))
        if r.get("replay"):
            rp = r["replay"]
            out.append(dict(time=t, skill="nse-timemachine", symbol=s, event="note",
                            detail="time machine: net profit in %s%% of %d runs, average %s" % (
                                rp["p_net_profit"], rp["runs"], _inr(rp["expected_net"]))))
        ok = r.get("verdict") == "PASS"
        out.append(dict(time=t, skill="nse-risk", symbol=s, event="pass" if ok else "block",
                        detail="PASS" if ok else "; ".join(r.get("blocks") or ["BLOCK"])))
    return out


def save_brief(b, target="2R", with_events=True):
    """Keep a copy of this market check and log its steps. Returns the brief's path."""
    d = day_dir(b["date"])
    p = os.path.join(d, "%s-brief.json" % b["as_of"].replace(":", ""))
    nselib.write_json(p, dict(b, target_rule=target))
    if with_events:
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "events.jsonl"), "a", encoding="utf-8") as fh:
            for e in brief_events(b, target):
                fh.write(json.dumps(e) + "\n")
    return p


def main(argv=None):
    ap = argparse.ArgumentParser(description="Log a paper-trading step for the dashboard.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("event")
    e.add_argument("--skill", required=True)
    e.add_argument("--event", required=True, choices=EVENTS)
    e.add_argument("--symbol", default="")
    e.add_argument("--detail", default="")
    e.add_argument("--time", help="HH:MM (default now, IST)")
    e.add_argument("--date", help="YYYY-MM-DD (default today, IST)")
    a = ap.parse_args(argv)
    print(json.dumps(event(a.skill, a.event, a.symbol, a.detail, a.time, a.date)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
