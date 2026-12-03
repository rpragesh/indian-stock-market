"""runlog and the dashboard's data builder."""

import json
import os
import shutil
import tempfile
import unittest

from _load import ROOT, load

brief = load("nse-brief", "brief")
build = load("dashboard", "build")
import nselib  # noqa: E402
import runlog  # noqa: E402
from nselib import market  # noqa: E402

FX = os.path.join(ROOT, "tests", "fixtures")


class Dashboard(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old = nselib.NSE_DIR
        nselib.NSE_DIR = self.dir
        with open(os.path.join(ROOT, "nse-setup", "config.example.json"), encoding="utf-8") as fh:
            self.cfg = json.load(fh)
        self.cfg.update(broker="groww", paper_capital_inr=20000)
        nselib.write_json(nselib.path("config.json"), self.cfg)
        os.makedirs(nselib.path("candles"))
        shutil.copy(os.path.join(FX, "INFY-5m-2026-11-26-27.csv"), nselib.path("candles", "INFY.csv"))
        shutil.copy(os.path.join(FX, "NIFTY-5m-2026-11-27.csv"), nselib.path("candles", "NIFTY.csv"))

    def tearDown(self):
        nselib.NSE_DIR = self.old
        shutil.rmtree(self.dir)

    def test_event_line(self):
        now = market.now_ist("2026-11-27 10:05")
        runlog.event("nse-entry", "entered", "infy", "flag above 1176.45", now=now)
        with open(nselib.path("runs", "2026-11-27", "events.jsonl"), encoding="utf-8") as fh:
            row = json.loads(fh.readline())
        self.assertEqual(row, {"time": "10:05", "skill": "nse-entry", "symbol": "INFY", "event": "entered",
                               "detail": "flag above 1176.45"})
        with self.assertRaises(ValueError):
            runlog.event("nse-entry", "bought", now=now)

    def test_live_day_from_runs_and_journal(self):
        now = market.now_ist("2026-11-27 11:00")
        b = brief.run(self.cfg, "2026-11-27", "11:00", now, runs=0, with_news=False)
        p = runlog.save_brief(b, "3R")
        self.assertTrue(p.endswith(os.path.join("2026-11-27", "1100-brief.json")))
        runlog.event("nse-exit", "exited", "INFY", "flat by 15:10", time="15:10", date="2026-11-27")
        nselib.save_journal({"trades": [{"id": 1, "date": "2026-11-27", "opened_at": "2026-11-27 11:25",
                                         "symbol": "INFY", "qty": 8, "entry": 1179.3, "stop": 1166.65,
                                         "target": 1205.85, "status": "closed", "exit": 1189.0,
                                         "exit_reason": "flat", "closed_at": "2026-11-27 15:10",
                                         "gross_pnl": 77.6, "charges": 25.75, "net_pnl": 51.85,
                                         "broker_account": "secret"}]})
        d = build.build()
        self.assertEqual(len(d["days"]), 1)
        day = d["days"][0]
        s = day["scenarios"][0]
        self.assertEqual(s["key"], "live")
        self.assertEqual(s["net_pnl"], 51.85)
        self.assertEqual(len(s["checks"]), 1)
        self.assertEqual(s["events"][0]["step"], "market_check")
        self.assertEqual(s["events"][-1]["step"], "paper_sell")
        self.assertIn("INFY", day["candles"])
        self.assertNotIn("secret", json.dumps(d))
        self.assertNotIn("broker", day["limits"])

    def test_older_days_keep_only_pnl(self):
        for d in ("2026-11-26", "2026-11-27", "2026-11-30"):
            nselib.write_json(nselib.path("log", d + ".json"), {
                "schema": "nse-paper-log/1", "date": d, "mode": "replay",
                "scenarios": {"x": {"target_rule": "3R", "net_pnl": 5, "charges": 1, "events": [],
                                    "candidates": [{"symbol": "INFY", "setup": "flag", "check": "10:00"}],
                                    "trades": [{"symbol": "INFY", "net_pnl": 5, "entry_price": 1}]}}})
        days = build.build(full_days=2)["days"]
        self.assertEqual([d.get("summary_only", False) for d in days], [True, False, False])
        self.assertEqual(days[0]["scenarios"][0]["trades"], [{"symbol": "INFY", "net_pnl": 5}])
        self.assertNotIn("candles", days[0])

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl")
    def test_seal_round_trip(self):
        seal = load("dashboard", "seal")
        src, out, key = (os.path.join(self.dir, n) for n in ("d.json", "d.enc", "key"))
        with open(src, "w") as fh:
            fh.write('{"days":[]}')
        with open(key, "w") as fh:
            fh.write("k" * 64 + "\n")
        seal.seal(src, out, key)
        with open(out, "rb") as fh:
            self.assertTrue(fh.read(8) == b"Salted__")
        self.assertEqual(seal.unseal(out, key), b'{"days":[]}')

    def test_candles_pack_round_trip(self):
        bars = [["09:15", 1096.3, 1097.0, 1082.3, 1087.9], ["09:20", 1087.8, 1087.8, 1080.2, 1081.5],
                ["15:25", 165.05, 165.1, 165.0, 165.05]]
        self.assertEqual(build.unpack(build.pack(bars)), bars)

    def test_day_log_schema(self):
        log = {"schema": "nse-paper-log/1", "date": "2026-11-27", "mode": "replay", "capital": 20000,
               "scenarios": {"whatif_3R": {"target_rule": "3R", "net_pnl": 10, "charges": 5, "trades": [],
                                           "candidates": [{"symbol": "INFY", "setup": "flag", "check": "10:00"}],
                                           "events": [{"time": "10:00", "skill": "nse-risk", "step": "verdict",
                                                       "symbol": "INFY", "verdict": "BLOCK",
                                                       "blocks": ["reward:risk: 1.2 after charges"]}]}}}
        nselib.write_json(nselib.path("log", "2026-11-27.json"), log)
        os.makedirs(nselib.path("runs", "2026-11-27"))   # a replay's runs are not read twice
        day = build.build()["days"][0]
        self.assertEqual([s["key"] for s in day["scenarios"]], ["whatif_3R"])
        # the candidate's own log lines are left for the page to rebuild
        self.assertEqual(day["scenarios"][0]["events"], [])
        ev = build.norm_event(log["scenarios"]["whatif_3R"]["events"][0])
        self.assertEqual((ev["verdict"], ev["text"]), ("BLOCK", "BLOCK: reward:risk: 1.2 after charges"))


if __name__ == "__main__":
    unittest.main()
