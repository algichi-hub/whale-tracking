import unittest,io,json,base64
from unittest.mock import MagicMock,Mock
from urllib.error import HTTPError
from whale_tracking.equity_recovery import audit,cursor_expiry,checked_quote,schema_preflight,HOUR
from whale_tracking.hyperdash_client import Incomplete,BudgetError
class RecoveryTests(unittest.TestCase):
    def test_internal_and_tail(self):
        r=audit([(0,1),(HOUR,2),(4*HOUR,3)],0,8*HOUR)
        self.assertEqual([x["kind"] for x in r["ranges"]],["internal","trailing"])
        self.assertEqual(r["ranges"][0]["start_time"],HOUR+1)
        self.assertFalse(r["coverage_verified"])
    def test_no_interpolation(self):
        self.assertEqual(audit([(0,1),(HOUR,2)],0,HOUR)["status"],"UNVERIFIED")
    def test_cursor_hint(self):
        token=base64.urlsafe_b64encode(json.dumps({"x":1797228635847}).encode()).decode().rstrip("=")+".sig"
        self.assertEqual(cursor_expiry(token,1797228635848)["status"],"POSSIBLY_EXPIRED")
        self.assertEqual(cursor_expiry("opaque",0)["status"],"UNKNOWN")
    def test_quote_rejection(self):
        for code in (400,403):
            q=Mock(side_effect=HTTPError("https://example.invalid",code,"bad",{},io.BytesIO(b'{"error":"invalid cursor"}')))
            with self.assertRaises(Incomplete) as cm:checked_quote("https://example.invalid/?cursor=secret-cursor&limit=5",q)
            self.assertIn(str(code),str(cm.exception))
            self.assertNotIn("secret-cursor",str(cm.exception))
            q.assert_called_once()
    def test_schema_missing(self):
        s=MagicMock()
        s.db.execute.return_value.fetchone.return_value=(None,)
        with self.assertRaisesRegex(BudgetError,"Missing whale.pipeline_runs"):schema_preflight(s)
    def test_permission_missing(self):
        s=MagicMock()
        s.db.execute.return_value.fetchone.side_effect=[("whale.pipeline_runs",),(False,)]
        with self.assertRaisesRegex(BudgetError,"Missing SELECT"):schema_preflight(s)

class ExhaustionTests(unittest.TestCase):
    def test_terminal_empty_suppresses_changed_limit(self):
        from whale_tracking.equity_recovery import classify_audit
        report=audit([(0,1),(4*HOUR,2)],0,4*HOUR)
        evidence=[dict(id=10,terminal=True,exact_range=True,start_time=1,end_time=4*HOUR-1,rows=0),
                  dict(id=12,terminal=True,exact_range=True,start_time=4*HOUR,end_time=4*HOUR,rows=1)]
        out=classify_audit(report,evidence,0,4*HOUR)
        self.assertEqual(out["pending_ranges"],[])
        self.assertEqual(out["status"],"COMPLETE_WITH_GAPS")
        self.assertFalse(out["coverage_verified"])
    def test_partial_overlap_not_reacquired(self):
        from whale_tracking.equity_recovery import subtract_ranges
        self.assertEqual(subtract_ranges(0,100,[(20,40),(35,60)]),[(0,19),(61,100)])
    def test_nonterminal_not_exhausted(self):
        from whale_tracking.equity_recovery import classify_audit
        report=audit([(0,1),(4*HOUR,2)],0,4*HOUR)
        out=classify_audit(report,[dict(id=9,terminal=False,exact_range=True,start_time=0,end_time=4*HOUR)],0,4*HOUR)
        self.assertTrue(out["pending_ranges"])
        self.assertFalse(out["acquisition_exhausted"])
    def test_admission(self):
        from whale_tracking.equity_recovery import select_wallets
        self.assertEqual(select_wallets(["a","b"],["b"],1),["b"])
        with self.assertRaises(ValueError):select_wallets(["a"],["b"],1)
        with self.assertRaises(ValueError):select_wallets(["a"],["a","a"],2)

    def test_existing_receipts_no_quote(self):
        from unittest.mock import patch
        from whale_tracking.equity_recovery import recover_wallet
        s=MagicMock()
        evidence=[dict(id=10,terminal=True,exact_range=True,start_time=1,end_time=4*HOUR-1,rows=0,credits_actual=10,credits_estimated=87),
                  dict(id=12,terminal=True,exact_range=True,start_time=4*HOUR,end_time=4*HOUR,rows=1,credits_actual=11,credits_estimated=112)]
        with patch("whale_tracking.equity_recovery.retained",return_value=([(0,1),(4*HOUR,2)],evidence)),patch("whale_tracking.full_enrichment.consumed",return_value=2432),patch("whale_tracking.equity_recovery.checked_quote") as q:
            r=recover_wallet(s,8,"a",4*HOUR,0,quote_only=True)
            self.assertEqual(r["plan"],[])
            self.assertEqual(r["receipt_credits"]["actual"],21)
            q.assert_not_called()
