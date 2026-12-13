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
