"""Stocks in play: opening relative volume, the 5-minute ORB, the edge report's in-play filter and ATR stops,
news tone and catalysts, the brief's news and in-play gates, and the daily-goal calculator."""

import datetime as dt
import json
import os
import unittest
from unittest import mock

from _load import ROOT, load
import synth

edge = load("nse-backtest", "edge")
nw = load("nse-news", "news")
goal = load("nse-budget", "goal")
brief = load("nse-brief", "brief")
import bars as B  # noqa: E402
import inplay as IP  # noqa: E402
import nselib  # noqa: E402
import setups as S  # noqa: E402

ANN = os.path.join(ROOT, "tests", "fixtures", "nse-announcements.xml")
BSE = os.path.join(ROOT, "tests", "fixtures", "bse-announcements.json")


def sessions(n=20, boost_last=1.0, seed=3):
    rows = synth.history(n, 1000.0, seed=seed)
    last = rows[-1]
    first = last[0]
    rows[-1] = [(first[0], first[1], first[2], first[3], first[4], int(first[5] * boost_last))] + last[1:]
    return B.sessions(B.parse(synth.csv(rows))), synth.days(n)


def bar(d, hm, o, h, l, c, v=1000):
    return {"t": "%s %s" % (d, hm), "d": d, "hm": hm, "o": o, "h": h, "l": l, "c": c, "v": v}


class InPlay(unittest.TestCase):
    def test_open_rvol_gap_and_atr(self):
        days, dates = sessions(20, boost_last=5.0)
        st = IP.stats(days, dates[-1])
        self.assertGreater(st["open_rvol"], 3.0)
        self.assertIsNotNone(st["gap_pct"])
        self.assertGreater(st["atr_daily"], 0)
        self.assertIn(st["first_bars"], ("up", "down", "flat"))

    def test_needs_history(self):
        days, dates = sessions(4)
        st = IP.stats(days, dates[-1])
        self.assertIsNone(st["open_rvol"])
        self.assertIsNone(st["atr_daily"])

    def test_rank_top_and_min(self):
        rows = {"A": {"open_rvol": 3.0}, "B": {"open_rvol": 0.8}, "C": {"open_rvol": 1.5}, "D": {"open_rvol": None}}
        self.assertEqual(IP.rank(rows, {"inplay_top": 5}), ["A", "C"])
        self.assertEqual(IP.rank(rows, {"inplay_top": 1}), ["A"])


class Orb5(unittest.TestCase):
    p = S.params({})

    def test_green_first_bar_then_breakout(self):
        d = "2026-11-27"
        today = [bar(d, "09:15", 100, 101, 99.5, 100.8), bar(d, "09:20", 100.8, 101.5, 100.6, 101.3, 3000)]
        r = S.orb5(today, self.p, 0.05)
        self.assertEqual((r["setup"], r["state"], r["stop_rule"]), ("orb5", "triggered", "or-low"))
        self.assertLess(r["stop"], 99.5)

    def test_red_first_bar_means_no_long(self):
        d = "2026-11-27"
        today = [bar(d, "09:15", 100, 101, 99.5, 99.7), bar(d, "09:20", 99.7, 101.5, 99.6, 101.3)]
        self.assertEqual(S.orb5(today, self.p, 0.05)["state"], "failed")

    def test_not_in_the_default_scan(self):
        self.assertNotIn("orb5", S.DETECTORS)
        d = "2026-11-27"
        today = [bar(d, "09:15", 100, 101, 99.5, 100.8), bar(d, "09:20", 100.8, 101.5, 100.6, 101.3)]
        self.assertTrue(any(h["setup"] == "orb5" for h in S.detect(today, self.p, 0.05, [], ["orb5"])))


class EdgeInPlay(unittest.TestCase):
    def test_in_play_ranks_by_day(self):
        ranks = {"2026-11-27": [(4.0, "A"), (2.0, "B"), (0.9, "C")]}
        self.assertTrue(edge.in_play(ranks, "2026-11-27", "B", 2, 1.0))
        self.assertFalse(edge.in_play(ranks, "2026-11-27", "B", 1, 1.0))
        self.assertFalse(edge.in_play(ranks, "2026-11-27", "C", 5, 1.0))
        self.assertFalse(edge.in_play(ranks, "2026-11-28", "A", 5, 1.0))

    def test_atr_stop(self):
        s = {"entry": 100.0, "stop": 98.0, "atr_d": 4.0}
        self.assertEqual(edge.stop_for(s, "long", "setup", 0.05), 98.0)
        self.assertAlmostEqual(edge.stop_for(s, "long", "atr0.25", 0.05), 99.0)
        self.assertIsNone(edge.stop_for(dict(s, atr_d=None), "long", "atr0.1", 0.05))

    def test_no_target_holds_to_flat(self):
        d = "2026-11-27"
        sess = [bar(d, "09:30", 100, 101, 99.5, 100.5), bar(d, "10:00", 100.5, 120, 100.2, 119),
                bar(d, "15:10", 119, 119, 119, 119)]
        out, px, at = edge.play(sess, 1, 100.5, 99, None, "long", "15:10", 0.0)
        self.assertEqual((out, px, at), ("flat", 119, "15:10"))


class NewsTone(unittest.TestCase):
    def test_tones(self):
        self.assertEqual(nw.tone_of("Bagging of order worth Rs 500 crore"), "positive")
        self.assertEqual(nw.tone_of("Credit rating downgrade by CRISIL"), "negative")
        self.assertEqual(nw.tone_of("Credit rating upgrade by ICRA"), "positive")
        self.assertEqual(nw.tone_of("Resignation of Chief Financial Officer"), "negative")
        self.assertEqual(nw.tone_of("Revocation of pledge by promoter"), "positive")
        self.assertEqual(nw.tone_of("USFDA warning letter for Unit II"), "negative")
        self.assertEqual(nw.tone_of("Financial results for the quarter ended September 2026"), "unknown")
        self.assertEqual(nw.tone_of("Something", "regulator"), "negative")

    def test_sessions(self):
        cfg = {"holidays": ["2026-12-25"]}
        self.assertEqual(nw.session_of(dt.datetime(2026, 11, 27, 8, 0), cfg), ("pre-open", "2026-11-27"))
        self.assertEqual(nw.session_of(dt.datetime(2026, 11, 27, 11, 0), cfg), ("market hours", "2026-11-27"))
        self.assertEqual(nw.session_of(dt.datetime(2026, 11, 27, 16, 0), cfg), ("after close", "2026-11-30"))
        self.assertEqual(nw.session_of(dt.datetime(2026, 12, 24, 17, 0), cfg), ("after close", "2026-12-28"))

    def test_catalysts_since_last_close(self):
        with open(ANN, encoding="utf-8") as fh:
            items = nw.nse_items(fh.read())
        with open(BSE, encoding="utf-8") as fh:
            items += nw.bse_items(json.load(fh))
        rows, since = nw.catalysts(items, dt.datetime(2026, 11, 28, 8, 30))
        self.assertEqual(since, dt.datetime(2026, 11, 27, 15, 30))
        self.assertTrue(rows)
        self.assertTrue(all(r["time"] >= "2026-11-27 15:30" for r in rows))
        self.assertEqual(rows[0]["tone"], "positive")
        self.assertEqual(rows[0]["symbol"], "INFY")


class BriefGates(unittest.TestCase):
    def test_negative_filing_blocks_and_positive_scores(self):
        base = {"state": "triggered", "reward_risk_net": 2, "volume_ok": True, "verdict": "PASS"}
        self.assertGreater(brief.score(dict(base, news=["x"], news_tone="positive")),
                           brief.score(dict(base, news=["x"], news_tone="unknown")))
        self.assertGreater(brief.score(dict(base, open_rvol=3.0)), brief.score(dict(base, open_rvol=0.9)))

    def test_run_blocks_on_negative_filing(self):
        row = {"symbol": "INFY", "setup": "orb", "state": "triggered", "verdict": "PASS", "blocks": [],
               "reward_risk_net": 2}
        flags = {"INFY": [{"tag": "management", "tone": "negative", "session": "market hours",
                           "subject": "Resignation of CFO"}]}
        with mock.patch.object(brief.scan, "run", return_value={"hits": [dict(row, why="", last=1, entry=1)],
                                                                 "scanned": 1, "skipped": []}), \
             mock.patch.object(brief, "candle_files", return_value=(["INFY.csv"], {})), \
             mock.patch.object(brief.B, "load", return_value=[]), \
             mock.patch.object(brief, "plan_hit", return_value=dict(row)), \
             mock.patch.object(brief, "filings_today", return_value=(flags, None)), \
             mock.patch.object(brief.nselib, "journal", return_value={"trades": []}):
            now = nselib.market.now_ist("2026-11-27 10:00")
            cfg = json.load(open(os.path.join(ROOT, "nse-setup", "config.example.json"), encoding="utf-8"))
            b = brief.run(cfg, "2026-11-27", "10:00", now, runs=0)
        r = b["top"][0]
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertEqual(r["news_tone"], "negative")
        self.assertTrue(any("negative filing" in x for x in r["blocks"]))


class Goal(unittest.TestCase):
    def test_twenty_thousand_hundred_a_day(self):
        g = goal.goal(20000, 100, "zerodha")
        self.assertAlmostEqual(g["charges_per_trade"], 21.3, delta=0.5)
        self.assertAlmostEqual(g["return_needed_pct_per_year"], 122.5, delta=0.1)
        self.assertAlmostEqual(g["net_expectancy_needed_r"], 0.5)
        self.assertGreater(goal.goal(20000, 100, "groww")["charges_per_trade"], g["charges_per_trade"] * 2)
        self.assertIn("Not financial advice", goal.describe(g))


if __name__ == "__main__":
    unittest.main()
