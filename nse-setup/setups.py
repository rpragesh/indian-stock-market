"""The intraday setups, read from closed bars only. Shared by nse-scanner,
nse-entry and nse-timemachine, so they all mean the same thing by a setup.

Each detector takes today's CLOSED bars (oldest first) and returns None or a
dict with: setup, state ("forming", "triggered", "stale" or "failed"),
trigger (the price that confirms it), entry (for a triggered one: the
close of the trigger bar), stop (where it has failed), bar (the trigger
bar's time) and why.

These are mechanical pattern definitions, not predictions. Read them before
trusting a scan.
"""

import bars as B
import nselib

DEFAULTS = {
    "or_minutes": 15,         # opening range: the first 15 minutes from 09:15
    "volume_mult": 1.5,       # breakout bar volume vs the average bar so far (the opening bar left out)
    "fresh_bars": 3,          # a breakout older than this many bars is stale
    "pole_min_pct": 1.0,      # flag pole: at least this % rise ...
    "pole_max_bars": 8,       # ... within this many bars
    "flag_min_bars": 2,
    "flag_max_bars": 10,
    "flag_max_retrace": 0.5,  # the flag may give back at most half the pole
    "rsi_len": 14,
    "rsi_oversold": 30,
    "bounce_lookback": 6,
    "ob_impulse_bars": 3,     # order block: the move away must happen within this many bars ...
    "ob_impulse_atr": 1.5,    # ... carry the close at least this many ATR(14) past the block's high ...
    "ob_swing_bars": 6,       # ... and close above the highest high of this many bars before it (a break of structure)
    "ob_volume_mult": 1.2,    # the impulse's biggest bar vs the average bar so far (the opening bar left out)
    "ob_max_bars": 36,        # a block not retested within this many bars (3 hours of 5-minute bars) has expired
    "ob_need_sweep": False,   # True: only blocks whose low first took out a liquidity level (see ob below)
    "trap_max_bars": 3,       # a trap must close back past its level within this many bars of the break
    "trap_max_depth_pct": 1.0,  # a break that runs further than this % past the level is a real move, not a trap
    "trap_min_stop_pct": 0.0,   # widen a trap's stop to at least this % from the entry (0: the trap's own low)
}


def params(cfg):
    p = dict(DEFAULTS)
    p.update(cfg.get("setups", {}) or {})
    return p


def _hm_add(hm, minutes):
    h, m = map(int, hm.split(":"))
    t = h * 60 + m + minutes
    return "%02d:%02d" % (t // 60, t % 60)


def orb(today, p, tick, history=None):
    """Opening-range breakout: a close above the high of the first or_minutes."""
    if not today:
        return None
    step = B.interval_minutes(today) if len(today) > 1 else 5
    end = _hm_add("09:15", int(p["or_minutes"]))
    rng = [b for b in today if b["hm"] < end]
    if len(rng) < max(1, int(p["or_minutes"]) // step) or len(today) == len(rng):
        return None
    hi, lo = max(b["h"] for b in rng), min(b["l"] for b in rng)
    after = today[len(rng):]
    base = {"setup": "orb", "or_high": hi, "or_low": lo,
            "stop": nselib.to_tick((hi + lo) / 2.0, tick, "down"), "stop_rule": "or-mid"}
    for i, b in enumerate(after):
        if b["c"] < lo:
            return dict(base, state="failed", trigger=None, entry=None, bar=b["hm"],
                        why="closed under the opening-range low %.2f at %s before any breakout" % (lo, b["hm"]))
        if b["c"] > hi:
            prior = today[1:len(rng) + i] or today[:1]
            avg_v = sum(x["v"] for x in prior) / len(prior)
            vol_ok = b["v"] >= p["volume_mult"] * avg_v
            age = len(after) - 1 - i
            state = "triggered" if age < int(p["fresh_bars"]) else "stale"
            return dict(base, state=state, trigger=nselib.to_tick(hi, tick, "up"),
                        entry=nselib.to_tick(b["c"], tick, "nearest"), bar=b["hm"], volume_ok=vol_ok,
                        bars_ago=age,
                        why="closed %.2f above the opening-range high %.2f at %s, volume %.1fx average%s" % (
                            b["c"], hi, b["hm"], b["v"] / avg_v if avg_v else 0,
                            "" if vol_ok else " (weak)"))
    return dict(base, state="forming", trigger=nselib.to_tick(hi + tick, tick, "up"), entry=None,
                bar=today[-1]["hm"], why="inside the opening range %.2f to %.2f" % (lo, hi))


def orb5(today, p, tick, history=None):
    """Five-minute opening-range breakout, the "stocks in play" version: the first 5-minute bar must close
    green (up), then a close above its high. Stop at the first bar's low; edge.py and nse-brief can swap in
    a stop at a share of the daily ATR instead. Meant for stocks trading far above their usual opening volume
    (see inplay.py); on ordinary stocks it is the same coin flip as orb."""
    if not today:
        return None
    first = today[0]
    if first["hm"] != "09:15":
        return None
    if first["c"] <= first["o"]:
        return {"setup": "orb5", "state": "failed", "trigger": None, "entry": None, "stop": None, "bar": first["hm"],
                "stop_rule": "or-low", "or_high": first["h"], "or_low": first["l"],
                "why": "the first 5-minute bar closed %s, so no long breakout today" % (
                    "red" if first["c"] < first["o"] else "flat")}
    q = dict(p, or_minutes=5)
    r = orb(today, q, tick, history)
    if not r:
        return None
    r = dict(r, setup="orb5", stop=nselib.to_tick(r["or_low"] - tick, tick, "down"), stop_rule="or-low")
    return r


def _flag_at(bars_, p, tick):
    """A pole then a tight flag, in bars_ (all closed). Returns (pole_lo, pole_hi, flag) or None."""
    if len(bars_) < 4:
        return None
    j = max(range(len(bars_)), key=lambda k: (bars_[k]["h"], k))
    flag = bars_[j + 1:]
    if not (int(p["flag_min_bars"]) <= len(flag) <= int(p["flag_max_bars"])):
        return None
    lo_from = max(0, j - int(p["pole_max_bars"]))
    i = min(range(lo_from, j + 1), key=lambda k: bars_[k]["l"])
    if j - i < 2:
        return None
    pole_lo, pole_hi = bars_[i]["l"], bars_[j]["h"]
    height = pole_hi - pole_lo
    if height <= 0 or height / pole_lo * 100 < p["pole_min_pct"]:
        return None
    if min(b["l"] for b in flag) < pole_hi - p["flag_max_retrace"] * height:
        return None
    return pole_lo, pole_hi, flag


def flag(today, p, tick, history=None):
    """Bull flag: a sharp rise, a short tight pullback, then a close above the flag's high."""
    if len(today) >= 5:
        found = _flag_at(today[:-1], p, tick)
        if found:
            pole_lo, pole_hi, fl = found
            top = max(b["h"] for b in fl)
            last = today[-1]
            if last["c"] > top:
                return {"setup": "flag", "state": "triggered", "trigger": nselib.to_tick(top, tick, "up"),
                        "entry": nselib.to_tick(last["c"], tick, "nearest"),
                        "stop": nselib.to_tick(min(b["l"] for b in fl) - tick, tick, "down"), "stop_rule": "flag-low",
                        "bar": last["hm"], "pole": [pole_lo, pole_hi],
                        "why": "pole %.2f to %.2f (+%.1f%%), %d-bar flag, closed %.2f above its high %.2f" % (
                            pole_lo, pole_hi, (pole_hi - pole_lo) / pole_lo * 100, len(fl), last["c"], top)}
    found = _flag_at(today, p, tick)
    if found:
        pole_lo, pole_hi, fl = found
        top = max(b["h"] for b in fl)
        return {"setup": "flag", "state": "forming", "trigger": nselib.to_tick(top + tick, tick, "up"), "entry": None,
                "stop": nselib.to_tick(min(b["l"] for b in fl) - tick, tick, "down"), "stop_rule": "flag-low",
                "bar": today[-1]["hm"], "pole": [pole_lo, pole_hi],
                "why": "pole %.2f to %.2f (+%.1f%%), %d-bar flag so far" % (
                    pole_lo, pole_hi, (pole_hi - pole_lo) / pole_lo * 100, len(fl))}
    return None


def bounce(today, p, tick, history=None):
    """Oversold bounce: RSI under the oversold line in the last few bars, then a close above the prior bar's high."""
    closes = [b["c"] for b in (history or [])] + [b["c"] for b in today]
    n, look = int(p["rsi_len"]), int(p["bounce_lookback"])
    if len(today) < 3 or len(closes) < n + 2:
        return None
    off = len(closes) - len(today)
    rsis = [B.rsi(closes[:off + k + 1], n) for k in range(max(0, len(today) - look - 1), len(today))]
    rsis = [r for r in rsis if r is not None]
    if not rsis:
        return None
    recent = today[-look:]
    low = min(b["l"] for b in recent)
    last, prev = today[-1], today[-2]
    if min(rsis[:-1] or rsis) < p["rsi_oversold"] and last["c"] > prev["h"]:
        return {"setup": "bounce", "state": "triggered", "trigger": nselib.to_tick(prev["h"], tick, "up"),
                "entry": nselib.to_tick(last["c"], tick, "nearest"),
                "stop": nselib.to_tick(low - tick, tick, "down"), "stop_rule": "recent-low", "bar": last["hm"],
                "rsi_min": round(min(rsis), 1),
                "why": "RSI(%d) fell to %.1f, then %s closed %.2f above the prior bar's high %.2f" % (
                    n, min(rsis), last["hm"], last["c"], prev["h"])}
    if rsis[-1] < p["rsi_oversold"]:
        return {"setup": "bounce", "state": "forming", "trigger": nselib.to_tick(last["h"] + tick, tick, "up"),
                "entry": None, "stop": nselib.to_tick(low - tick, tick, "down"), "stop_rule": "recent-low",
                "bar": last["hm"], "rsi_min": round(min(rsis), 1),
                "why": "RSI(%d) %.1f, oversold; waiting for a close above %.2f" % (n, rsis[-1], last["h"])}
    return None


def _prev_session(history):
    if not history:
        return []
    last = history[-1]["d"]
    return [b for b in history if b["d"] == last]


def bear_trap(today, p, tick, history=None):
    """Bear trap: a close under a key level (the opening-range low or yesterday's low) that
    closes back above it within a few bars. The sellers who broke it are trapped; this is a long."""
    if not today:
        return None
    step = B.interval_minutes(today) if len(today) > 1 else 5
    end = _hm_add("09:15", int(p["or_minutes"]))
    rng = [b for b in today if b["hm"] < end]
    if len(rng) < max(1, int(p["or_minutes"]) // step) or len(today) == len(rng):
        return None
    levels = [(min(b["l"] for b in rng), "or_low", "the opening-range low")]
    prev = _prev_session(history)
    if prev:
        levels.append((min(b["l"] for b in prev), "prev_low", "yesterday's low"))
    # the latest break: a close under a level after a close at or above it (gap-downs don't count)
    brk = None
    for lvl, key, name in levels:
        for i in range(len(rng), len(today)):
            if today[i]["c"] < lvl <= today[i - 1]["c"]:
                if brk is None or (i, lvl) > (brk[0], brk[1]):
                    brk = (i, lvl, key, name)
    if brk is None:
        return None
    i, lvl, key, name = brk
    window, depth_max = int(p["trap_max_bars"]), float(p["trap_max_depth_pct"])
    prior = today[1:i] or today[:1]
    avg_v = sum(x["v"] for x in prior) / len(prior)
    weak = avg_v > 0 and today[i]["v"] < p["volume_mult"] * avg_v
    base = {"setup": "bear_trap", "level": lvl, "level_key": key, "level_name": name, "break_bar": today[i]["hm"],
            "stop_rule": "trap-low", "weak_break": weak,
            # for the scanner's and the brief's ranking: a trap is more believable when the break had little volume
            "volume_ok": weak}
    low = today[i]["l"]
    for j in range(i, min(len(today), i + 1 + window)):
        b = today[j]
        low = min(low, b["l"])
        stop = nselib.to_tick(low - tick, tick, "down")
        if (lvl - low) / lvl * 100 > depth_max:
            return dict(base, state="failed", trigger=None, entry=None, stop=stop, bar=b["hm"],
                        why="broke %s %.2f at %s and ran %.1f%% under it: a real breakdown, not a trap" % (
                            name, lvl, today[i]["hm"], (lvl - low) / lvl * 100))
        if j > i and b["c"] > lvl:
            age = len(today) - 1 - j
            entry = nselib.to_tick(b["c"], tick, "nearest")
            stop = min(stop, nselib.to_tick(entry * (1 - float(p["trap_min_stop_pct"]) / 100.0), tick, "down"))
            return dict(base, state="triggered" if age < int(p["fresh_bars"]) else "stale",
                        trigger=nselib.to_tick(lvl, tick, "up"), entry=entry, stop=stop, bar=b["hm"], bars_ago=age,
                        why="closed under %s %.2f at %s on %s volume, then back above it at %s (%.2f); trap low %.2f" % (
                            name, lvl, today[i]["hm"], "light" if weak else "heavy", b["hm"], b["c"], low))
    if len(today) - 1 - i < window:
        return dict(base, state="forming", trigger=nselib.to_tick(lvl + tick, tick, "up"), entry=None,
                    stop=nselib.to_tick(low - tick, tick, "down"), bar=today[-1]["hm"],
                    why="closed under %s %.2f at %s on %s volume; a trap if it closes back above it within %d bars" % (
                        name, lvl, today[i]["hm"], "light" if weak else "heavy", window))
    return dict(base, state="failed", trigger=None, entry=None, stop=nselib.to_tick(low - tick, tick, "down"),
                bar=today[-1]["hm"], why="closed under %s %.2f at %s and stayed under it for %d bars: the break held" % (
                    name, lvl, today[i]["hm"], window))


# ---- order blocks and liquidity ---------------------------------------------
# An order block is the last down bar before a strong move up that breaks the
# recent swing high. The idea traders attach to it: large buyers filled there,
# and price often comes back to that zone before carrying on. A liquidity
# level is a price where stop orders cluster: yesterday's high and low, the
# opening range, and today's swing highs and lows. A "sweep" is a dip through
# such a level that closes back above it.
#
# These are our own mechanical definitions, written to be tested. Nobody
# can see where big orders sit from 5-minute candles; the backtest is what
# says whether the zone matters.


def _swings(bars_, side, width=2):
    """Prices of swing highs (side "h") or lows (side "l"): a bar beating `width` bars either side."""
    out = []
    for i in range(width, len(bars_) - width):
        x = bars_[i][side]
        near = bars_[i - width:i] + bars_[i + 1:i + 1 + width]
        if (side == "h" and all(x > b["h"] for b in near)) or (side == "l" and all(x < b["l"] for b in near)):
            out.append(x)
    return out


def liquidity(today, history=None, p=None):
    """Liquidity levels known at the last closed bar: yesterday's high/low, the opening range, today's swings."""
    p = p or DEFAULTS
    prev_day = []
    if history:
        last_d = history[-1]["d"]
        prev_day = [b for b in history if b["d"] == last_d]
    end = _hm_add("09:15", int(p["or_minutes"]))
    rng = [b for b in today if b["hm"] < end]
    above, below = [], []
    if prev_day:
        above.append(("prev_high", max(b["h"] for b in prev_day)))
        below.append(("prev_low", min(b["l"] for b in prev_day)))
    if rng and len(today) > len(rng):
        above.append(("or_high", max(b["h"] for b in rng)))
        below.append(("or_low", min(b["l"] for b in rng)))
    above += [("swing_high", x) for x in _swings(today, "h")]
    below += [("swing_low", x) for x in _swings(today, "l")]
    return {"highs": above, "lows": below}


def _blocks(today, p, history):
    """Bullish order blocks in today's closed bars, each found at the bar that confirms it."""
    n_imp, swing = int(p["ob_impulse_bars"]), int(p["ob_swing_bars"])
    out = []
    for i in range(len(today) - 1):
        b, nxt = today[i], today[i + 1]
        if b["c"] >= b["o"] or nxt["c"] <= nxt["o"]:
            continue                       # the LAST down bar, followed by an up bar
        prior_hi = max(x["h"] for x in today[max(0, i - swing):i + 1])
        atr_ = B.atr((history or [])[-30:] + today[:i + 1], 14)
        for k in range(i + 1, min(len(today), i + 1 + n_imp)):
            seg = today[i + 1:k + 1]
            if any(x["c"] < b["l"] for x in seg):
                break
            if today[k]["c"] > prior_hi and today[k]["c"] - b["h"] >= p["ob_impulse_atr"] * atr_:
                base = today[1:k + 1] or today[:1]
                avg_v = sum(x["v"] for x in base) / len(base)
                vol_x = max(x["v"] for x in seg) / avg_v if avg_v else None   # an index has no volume
                if vol_x is not None and vol_x < p["ob_volume_mult"]:
                    break
                pools = liquidity(today[:i + 1], history, p)["lows"]
                lo_bars = today[max(0, i - 2):i + 1]
                swept = [(name, lvl) for name, lvl in pools
                         if min(x["l"] for x in lo_bars) < lvl <= max(x["c"] for x in lo_bars + [today[k]])]
                out.append({"i": i, "k": k, "lo": b["l"], "hi": b["h"], "bar": b["hm"],
                            "confirmed": today[k]["hm"], "impulse_atr": round((today[k]["c"] - b["h"]) / atr_, 1),
                            "volume_x": round(vol_x, 1) if vol_x is not None else None,
                            "swept": max(swept, key=lambda s: s[1]) if swept else None})
                break
    return out


def _walk_block(ob, today, p, tick):
    """What happened to one block after it was confirmed: (state, trigger bar index, stop) ."""
    touched, low_since = None, None
    for j in range(ob["k"] + 1, len(today)):
        b = today[j]
        if b["c"] < ob["lo"]:
            return "failed", j, None
        if touched is None:
            if j - ob["k"] > int(p["ob_max_bars"]):
                return "expired", j, None
            if b["l"] <= ob["hi"]:
                touched, low_since = j, b["l"]
        else:
            low_since = min(low_since, b["l"])
        if touched is not None and b["c"] > ob["hi"] and b["c"] > b["o"]:
            return "triggered", j, nselib.to_tick(min(low_since, ob["lo"]) - tick, tick, "down")
    return ("retesting" if touched is not None else "waiting"), None, None


def order_block(today, p, tick, history=None):
    """Order-block retest: price comes back into the last down bar before a strong move up, then closes back above it."""
    if len(today) < 4:
        return None
    blocks = _blocks(today, p, history)
    if p.get("ob_need_sweep"):
        blocks = [ob for ob in blocks if ob["swept"]]
    if not blocks:
        return None
    best = None
    for ob in blocks:
        state, j, stop = _walk_block(ob, today, p, tick)
        rank = {"triggered": 0, "retesting": 1, "waiting": 1, "failed": 2, "expired": 3}[state]
        key = (rank, -(j if j is not None else ob["k"]))
        if best is None or key < best[0]:
            best = (key, ob, state, j, stop)
    _, ob, state, j, stop = best
    if state == "expired":
        return None
    zone = [ob["lo"], ob["hi"]]
    swept = ("; its low swept %s %.2f" % (ob["swept"][0], ob["swept"][1])) if ob["swept"] else ""
    base = {"setup": "ob", "zone": zone, "ob_bar": ob["bar"], "confirmed": ob["confirmed"],
            "impulse_atr": ob["impulse_atr"], "volume_x": ob["volume_x"],
            "swept": ob["swept"][1] if ob["swept"] else None, "swept_level": ob["swept"][0] if ob["swept"] else None,
            "stop_rule": "ob-low"}
    desc = "order block %.2f to %.2f (the %s bar; move of %.1f ATR%s, broke structure at %s%s)" % (
        ob["lo"], ob["hi"], ob["bar"], ob["impulse_atr"],
        "" if ob["volume_x"] is None else ", volume %.1fx" % ob["volume_x"], ob["confirmed"], swept)
    if state == "failed":
        return dict(base, state="failed", trigger=None, entry=None, stop=None, bar=today[j]["hm"],
                    why="%s; closed under it at %s" % (desc, today[j]["hm"]))
    if state == "triggered":
        entry = nselib.to_tick(today[j]["c"], tick, "nearest")
        above = [lvl for _, lvl in liquidity(today[:j + 1], history, p)["highs"] if lvl > entry]
        age = len(today) - 1 - j
        return dict(base, state="triggered" if age < int(p["fresh_bars"]) else "stale",
                    trigger=nselib.to_tick(ob["hi"], tick, "up"), entry=entry, stop=stop, bar=today[j]["hm"],
                    bars_ago=age, liquidity_target=min(above) if above else None,
                    why="%s; retested and closed %.2f back above it at %s%s" % (
                        desc, today[j]["c"], today[j]["hm"],
                        "; next liquidity above %.2f" % min(above) if above else ""))
    return dict(base, state="forming", trigger=nselib.to_tick(ob["hi"] + tick, tick, "up"), entry=None,
                stop=nselib.to_tick(ob["lo"] - tick, tick, "down"), bar=today[-1]["hm"],
                why="%s; %s" % (desc, "price is in the zone, waiting for a close above %.2f" % ob["hi"]
                                if state == "retesting" else "waiting for price to come back to it"))


DETECTORS = {"orb": orb, "flag": flag, "bounce": bounce, "bear_trap": bear_trap, "ob": order_block}

# ---- bearish setups, for put (PE) ideas only ----------------------------------
# The cash-equity skills are long only. A put buyer wants the opposite
# patterns, so these run the same detectors on a mirror image of the bars:
# every price p becomes K/p, which turns rises into falls and highs into lows
# while keeping percentage moves about the same. The answer is mapped back.

BEAR_OF = {"orb_down": "orb", "bear_flag": "flag", "fade": "bounce", "bull_trap": "bear_trap", "ob_down": "ob"}
TRAP_LEVEL = {"or_low": ("or_high", "the opening-range high"), "prev_low": ("prev_high", "yesterday's high")}


def _mirror_bars(bars_, k):
    return [dict(b, o=k / b["o"], h=k / b["l"], l=k / b["h"], c=k / b["c"]) for b in bars_]


def _bear(name, today, p, tick, history=None):
    if not today:
        return None
    k = today[0]["o"] ** 2
    r = DETECTORS[BEAR_OF[name]](_mirror_bars(today, k), p, 1e-9, _mirror_bars(history or [], k))
    if not r:
        return None
    back = lambda x, how: None if x is None else nselib.to_tick(k / x, tick, how)  # noqa: E731
    out = {"setup": name, "state": r["state"], "bar": r["bar"], "side": "short",
           "trigger": back(r["trigger"], "down"), "entry": back(r["entry"], "nearest"),
           "stop": back(r["stop"], "up"), "stop_rule": r["stop_rule"]}
    if r["state"] == "forming" and out["trigger"] is not None:
        out["trigger"] = nselib.to_tick(out["trigger"] - tick, tick, "down")  # a close one tick under the level
    for key in ("volume_ok", "bars_ago", "weak_break", "break_bar"):
        if key in r:
            out[key] = r[key]
    if name == "orb_down":
        out["or_high"], out["or_low"] = k / r["or_low"], k / r["or_high"]
        last = today[-1]["c"]
        out["why"] = {
            "forming": "inside the opening range %.2f to %.2f" % (out["or_low"], out["or_high"]),
            "failed": "closed over the opening-range high %.2f at %s before any breakdown" % (out["or_high"], r["bar"]),
        }.get(r["state"], "closed %.2f under the opening-range low %.2f at %s%s" % (
            out["entry"] or last, out["or_low"], r["bar"], "" if r.get("volume_ok", True) else " (weak volume)"))
    elif name == "bear_flag":
        top, bottom = k / r["pole"][0], k / r["pole"][1]
        out["pole"] = [top, bottom]
        out["why"] = "fall %.2f to %.2f (%.1f%%), then a short bounce%s" % (
            top, bottom, (top - bottom) / top * 100,
            "; closed %.2f under the bounce's low" % out["entry"] if r["state"] == "triggered" else " so far")
    elif name == "bull_trap":
        lvl = nselib.to_tick(k / r["level"], tick, "nearest")
        out["level"] = lvl
        out["level_key"], out["level_name"] = TRAP_LEVEL[r["level_key"]]
        out["stop_rule"] = "trap-high"
        vol = "light" if r.get("weak_break") else "heavy"
        out["why"] = {
            "forming": "closed over %s %.2f at %s on %s volume; a trap if it closes back under it within %d bars" % (
                out["level_name"], lvl, r["break_bar"], vol, int(p["trap_max_bars"])),
            "failed": "broke over %s %.2f at %s and kept going: the break held, not a trap" % (
                out["level_name"], lvl, r["break_bar"]),
        }.get(r["state"], "closed over %s %.2f at %s on %s volume, then back under it at %s (%.2f); stop over the trap high at %.2f" % (
            out["level_name"], lvl, r["break_bar"], vol, r["bar"], out["entry"] or 0, out["stop"]))
    elif name == "ob_down":
        z = [k / r["zone"][1], k / r["zone"][0]]
        out["zone"] = z
        for key in ("ob_bar", "confirmed", "impulse_atr", "volume_x", "swept_level"):
            out[key] = r.get(key)
        out["swept"] = back(r.get("swept"), "nearest")
        out["liquidity_target"] = back(r.get("liquidity_target"), "nearest")
        tail = {"failed": "closed over it at %s" % r["bar"],
                "forming": "waiting for price to come back up to it, then a close under %.2f" % z[0],
                }.get(r["state"], "retested and closed %.2f back under it at %s" % (out["entry"] or 0, r["bar"]))
        out["why"] = "bearish order block %.2f to %.2f (the last up bar before a strong fall, %s ATR)%s; %s" % (
            z[0], z[1], r.get("impulse_atr"),
            "; its high swept %s %.2f" % (r["swept_level"], out["swept"]) if out["swept"] else "", tail)
    else:  # fade
        closes = [b["c"] for b in (history or [])] + [b["c"] for b in today]
        rsi_now = B.rsi(closes, int(p["rsi_len"]))
        out["why"] = ("RSI(%d) went over %d, then %s closed %.2f under the prior bar's low" % (
            int(p["rsi_len"]), 100 - int(p["rsi_oversold"]), r["bar"], out["entry"])
            if r["state"] == "triggered" else
            "RSI(%d) %.1f, overbought; waiting for a close under %.2f" % (
                int(p["rsi_len"]), rsi_now or 0, out["trigger"]))
    return out


def orb_down(today, p, tick, history=None):
    """Opening-range breakdown: a close under the low of the first or_minutes."""
    return _bear("orb_down", today, p, tick, history)


def bear_flag(today, p, tick, history=None):
    """Bear flag: a sharp fall, a short weak bounce, then a close under the bounce's low."""
    return _bear("bear_flag", today, p, tick, history)


def ob_down(today, p, tick, history=None):
    """Bearish order block: price rallies back into the last up bar before a strong fall, then closes back under it."""
    return _bear("ob_down", today, p, tick, history)


def fade(today, p, tick, history=None):
    """Overbought fade: RSI over 70 in the last few bars, then a close under the prior bar's low."""
    return _bear("fade", today, p, tick, history)


def bull_trap(today, p, tick, history=None):
    """Bull trap: a close over the opening-range high or yesterday's high that closes back under it
    within a few bars. Bearish: a put (PE) idea, or a short if you ever allow shorting."""
    return _bear("bull_trap", today, p, tick, history)


# Setups under test: never in the default scan; ask for them by name (edge.py --setups orb5, scan --setups orb5).
EXPERIMENTAL = {"orb5": orb5}

BEAR_DETECTORS = {"orb_down": orb_down, "bear_flag": bear_flag, "fade": fade, "bull_trap": bull_trap,
                  "ob_down": ob_down}


def detect(today, p, tick, history=None, which=None, bearish=False):
    """Setups in today's closed bars: the long ones, plus the bearish mirrors when asked (for puts)."""
    table = dict(DETECTORS, **BEAR_DETECTORS) if bearish else DETECTORS
    if which:
        table = dict(table, **EXPERIMENTAL)
    out = []
    for name in (which or table):
        r = table[name](today, p, tick, history)
        if r:
            out.append(r)
    return out


# ---- market direction from order blocks and liquidity --------------------------

def _last_break(today, p, history):
    """The most recent structure break today: ("up", bar) from a bullish block, ("down", bar) from a bearish one."""
    k = today[0]["o"] ** 2
    ups = _blocks(today, p, history)
    downs = _blocks(_mirror_bars(today, k), p, _mirror_bars(history or [], k))
    last_up = max((b["k"] for b in ups), default=-1)
    last_dn = max((b["k"] for b in downs), default=-1)
    if last_up < 0 and last_dn < 0:
        return None, None
    return ("up", today[last_up]["hm"]) if last_up >= last_dn else ("down", today[last_dn]["hm"])


def _last_sweep(today, history, p, within=12):
    """Did price run yesterday's high or low (or the opening range) and close back inside in the last `within` bars?
    The latest one wins."""
    lv = liquidity(today, history, p)
    hi_lv = [x for x in lv["highs"] if x[0] in ("prev_high", "or_high")]
    lo_lv = [x for x in lv["lows"] if x[0] in ("prev_low", "or_low")]
    found = None
    for j, b in enumerate(today):
        if j < len(today) - within:
            continue
        for name, x in lo_lv:
            if name == "or_low" and b["hm"] < _hm_add("09:15", int(p["or_minutes"])):
                continue
            if b["l"] < x < b["c"]:
                found = ("up", name, x, b["hm"])
        for name, x in hi_lv:
            if name == "or_high" and b["hm"] < _hm_add("09:15", int(p["or_minutes"])):
                continue
            if b["h"] > x > b["c"]:
                found = ("down", name, x, b["hm"])
    return found


def bias(today, p, history=None):
    """Up, down or neutral for the rest of the session, read from closed bars only.

    Three votes: the latest structure break (a bullish or bearish order block),
    which side of VWAP price is on, and the latest liquidity sweep (a run of
    yesterday's high/low or the opening range that closed back inside, in
    the last hour). The direction is the side with more votes; it is "strong"
    when two or more agree and none disagree.
    """
    if len(today) < 4:
        return {"direction": "neutral", "strong": False, "score": 0, "votes": [],
                "why": "too early: fewer than 4 closed bars"}
    votes = []
    brk, at = _last_break(today, p, history)
    if brk:
        votes.append((1 if brk == "up" else -1, "structure broke %s at %s" % (brk, at)))
    vw = B.vwap(today) if sum(b["v"] for b in today) else sum((b["h"] + b["l"] + b["c"]) / 3.0 for b in today) / len(today)
    last = today[-1]["c"]
    if abs(last - vw) / vw > 0.0005:
        votes.append((1 if last > vw else -1, "price %.2f %s VWAP %.2f" % (last, "above" if last > vw else "below", vw)))
    sw = _last_sweep(today, history, p)
    if sw:
        votes.append((1 if sw[0] == "up" else -1, "swept %s %.2f at %s and closed back %s" % (
            sw[1], sw[2], sw[3], "above" if sw[0] == "up" else "below")))
    ups = sum(1 for v, _ in votes if v > 0)
    downs = sum(1 for v, _ in votes if v < 0)
    score = ups - downs
    direction = "up" if score > 0 else "down" if score < 0 else "neutral"
    strong = (ups >= 2 and not downs) or (downs >= 2 and not ups)
    return {"direction": direction, "strong": strong, "score": score, "votes": [w for _, w in votes],
            "why": "; ".join(w for _, w in votes) or "no structure break, sweep or clear VWAP side yet"}
