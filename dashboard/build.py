#!/usr/bin/env python3
"""Build the dashboard's data.json from a paper-trading folder.

Reads NSE_DIR (default nse/), never writes there:

    log/YYYY-MM-DD.json             a full day log (schema nse-paper-log/1), if one was written
    runs/YYYY-MM-DD/HHMM-brief.json each market check (brief.py --write)
    runs/YYYY-MM-DD/events.jsonl    each step the skills took (nse-setup/runlog.py)
    state/journal.json              paper trades with net P&L after charges (nse-ticket)
    candles/SYMBOL.csv              5-minute candles, for the price charts
    config.json                     only the limits and the paper capital are copied

    python3 dashboard/build.py                      # writes dashboard/public/data.json
    NSE_DIR=/mnt/project-files/paper/nse python3 dashboard/build.py --out /tmp/data.json

The output holds no broker credentials, holdings or account numbers: only the
paper day, its limits and public market candles. Not financial advice.
"""

import argparse
import datetime
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "nse-setup"))
import bars as B  # noqa: E402
import nselib  # noqa: E402

LIMIT_KEYS = ("max_loss_per_trade_inr", "max_daily_loss_inr", "max_trades_per_day", "max_open_positions",
              "max_position_pct", "min_reward_risk", "no_entries_before", "no_entries_after", "exit_buffer_minutes")

STRATEGIES = {
    "orb": "Buy a 5-minute close above the 09:15 to 09:30 high; stop at the range midpoint.",
    "flag": "A 1%+ pole in up to 8 bars, then a 2 to 10 bar pullback of at most half; "
            "buy a close above the flag high; stop under the flag low.",
    "bounce": "RSI(14) under 30, then a close above the prior bar's high; stop under the 6-bar low.",
}

PIPELINE = [
    {"skill": "nse-scanner", "job": "finds setups in 5-minute candles"},
    {"skill": "nse-news", "job": "flags big NSE filings today"},
    {"skill": "nse-exit", "job": "entry, stop, target and flat-by time"},
    {"skill": "nse-budget", "job": "shares, after every charge"},
    {"skill": "nse-timemachine", "job": "replays the plan on past sessions"},
    {"skill": "nse-risk", "job": "PASS or BLOCK against your limits"},
    {"skill": "nse-brief", "job": "ranks the top 10"},
    {"skill": "nse-entry", "job": "watches for the trigger, paper buy"},
    {"skill": "nse-exit", "job": "stop, target or flat-by, paper sell", "id": "nse-exit-out"},
    {"skill": "nse-ticket", "job": "the ticket you place yourself"},
]

STEP_OF_EVENT = {"scan": "setup", "plan": "plan", "sized": "size", "pass": "verdict", "block": "verdict",
                 "entered": "paper_buy", "exited": "paper_sell", "skipped": "skipped", "watch": "watch",
                 "alert": "alert", "note": "note"}


def read_jsonl(p):
    out = []
    try:
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
    except OSError:
        pass
    return out


def _inr(x):
    return "Rs %.2f" % x if isinstance(x, (int, float)) else "-"


def event_text(e):
    """One readable line for an event from a nse-paper-log/1 day log."""
    st = e.get("step")
    if e.get("detail"):
        return e["detail"]
    if st == "market_check":
        n = e.get("nifty") or {}
        return "market check: NIFTY %s (%+.2f%%), %s scanned, %s setups" % (
            n.get("nifty", "-"), n.get("nifty_change_pct") or 0, e.get("scanned", "-"), e.get("found", "-"))
    if st == "setup":
        return "%s %s: %s" % (e.get("setup"), e.get("state"), e.get("why", ""))
    if st == "plan":
        return "buy above %.2f, stop %.2f (%s), target %.2f, flat by %s" % (
            e["entry"], e["stop"], e.get("stop_rule", ""), e["target"], e.get("flat_by", ""))
    if st == "size":
        return "%d shares (%s), loses %s at stop, makes %s at target after charges (%.2f:1)" % (
            e["qty"], _inr(e.get("value")), _inr(e.get("loss_at_stop")), _inr(e.get("gain_at_target")),
            e.get("reward_risk_net") or 0)
    if st == "replay":
        return "replayed %s times: net profit in %s%%, average %s, target first %s%%, stop first %s%%" % (
            e.get("runs"), e.get("p_net_profit"), _inr(e.get("expected_net")), e.get("p_target"), e.get("p_stop"))
    if st == "verdict":
        return "PASS" if e.get("verdict") == "PASS" else "BLOCK: " + "; ".join(e.get("blocks") or [])
    if st == "paper_buy":
        return "paper buy %s @ %.2f" % (e.get("qty"), e.get("price"))
    if st == "paper_sell":
        return "paper sell @ %.2f (%s), net %s after charges" % (
            e.get("price"), e.get("reason", ""), _inr(e.get("net_pnl")))
    if st == "skipped":
        s = "skipped: %s" % e.get("reason", "")
        if e.get("would_net") is not None:
            s += " (would have netted %s)" % _inr(e["would_net"])
        return s
    return json.dumps({k: v for k, v in e.items() if k not in ("time", "skill", "step", "symbol")})


def norm_event(e):
    step = e.get("step") or STEP_OF_EVENT.get(e.get("event"), e.get("event") or "note")
    if e.get("skill") == "nse-brief" and e.get("event") == "scan":
        step = "market_check"
    out = {"time": e.get("time", ""), "skill": e.get("skill", ""), "step": step,
           "symbol": e.get("symbol") or "", "text": event_text(e)}
    if step == "verdict":
        out["verdict"] = e.get("verdict") or ("PASS" if e.get("event") == "pass" else "BLOCK")
    if step == "paper_sell" and e.get("net_pnl") is not None:
        out["net_pnl"] = e["net_pnl"]
    return out


def scenario_from_log(key, s):
    checks = [{"time": e["time"], "nifty": (e.get("nifty") or {}).get("nifty"),
               "nifty_change_pct": (e.get("nifty") or {}).get("nifty_change_pct"),
               "scanned": e.get("scanned"), "found": e.get("found")}
              for e in s.get("events", []) if e.get("step") == "market_check"]
    label = {"actual_2R": "Actual rules (%s target)", "whatif_3R": "What-if (%s target)"}.get(
        key, key.replace("_", " ") + " (%s target)") % s.get("target_rule", "?")
    return {"key": key, "label": label, "target_rule": s.get("target_rule"), "checks": checks,
            "candidates": s.get("candidates", []), "events": [norm_event(e) for e in s.get("events", [])],
            "trades": s.get("trades", []), "net_pnl": s.get("net_pnl", 0), "charges": s.get("charges", 0)}


def _hm(stamp):
    return stamp[11:16] if stamp and len(stamp) >= 16 else stamp


def scenario_from_runs(date, d):
    """A live (or replayed) day from runs/DATE/*-brief.json, events.jsonl and the journal."""
    briefs = [nselib.read_json(p) for p in sorted(glob.glob(os.path.join(d, "*-brief.json")))]
    briefs = [b for b in briefs if b]
    checks, cands = [], []
    for b in briefs:
        m = b.get("market") or {}
        checks.append({"time": b.get("as_of"), "nifty": m.get("nifty"), "nifty_change_pct": m.get("nifty_change_pct"),
                       "scanned": b.get("scanned"), "found": len(b.get("top") or [])})
        for r in b.get("top") or []:
            cands.append(dict(r, check=b.get("as_of")))
    j = nselib.read_json(nselib.path("state", "journal.json"), {"trades": []}) or {"trades": []}
    trades = []
    for t in j.get("trades", []):
        if t.get("date") != date:
            continue
        setup = next((c["setup"] for c in cands if c["symbol"] == t["symbol"]), None)
        trades.append({"symbol": t["symbol"], "setup": setup, "qty": t["qty"], "stop": t["stop"],
                       "target": t["target"], "entry_time": _hm(t.get("opened_at")), "entry_price": t["entry"],
                       "exit_reason": t.get("exit_reason"), "exit_time": _hm(t.get("closed_at")),
                       "exit_price": t.get("exit"), "charges": t.get("charges"), "gross_pnl": t.get("gross_pnl"),
                       "net_pnl": t.get("net_pnl"), "status": t.get("status")})
    for c in cands:   # outcome on each candidate, from the journal
        t = next((t for t in trades if t["symbol"] == c["symbol"]), None)
        if t and "result" not in c:
            c["result"] = {"outcome": "filled" if t.get("exit_price") is not None else "open",
                           "entry_time": t["entry_time"], "entry_price": t["entry_price"],
                           "exit_time": t.get("exit_time"), "exit_price": t.get("exit_price"),
                           "exit_reason": t.get("exit_reason"), "net_pnl": t.get("net_pnl")}
    events = sorted((norm_event(e) for e in read_jsonl(os.path.join(d, "events.jsonl"))), key=lambda e: e["time"])
    closed = [t for t in trades if t.get("net_pnl") is not None]
    target = next((b.get("target_rule") for b in briefs if b.get("target_rule")), None)
    return {"key": "live", "label": "Paper run" + (" (%s target)" % target if target else ""), "target_rule": target,
            "checks": checks, "candidates": cands, "events": events, "trades": trades,
            "net_pnl": round(sum(t["net_pnl"] for t in closed), 2),
            "charges": round(sum(t.get("charges") or 0 for t in closed), 2)}


def day_candles(date, symbols):
    out = {}
    for s in sorted(symbols):
        p = nselib.path("candles", s + ".csv")
        if not os.path.exists(p):
            continue
        sess = B.sessions(B.load(p)).get(date)
        if sess:
            out[s] = pack([[b["hm"], b["o"], b["h"], b["l"], b["c"]] for b in sess])
    return out


def pack(bars, per=20):
    """Candles as one flat list of small integers: minutes and prices in 0.05 ticks, each as a
    change from the bar before (the first bar is absolute). app.js unpacks it. Keeps data.json small."""
    out, pm, pc = [], None, None
    for hm, o, h, l, c in bars:
        m = int(hm[:2]) * 60 + int(hm[3:5])
        t = [int(round(x * per)) for x in (o, h, l, c)]
        if pm is None:
            out += [m] + t
        else:
            out += [m - pm] + [x - pc for x in t]
        pm, pc = m, t[3]
    return {"per": per, "v": out}


def unpack(p):
    v, per, out, m, pc = p["v"], p["per"], [], None, None
    for i in range(0, len(v), 5):
        a = v[i:i + 5]
        if m is None:
            m, t = a[0], a[1:]
        else:
            m, t = m + a[0], [x + pc for x in a[1:]]
        pc = t[3]
        out.append(["%02d:%02d" % divmod(m, 60)] + [round(x / per, 2) for x in t])
    return out


DERIVED = ("setup", "plan", "size", "replay", "verdict")
KEEP = ("check", "symbol", "setup", "state", "why", "entry", "stop", "target", "flat_by", "stop_rule", "qty", "value",
        "loss_at_stop", "gain_at_target", "reward_risk_net", "verdict", "blocks", "replay", "result", "news")


def slim(scenario):
    """Drop what the page can rebuild: per-candidate log lines (app.js writes them from the candidate)
    and fields it never shows. Keeps data.json small enough to deploy through the Vercel connector."""
    have = {(c.get("check"), c["symbol"]) for c in scenario["candidates"]}
    scenario["events"] = [e for e in scenario["events"]
                          if not (e["step"] in DERIVED and (e["time"], e["symbol"]) in have)]
    scenario["candidates"] = [{k: c[k] for k in KEEP if k in c} for c in scenario["candidates"]]
    for c in scenario["candidates"]:
        if c.get("replay"):
            c["replay"] = {k: c["replay"][k] for k in ("p_net_profit", "expected_net", "p_target", "p_stop", "runs")
                           if k in c["replay"]}
    return scenario


def live_from_log(live, log):
    """A live day log (no scenarios) carries the trades, P&L and clock; the runs carry the checks."""
    if log.get("trades") is not None:
        live["trades"] = [dict(t, status="closed" if t.get("exit_price") is not None else "open")
                          for t in log["trades"]]
    if log.get("candidates") and not live["candidates"]:
        live["candidates"] = log["candidates"]
    for c in live["candidates"]:   # outcome on each candidate, from the trades
        t = next((t for t in live["trades"] if t["symbol"] == c["symbol"] and t.get("check") == c.get("check")), None)
        if t and "result" not in c:
            c["result"] = {"outcome": "filled" if t.get("exit_price") is not None else "open",
                           "entry_time": t.get("entry_time"), "entry_price": t.get("entry_price"),
                           "exit_time": t.get("exit_time"), "exit_price": t.get("exit_price"),
                           "exit_reason": t.get("exit_reason"), "net_pnl": t.get("net_pnl")}
    closed = [t for t in live["trades"] if t.get("net_pnl") is not None]
    live["net_pnl"] = log.get("realized_net", round(sum(t["net_pnl"] for t in closed), 2))
    live["charges"] = round(sum(t.get("charges") or 0 for t in closed), 2)
    live["open_mtm_net"] = log.get("open_mtm_net")
    live["as_of"] = log.get("as_of")
    if log.get("target_rule"):
        live["target_rule"] = log["target_rule"]
        live["label"] = "Paper run (%s target)" % log["target_rule"]
    return live


def fno_path(date):
    d = os.environ.get("FNO_DIR") or nselib.path("..", "..", "fno", "live")
    return os.path.join(d, date + ".json")


def _opt_name(sym):
    """NIFTY26D0825950CE -> 25950 CE (8 Dec)."""
    m = re.match(r"([A-Z]+)\d\d[A-Z](\d\d)(\d+)(CE|PE)$", sym)
    return "%s %s (%d Dec)" % (m.group(3), m.group(4), int(m.group(2))) if m else sym


def _last_mtm(checks, tid):
    """The latest marked-to-market net of an open F&O trade, as the F&O thread logged it."""
    for c in reversed(checks):
        for k in (tid + "_net", tid + "_mtm"):
            if c.get(k) is not None:
                return c[k], c.get("time") or c.get("t")
    return None, None


def fno_trades(date):
    """Paper F&O trades from the F&O thread's live log, in the dashboard's trade shape."""
    log = nselib.read_json(fno_path(date))
    if not log:
        return [], None
    out, last = [], None
    for c in log.get("checks", []):
        last = c.get("time") or c.get("t") or last
    for t in log.get("trades", []):
        if t.get("counted") is False:
            continue
        legs = t.get("legs") or []
        leg_txt = ", ".join("%s %s @ %s" % (l.get("side", ""), _opt_name(l.get("sym") or ""), l.get("fill")) for l in legs)
        row = {"kind": "fno", "symbol": "NIFTY", "name": t.get("strategy") or t.get("id"), "id": t.get("id"),
               "setup": "fno", "qty": t.get("lot"), "lot": t.get("lot"), "entry_time": t.get("entry_time"),
               "legs": leg_txt, "nifty_at_entry": t.get("nifty"), "exit_time": t.get("exit_time"),
               "exit_reason": t.get("exit_reason"), "charges": t.get("charges")}
        if t.get("status") == "closed":
            row.update(status="closed", net_pnl=t.get("net"))
        else:
            mtm, at = _last_mtm(log.get("checks", []), t.get("id", ""))
            row.update(status="open", open_mtm_net=mtm, mtm_at=at)
        out.append(row)
    return out, last


def add_fno(live, date):
    """Fold the F&O thread's trades into the live scenario so the page shows the whole desk."""
    rows, last = fno_trades(date)
    if not rows:
        return live
    stock_booked, stock_open = live.get("net_pnl") or 0, live.get("open_mtm_net") or 0
    f_booked = sum(r["net_pnl"] or 0 for r in rows if r["status"] == "closed")
    f_open = sum(r.get("open_mtm_net") or 0 for r in rows if r["status"] == "open")
    live["trades"] = live["trades"] + rows
    live["split"] = {"stocks": {"booked": stock_booked, "open": stock_open},
                     "fno": {"booked": f_booked, "open": f_open, "as_of": last}}
    live["net_pnl"] = round(stock_booked + f_booked, 2)
    live["open_mtm_net"] = round(stock_open + f_open, 2)
    live["charges"] = round((live.get("charges") or 0) +
                            sum(r.get("charges") or 0 for r in rows if r["status"] == "closed"), 2)
    return live


def summary(day):
    """An older day cut to what the P&L-by-day chart needs."""
    return {"date": day["date"], "mode": day["mode"], "summary_only": True,
            "scenarios": [{"key": x["key"], "label": x["label"], "net_pnl": x["net_pnl"], "charges": x["charges"],
                           "trades": [{"symbol": t["symbol"], "net_pnl": t.get("net_pnl")} for t in x["trades"]]}
                          for x in day["scenarios"]]}


def build(today=None, full_days=2):
    cfg = nselib.read_json(nselib.path("config.json"), {}) or {}
    # days run after the close on real candles but logged as "live": shown as replays
    replay_days = set((nselib.read_json(nselib.path("dashboard.json"), {}) or {}).get("replay_days") or [])
    dates = set(os.path.basename(p)[:10] for p in glob.glob(nselib.path("log", "*.json")))
    dates |= set(os.path.basename(p) for p in glob.glob(nselib.path("runs", "*")) if os.path.isdir(p))
    days = []
    for date in sorted(dates):
        log = nselib.read_json(nselib.path("log", date + ".json"))
        rd = nselib.path("runs", date)
        day = {"date": date, "mode": "paper", "capital": cfg.get("paper_capital_inr"),
               "limits": {k: cfg[k] for k in LIMIT_KEYS if k in cfg}, "strategies": STRATEGIES,
               "fno": None, "notes": [], "scenarios": []}
        if log and log.get("schema") == "nse-paper-log/1":
            day.update(mode=log.get("mode", "paper"), capital=log.get("capital", day["capital"]),
                       fno=log.get("fno"), notes=log.get("notes", []))
            day["limits"].update(log.get("limits") or {})
            day["strategies"] = dict(STRATEGIES, **{k: v for k, v in (log.get("strategies") or {}).items()
                                                    if k not in STRATEGIES})
            day["scenarios"] = [scenario_from_log(k, s) for k, s in (log.get("scenarios") or {}).items()]
        # a replay's day log already holds its runs; a live day's runs are read as they come in
        if os.path.isdir(rd) and not (day["scenarios"] and day["mode"] == "replay"):
            live = scenario_from_runs(date, rd)
            if log and log.get("schema") == "nse-paper-log/1" and not log.get("scenarios"):
                live_from_log(live, log)
            add_fno(live, date)
            if live["checks"] or live["events"] or live["trades"]:
                day["scenarios"].insert(0, live)
        if not day["scenarios"]:
            continue
        if date in replay_days or (log or {}).get("run_type") == "replay":
            day["mode"] = "replay"
        syms = {c["symbol"] for s in day["scenarios"] for c in s["candidates"]}
        syms |= {t["symbol"] for s in day["scenarios"] for t in s["trades"]}
        day["scenarios"] = [slim(x) for x in day["scenarios"]]
        day["candles"] = day_candles(date, syms | {"NIFTY"})
        days.append(day)
    if full_days:   # keep data.json small (a Vercel env var holds it): older days as P&L totals only
        days = [summary(d) for d in days[:-full_days]] + days[-full_days:]
    return {"schema": "nse-dashboard/1",
            "built_at": (today or datetime.datetime.now(datetime.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "pipeline": PIPELINE, "days": days,
            "disclaimer": "Paper trading only. Ranked pattern matches, not recommendations. Not financial advice."}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build dashboard data.json from NSE_DIR.")
    ap.add_argument("--out", default=os.path.join(HERE, "public", "data.json"))
    ap.add_argument("--full-days", type=int, default=2,
                    help="most recent days kept in full; older ones keep only their P&L (0 = all in full)")
    a = ap.parse_args(argv)
    data = build(full_days=a.full_days)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(data, fh, separators=(",", ":"))
    size = os.path.getsize(a.out)
    print("%s: %d day(s), %d bytes" % (a.out, len(data["days"]), size))
    if size > 60000:
        print("warning: over 60 KB; a Vercel env var set holds at most 64 KB. Use --full-days 1.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
