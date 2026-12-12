import io,unittest
from datetime import date
from urllib.error import HTTPError
from unittest.mock import patch,Mock
from whale_tracking.full_quote_diagnostics import diagnostics,intervals,error_details,DAY
from whale_tracking.full_enrichment import run
from test_full_enrichment import store,W,T

class QuoteDiagnosticsTests(unittest.TestCase):
    def test_http_body(self):
        exc=HTTPError("https://example.invalid",403,"Forbidden",{"X-Request-Id":"abc"},io.BytesIO(b'{"error":"history_depth"}'))
        r=error_details(exc)
        self.assertEqual(r["http_status"],403)
        self.assertEqual(r["json"]["error"],"history_depth")
        self.assertEqual(r["X-Request-Id"],"abc")
    def test_secret_redacted(self):
        exc=HTTPError("https://example.invalid",403,"Forbidden",{},io.BytesIO(b'{"error":"secret-test"}'))
        with patch.dict("os.environ",{"HYPERDASH_API_KEY":"secret-test"}):
            self.assertNotIn("secret-test",str(error_details(exc)))
    def test_probe_matrix(self):
        q=Mock(return_value=10)
        r=diagnostics(W[0],T,q)
        self.assertEqual(len(r),24)
        self.assertEqual(q.call_count,24)
        self.assertEqual(sum(x["position"]=="oldest" for x in r),3)
    def test_equity_segments(self):
        r=list(intervals("equity_history",T,90,7))
        self.assertEqual(len(r),13)
        self.assertEqual(sum(x["limit"] for x in r),2160)
        self.assertEqual(r[0]["start_time"],T-90*DAY)
        self.assertEqual(r[-1]["end_time"],T-1)
        for a,b in zip(r,r[1:]):self.assertEqual(a["end_time"]+1,b["start_time"])
    def test_calendar_baseline(self):
        r=list(intervals("pnl_calendar",T,90,7))
        self.assertEqual(sum((date.fromisoformat(x["to"])-date.fromisoformat(x["from"])).days+1 for x in r),91)
    def test_selected_no_network(self):
        with patch("whale_tracking.full_enrichment.receipt",return_value=None),patch("whale_tracking.full_enrichment.quote") as q:
            r=run(store(),7,selected=["risk"])
            self.assertEqual(len(r["plan"]),1)
            self.assertEqual(r["plan"][0]["dataset"],"risk")
            q.assert_not_called()
    def test_unknown_selection(self):
        with self.assertRaises(ValueError):run(store(),7,selected=["pnl90d"])
    def test_diagnostic_execution_conflict(self):
        with self.assertRaises(ValueError):run(store(),7,execute=True,diagnose=True)
    def test_segmented_plan(self):
        with patch("whale_tracking.full_enrichment.receipt",return_value=None):
            r=run(store(),7,selected=["equity_history"],depth=14,segment=7)
            self.assertEqual(len(r["plan"]),2)
            self.assertEqual(sum(x["params"]["limit"] for x in r["plan"]),336)
    def test_partial_quote_blocks_execution(self):
        from whale_tracking.hyperdash_client import BudgetError
        with patch("whale_tracking.full_enrichment.receipt",return_value=None),patch("whale_tracking.full_enrichment.quote",side_effect=BudgetError("denied")),patch("whale_tracking.full_enrichment.PaidClient") as c:
            with self.assertRaises(BudgetError):run(store(450000),7,execute=True,monthly_cap=450000,selected=["equity_history"])
            c.assert_not_called()
