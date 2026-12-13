import unittest
from decimal import Decimal
from unittest.mock import Mock,patch
from whale_tracking.equity_quality import analyze,quality,normalized_rows,IntegrityError
from whale_tracking.equity_batch import inspect,next_queries
from whale_tracking.hyperdash_equity import parse_page

def row(t,v):return dict(time=t,account_value=v)
class QualityTests(unittest.TestCase):
    def test_signed_receipt(self):
        a=analyze(dict(data=[row(1,"-705844.061284"),row(2,"10")]),0,3,110)
        self.assertEqual(a["raw_count"],2)
        self.assertEqual(a["accepted_count"],1)
        self.assertEqual(a["quarantined_count"],1)
        self.assertEqual(a["observed"][0],(1,Decimal("-705844.061284")))
        self.assertEqual(normalized_rows(a["observed"]),[(2,Decimal("10"))])
        self.assertEqual(a["issues"][0]["receipt_id"],110)
    def test_strict_parser_unchanged(self):
        with self.assertRaises(ValueError):parse_page([row(1,"-1")],0,2)
    def test_malformed_and_range(self):
        a=analyze([row(1,"NaN"),row(5,"1"),row(None,"1")],0,2,110)
        self.assertEqual([x["code"] for x in a["issues"]],["INVALID_EQUITY","TIMESTAMP_OUTSIDE_RANGE","INVALID_TIMESTAMP"])
    def test_conflict_global(self):
        with self.assertRaises(IntegrityError):analyze([row(1,"-1"),row(1,"2")],0,2,110)
    def test_signed_prefix_no_repurchase(self):
        a=analyze([row(0,"-1"),row(1,"2")],0,3,110)
        ev=[dict(id=110,rows=2,exact_range=True,start_time=0,end_time=3,last_ms=1,terminal=False,issues=a["issues"],raw_count=2,accepted_count=1)]
        r=inspect(a["observed"],ev,0,3)
        self.assertEqual(r["pending_ranges"],[(2,3)])
        self.assertEqual(quality(ev)["kpi_status"],"BLOCKED")
    def test_malformed_wallet_isolated(self):
        e=dict(id=110,rows=0,exact_range=True,start_time=0,end_time=3,last_ms=None,terminal=True,malformed_count=1)
        r=inspect([], [e],0,3)
        self.assertEqual(r["status"],"DATA_QUALITY_ERROR")
        self.assertEqual(next_queries(r,0,3,90),[])
    def test_quarantine_reconciliation(self):
        a=analyze([row(i,"-1" if i<187 else "1") for i in range(2112)],0,2111,110)
        self.assertEqual(a["raw_count"],2112)
        self.assertEqual(a["accepted_count"],1925)
        self.assertEqual(a["quarantined_count"],187)
