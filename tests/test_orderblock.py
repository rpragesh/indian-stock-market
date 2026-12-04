"""Order blocks, liquidity levels and the bias: the detectors, the scanner hook and nse-orderblock's backtests."""

import io
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout

from _load import load

scan = load("nse-scanner", "scan")
ob = load("nse-orderblock", "orderblock")
import setups as S  # noqa: E402

DAY, PREV = "2026-11-27", "2026-11-26"


def bar(hm, o, h, l, c, v=100000, d=DAY):
    return {"t": "%s %s" % (d, hm), "d": d, "hm": hm, "o": o, "h": h, "l": l, "c": c, "v": v}


def hm(k):
    t = 9 * 60 + 15 + 5 * k
    return "%02d:%02d" % divmod(t, 60)


def flat(n, px, start=0, d=DAY):
    return [bar(hm(start + i), px, px + 1, px - 1, px + (0.2 if i % 2 else -0.2), d=d) for i in range(n)]


def setup_day():
    """Quiet bars, a down bar at 10:00 (the block 994-1000), a strong move up, a pullback, a close back above."""
    b = flat(9, 1000)                                                  # 09:15-09:55
    b.append(bar(hm(9), 1000, 1000, 994, 995))                         # 10:00 the last down bar
    b.append(bar(hm(10), 995, 1004, 995, 1003, 300000))                # 10:05 up
    b.append(bar(hm(11), 1003, 1012, 1002, 1011, 300000))              # 10:10 breaks structure by > 1.5 ATR
    b.append(bar(hm(12), 1011, 1013, 1006, 1007))                      # 10:15 drifting back
    b.append(bar(hm(13), 1007, 1008, 999, 1000))                       # 10:20 into the block (high 1000)
    b.append(bar(hm(14), 1000, 1004, 998, 1003))                       # 10:25 closes back above: triggered
    return b


class Detector(unittest.TestCase):
    def setUp(self):
        self.p = S.params({})
        self.prev = flat(75, 1000, d=PREV)

    def test_block_found_then_retested(self):
        day = setup_day()
        r = S.order_block(day[:12], self.p, 0.05, self.prev)
        self.assertEqual((r["state"], r["zone"], r["ob_bar"]), ("forming", [994, 1000], "10:00"))
        self.assertEqual((r["trigger"], r["stop"]), (1000.05, 993.95))
        r = S.order_block(day, self.p, 0.05, self.prev)
        self.assertEqual(r["state"], "triggered")
        self.assertEqual((r["entry"], r["stop"], r["bar"], r["stop_rule"]), (1003, 993.95, "10:25", "ob-low"))
        self.assertIn("order block 994.00 to 1000.00", r["why"])
        self.assertEqual(r["liquidity_target"], 1013)        # the swing high made on the way up

    def test_close_through_the_block_fails_it(self):
        day = setup_day()[:13] + [bar(hm(13), 1007, 1008, 990, 991)]
        self.assertEqual(S.order_block(day, self.p, 0.05, self.prev)["state"], "failed")

    def test_no_block_without_a_strong_move(self):
        self.assertIsNone(S.order_block(flat(20, 1000), self.p, 0.05, self.prev))

    def test_bearish_mirror(self):
        k = 1000.0 ** 2
        mirror = [dict(b, o=k / b["o"], h=k / b["l"], l=k / b["h"], c=k / b["c"]) for b in setup_day()]
        r = S.ob_down(mirror, self.p, 0.05, [dict(b, o=k / b["o"], h=k / b["l"], l=k / b["h"], c=k / b["c"])
                                             for b in self.prev])
        self.assertEqual((r["state"], r["side"]), ("triggered", "short"))
        self.assertGreater(r["stop"], r["entry"])
        self.assertLess(r["liquidity_target"], r["entry"])

    def test_scanner_and_bias(self):
        hits = S.detect(setup_day(), self.p, 0.05, self.prev, which=["ob"])
        self.assertEqual(hits[0]["setup"], "ob")
        self.assertIn("ob", scan.SETUP_RANK)
        b = S.bias(setup_day(), self.p, self.prev)
        self.assertEqual(b["direction"], "up")
        self.assertIn("structure broke up", b["why"])


class Strategy(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        prev = flat(75, 1000, d=PREV)
        today = setup_day()
        today += [bar(hm(15 + i), 1003 + i, 1005 + i, 1002 + i, 1004 + i) for i in range(60)]   # runs up into 15:25
        with open(os.path.join(self.dir, "TEST.csv"), "w") as fh:
            fh.write("time,open,high,low,close,volume\n")
            for b in prev + today:
                fh.write("%s,%s,%s,%s,%s,%s\n" % (b["t"], b["o"], b["h"], b["l"], b["c"], b["v"]))
        self.cfg = {"broker": "groww", "paper_capital_inr": 50000, "max_loss_per_trade_inr": 500,
                    "max_position_pct": 50, "min_reward_risk": 1.5, "max_trades_per_day": 3,
                    "max_open_positions": 2, "max_daily_loss_inr": 1500, "tick_size": 0.05,
                    "no_entries_before": "09:30", "no_entries_after": "14:45", "exit_buffer_minutes": 10,
                    "square_off_time": "15:20", "holidays": [],
                    "market_open": "09:15", "market_close": "15:30", "product": "intraday", "exchange": "NSE"}

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_backtest_takes_the_retest_and_counts_charges(self):
        data = ob.load_all(self.dir)
        res = ob.backtest(self.cfg, data, "3R")
        v = res["variants"]["long/none"]
        self.assertEqual(v["taken"], 1)
        t = v["trades"][0]
        self.assertEqual((t["bar"], t["entry"], t["stop"], t["outcome"]), ("10:25", 1003, 993.95, "target"))
        self.assertLessEqual(t["qty"] * t["entry"], 25000)                # 50% of ₹50,000
        gross = (t["exit"] - t["entry"]) * t["qty"]
        self.assertLess(t["net_inr"], gross)                              # charges came off

    def test_bias_test_and_cli(self):
        data = ob.load_all(self.dir)
        res = ob.bias_test(self.cfg, data)
        self.assertGreater(res["stocks_all"]["calls"], 0)
        buf = io.StringIO()
        with redirect_stdout(buf):
            ob.main(["scan", "--dir", self.dir, "--date", DAY, "--at", "10:30"])
        self.assertIn("TEST", buf.getvalue())
        self.assertIn("Not financial advice", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
