"""nse-backtest: fills with slippage, the edge statistics, the verdict, and the Yahoo parser."""

import json
import unittest

from _load import load

edge = load("nse-backtest", "edge")
fetch = load("nse-backtest", "fetch")


def bar(hm, o, h, l, c):
    return {"t": "2026-11-27 " + hm, "d": "2026-11-27", "hm": hm, "o": o, "h": h, "l": l, "c": c, "v": 1000}


class Play(unittest.TestCase):
    def test_gap_through_stop_fills_at_open_less_slippage(self):
        sess = [bar("09:30", 100, 101, 99.5, 100.5), bar("09:35", 98, 98.5, 97.5, 98)]
        out, px, at = edge.play(sess, 1, 100.5, 99, 103, "long", "15:10", 0.001)
        self.assertEqual((out, at), ("stop", "09:35"))
        self.assertAlmostEqual(px, 98 * 0.999)

    def test_target_is_a_limit_fill(self):
        sess = [bar("09:30", 100, 101, 99.5, 100.5), bar("09:35", 100.5, 103.5, 100.2, 103)]
        self.assertEqual(edge.play(sess, 1, 100.5, 99, 103, "long", "15:10", 0.001), ("target", 103, "09:35"))

    def test_flat_fills_worse_than_the_close(self):
        sess = [bar("09:30", 100, 101, 99.5, 100.5), bar("15:05", 100.5, 101, 100.2, 101), bar("15:10", 101, 101, 101, 101)]
        out, px, at = edge.play(sess, 1, 100.5, 99, 110, "long", "15:10", 0.001)
        self.assertEqual((out, at), ("flat", "15:10"))
        self.assertAlmostEqual(px, 101 * 0.999)


class Stats(unittest.TestCase):
    def trades(self, nets):
        return [{"net": n, "r": n / 100.0, "gross": n + 10, "charges": 10, "date": "2026-11-%02d" % (i + 1),
                 "bar": "10:00", "outcome": "stop" if n < 0 else "target"} for i, n in enumerate(nets)]

    def test_expectancy_profit_factor_drawdown(self):
        s = edge.stats(self.trades([200, -100, -100, 300]))
        self.assertEqual(s["n"], 4)
        self.assertEqual(s["win_pct"], 50.0)
        self.assertAlmostEqual(s["exp_r"], 0.75)
        self.assertEqual(s["pf"], 2.5)
        self.assertEqual(s["max_dd"], 200)

    def test_verdict(self):
        good = edge.stats(self.trades([200, -100] * 80))
        bad = edge.stats(self.trades([100, -100] * 80))
        self.assertEqual(edge.verdict(good, good, 150), "PASS")
        self.assertEqual(edge.verdict(good, bad, 150), "FAIL")
        self.assertEqual(edge.verdict(good, edge.stats(self.trades([200])), 150), "TOO FEW")


class Yahoo(unittest.TestCase):
    def test_parses_to_ist_and_drops_gaps_and_out_of_hours(self):
        # 03:45 UTC = 09:15 IST; 03:50 UTC has a gap; 10:00 UTC = 15:30 IST is after the close
        payload = {"chart": {"result": [{"timestamp": [1764215100, 1764215400, 1764237600],
                                         "indicators": {"quote": [{"open": [10, None, 12], "high": [11, 1, 13],
                                                                   "low": [9, 1, 11], "close": [10.5, 1, 12.5],
                                                                   "volume": [100, 1, 5]}]}}]}}
        orig = fetch.get
        fetch.get = lambda url, tries=4: json.dumps(payload).encode()
        try:
            rows = fetch.yahoo("INFY", "5m", "60d")
        finally:
            fetch.get = orig
        self.assertEqual(rows, [("2025-11-27 09:15", 10, 11, 9, 10.5, 100)])


if __name__ == "__main__":
    unittest.main()
