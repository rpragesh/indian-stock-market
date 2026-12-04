"""Bull and bear traps: the detectors, how they flow through scan -> exit -> budget -> risk, and nse-trap."""

import io
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout

from _load import load

scan = load("nse-scanner", "scan")
ex = load("nse-exit", "exit")
bud = load("nse-budget", "size")
rk = load("nse-risk", "check")
tm = load("nse-timemachine", "timemachine")
opt = load("nse-options", "options")
trap = load("nse-trap", "trap")
import bars as B  # noqa: E402
import nselib  # noqa: E402
import setups as S  # noqa: E402
from nselib import market  # noqa: E402

DAY = "2026-11-27"


def bar(hm, o, h, l, c, v=100000, d=DAY):
    return {"t": "%s %s" % (d, hm), "d": d, "hm": hm, "o": o, "h": h, "l": l, "c": c, "v": v}


# opening range 09:15-09:25: high 1010, low 995
OR = [("09:15", 1000, 1010, 998, 1005), ("09:20", 1005, 1008, 996, 1000), ("09:25", 1000, 1004, 995, 1002)]


def day(rest, d=DAY):
    return [bar(*x, d=d) for x in OR + rest]


class BearTrap(unittest.TestCase):
    def setUp(self):
        self.p = S.params({})

    def test_break_then_reclaim_of_the_opening_range_low(self):
        bars_ = day([("09:30", 1002, 1003, 997, 998),
                     ("09:35", 998, 999, 991.5, 993, 60000),     # closes under 995 on light volume
                     ("09:40", 993, 996, 992, 994),
                     ("09:45", 994, 1001, 993.5, 1000.2)])        # back above 995: the trap springs
        r = S.bear_trap(bars_[:-1], self.p, 0.05)
        self.assertEqual((r["state"], r["trigger"], r["stop"]), ("forming", 995.05, 991.45))
        r = S.bear_trap(bars_, self.p, 0.05)
        self.assertEqual(r["state"], "triggered")
        self.assertEqual((r["level_key"], r["level"], r["break_bar"], r["bar"]), ("or_low", 995, "09:35", "09:45"))
        self.assertEqual((r["entry"], r["stop"], r["stop_rule"]), (1000.2, 991.45, "trap-low"))
        self.assertTrue(r["weak_break"])
        self.assertTrue(r["volume_ok"])
        self.assertIn("back above", r["why"])

    def test_stale_after_fresh_bars(self):
        rest = [("09:30", 1002, 1003, 997, 998), ("09:35", 998, 999, 992, 993), ("09:40", 993, 1001, 992, 1000)]
        rest += [("09:%d" % m, 1000, 1002, 999, 1001) for m in (45, 50, 55)]
        self.assertEqual(S.bear_trap(day(rest), self.p, 0.05)["state"], "stale")

    def test_break_that_holds_has_failed(self):
        rest = [("09:30", 1002, 1003, 997, 998), ("09:35", 998, 999, 992, 993)]
        rest += [("09:%d" % m, 993, 994, 991, 992) for m in (40, 45, 50)]
        r = S.bear_trap(day(rest), self.p, 0.05)
        self.assertEqual(r["state"], "failed")
        self.assertIn("held", r["why"])

    def test_deep_break_is_a_real_breakdown(self):
        rest = [("09:30", 1002, 1003, 997, 998), ("09:35", 998, 999, 980, 982), ("09:40", 982, 1000, 981, 999)]
        r = S.bear_trap(day(rest), self.p, 0.05)
        self.assertEqual(r["state"], "failed")
        self.assertIn("real breakdown", r["why"])

    def test_yesterdays_low_and_gap_downs(self):
        prev = [bar("15:20", 1000, 1001, 990, 991, d="2026-11-26")]
        # opens under yesterday's low 990, never closes above it first: no break of that level to trap
        gap = [bar("09:15", 985, 988, 983, 986), bar("09:20", 986, 988, 984, 987), bar("09:25", 987, 989, 985, 988),
               bar("09:30", 988, 989, 986.5, 987)]
        self.assertIsNone(S.bear_trap(gap, self.p, 0.05, prev))
        # yesterday's low 999 sits above today's range low 995: break it after the range, then reclaim it
        prev = [bar("15:20", 1003, 1004, 999, 1002, d="2026-11-26")]
        up = day([("09:30", 1002, 1003, 1000, 1001), ("09:35", 1001, 1001.5, 997, 998),
                  ("09:40", 998, 1001, 997.5, 1000.5)])
        r = S.bear_trap(up, self.p, 0.05, prev)
        self.assertEqual((r["level_key"], r["level"], r["state"]), ("prev_low", 999, "triggered"))
        self.assertEqual(r["stop"], 996.95)
        self.assertIn("yesterday's low", r["why"])

    def test_min_stop_pct_widens_the_stop(self):
        bars_ = day([("09:30", 1002, 1003, 997, 998), ("09:35", 998, 999, 994, 994.5),
                     ("09:40", 994.5, 997, 994.2, 996)])
        self.assertEqual(S.bear_trap(bars_, self.p, 0.05)["stop"], 993.95)
        wide = S.params({"setups": {"trap_min_stop_pct": 0.5}})
        self.assertEqual(S.bear_trap(bars_, wide, 0.05)["stop"], 991.0)   # 996 x 0.995 = 991.02, down a tick

    def test_nothing_before_the_range_is_done(self):
        self.assertIsNone(S.bear_trap(day([])[:2], self.p, 0.05))


class BullTrap(unittest.TestCase):
    def test_break_over_the_high_then_back_under(self):
        bars_ = day([("09:30", 1002, 1006, 1001, 1005),
                     ("09:35", 1005, 1014, 1004, 1012, 400000),   # closes over 1010 on heavy volume
                     ("09:40", 1012, 1013, 1005, 1006)])           # back under: trapped longs
        r = S.bull_trap(bars_, S.params({}), 0.05)
        self.assertEqual((r["setup"], r["side"], r["state"]), ("bull_trap", "short", "triggered"))
        self.assertEqual((r["level_key"], r["level"], r["entry"]), ("or_high", 1010, 1006))
        self.assertEqual((r["stop"], r["stop_rule"]), (1014.05, "trap-high"))
        self.assertFalse(r["weak_break"])
        self.assertIn("back under", r["why"])

    def test_bull_trap_is_not_a_cash_setup(self):
        bars_ = day([("09:30", 1002, 1006, 1001, 1005), ("09:35", 1005, 1014, 1004, 1012),
                     ("09:40", 1012, 1013, 1005, 1006)])
        names = [h["setup"] for h in S.detect(bars_, S.params({}), 0.05)]
        self.assertNotIn("bull_trap", names)
        self.assertIn("bull_trap", [h["setup"] for h in S.detect(bars_, S.params({}), 0.05, bearish=True)])
        self.assertIn("bull_trap", opt.BEARISH)
        self.assertIn("bear_trap", opt.BULLISH)


def write_csv(path, sessions):
    with open(path, "w") as fh:
        fh.write("time,open,high,low,close,volume\n")
        for s in sessions:
            for b in s:
                fh.write("%s,%s,%s,%s,%s,%s\n" % (b["t"], b["o"], b["h"], b["l"], b["c"], b["v"]))


def trap_day(d, base=1000.0):
    """A whole session with a bear trap on the opening-range low at 09:35-09:45, then a drift up."""
    k = base / 1000.0
    rows = [("09:15", 1000, 1010, 998, 1005), ("09:20", 1005, 1008, 996, 1000), ("09:25", 1000, 1004, 995, 1002),
            ("09:30", 1002, 1003, 997, 998), ("09:35", 998, 999, 988, 990, 60000), ("09:40", 990, 994, 989, 993),
            ("09:45", 993, 1001, 992.5, 1000)]
    price = 1000
    t = 9 * 60 + 50
    while t < 15 * 60 + 30:
        rows.append(("%02d:%02d" % divmod(t, 60), price, price + 2.5, price - 1, price + 2))
        price += 2
        t += 5
    return [bar(r[0], *[round(x * k, 2) for x in r[1:5]], v=(r[5] if len(r) > 5 else 200000), d=d) for r in rows]


class Flow(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old = nselib.NSE_DIR
        nselib.NSE_DIR = self.dir
        os.makedirs(nselib.path("candles"))
        self.dates = ["2026-11-25", "2026-11-26", "2026-11-27"]
        write_csv(nselib.path("candles", "TESTCO.csv"), [trap_day(d) for d in self.dates])
        self.cfg = market.load_config(None)
        self.cfg.update(paper_capital_inr=20000, max_loss_per_trade_inr=200, min_day_turnover_inr=0)

    def tearDown(self):
        nselib.NSE_DIR = self.old
        shutil.rmtree(self.dir)

    def test_scan_exit_budget_risk(self):
        res = scan.run(self.cfg, [nselib.path("candles", "TESTCO.csv")], "2026-11-27", "09:50")
        h = [x for x in res["hits"] if x["setup"] == "bear_trap"][0]
        self.assertEqual((h["state"], h["entry"], h["stop"]), ("triggered", 1000, 987.95))
        self.assertIn("--setup bear_trap", h["next"])
        now = market.now_ist("2026-11-27 09:50")
        p = ex.make_plan(self.cfg, "TESTCO", h["entry"], "price:%.2f" % h["stop"], "3R", now=now, setup="bear_trap")
        self.assertEqual((p["stop"], p["target"], p["side"]), (987.95, 1036.15, "BUY"))
        o = bud.size(self.cfg, p, nselib.journal(), now)
        self.assertGreater(o["qty"], 0)
        self.assertLessEqual(o["max_loss_net"], 200)
        self.assertEqual(rk.check(self.cfg, o, nselib.journal(), now)["verdict"], "PASS")

    def test_time_machine_finds_past_traps(self):
        days = B.sessions(B.load(nselib.path("candles", "TESTCO.csv")))
        plan = {"setup": "bear_trap", "date": "2026-11-27", "flat_by": "15:10"}
        rows = tm.history(plan, days, self.cfg, 3.0)
        self.assertEqual([r["date"] for r in rows], ["2026-11-25", "2026-11-26"])
        self.assertTrue(all(r["outcome"] == "target" for r in rows))

    def test_backtest_charges_and_outcomes(self):
        res = trap.backtest(self.cfg, [nselib.path("candles", "TESTCO.csv")], ["bear_trap", "bull_trap"], 3.0)
        s = res["by_setup"]["bear_trap"]
        self.assertEqual((s["fired"], s["taken"], s["targets"]), (2, 2, 2))   # the first day has no "yesterday"
        t = [x for x in res["trades"] if x["setup"] == "bear_trap"][0]
        self.assertEqual((t["entry"], t["stop"], t["outcome"], t["r"]), (1000, 987.95, "target", 3.0))
        self.assertLess(t["net_inr"], (t["target"] - t["entry"]) * t["qty"])   # charges come off
        self.assertEqual(res["by_setup"]["bull_trap"]["fired"], 0)

    def test_short_side_pnl_is_mirrored(self):
        self.assertGreater(trap.net(self.cfg, 1000, 990, 5, "short"), 0)
        self.assertLess(trap.net(self.cfg, 1000, 990, 5, "long"), 0)
        self.assertEqual(trap.play([bar("10:00", 0, 0, 0, 100), bar("10:05", 100, 106, 99, 105)], 1, 100, 105, 85,
                                   "short", "15:10")[0], "stop")

    def test_cli(self):
        for args in (["scan", "--date", "2026-11-27", "--at", "09:50"], ["backtest", "--target", "3R"]):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(trap.main(args), 0)
            self.assertIn("Not financial advice", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(trap.main(["backtest", "--setups", "nope"]), 2)


if __name__ == "__main__":
    unittest.main()
