import unittest
from whale_tracking.full_enrichment_checks import historical_coverage,guard_history,guard_url,summarize
from whale_tracking.full_enrichment import specs,run,DAY
from test_full_enrichment import W,T,store

class HistoryGuardTests(unittest.TestCase):
    def test_depth_includes_l1(self):
        for route,w,ds,q,multi in specs([W[0]],T,depth=14):
            if ds.startswith("l1_"):
                self.assertGreaterEqual(q["start_time"],T-14*DAY)
    def test_coverage_requested_not_certified(self):
        q={"start_time":T-7*DAY,"end_time":T-1}
        c=historical_coverage("equity_history",q,T,88)
        self.assertEqual(c["outside_request_ms"],[[T-88*DAY,T-7*DAY]])
        self.assertFalse(c["coverage_verified"])
    def test_rolling_guard_l1(self):
        with self.assertRaises(ValueError):
            guard_history("l1_updateLeverage",{"start_time":T-90*DAY},T)
    def test_rolling_guard_continuation(self):
        with self.assertRaises(ValueError):
            guard_url("https://example.invalid/?start_time="+str(T-90*DAY),T)
    def test_single_dataset_pilot(self):
        with self.assertRaises(ValueError):
            run(store(),8,execute=True,pilot=True,selected=["risk","equity_history"])
    def test_summary_unknown_not_zero(self):
        r=summarize([dict(dataset="risk",replay=False,ceiling=None,quote_error={"http_status":403})])
        self.assertEqual(r["risk"]["unquoted"],1)
        self.assertEqual(r["risk"]["errors"][0]["http_status"],403)
