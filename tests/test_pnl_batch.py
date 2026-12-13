import unittest
from unittest.mock import Mock,patch
from whale_tracking.pnl_batch import window,scan,audit,inspect_page,DS
from whale_tracking.hyperdash_client import request_spec,BudgetError
from whale_tracking.trades_batch import budget_check
W="0x"+"1"*40
Q={"from":"2026-09-16","to":"2026-09-18"}
def row(day,e="100",p="0",f="0"):
    return dict(day=day,account_value=e,pnl=p,net_flows=f)
def page(rows,cursor=None):
    return dict(meta=dict(address=W,sample=False),data=rows,has_more=bool(cursor),next_cursor=cursor)
def ledger(i,p):return (i,"success",p,15,440)
class PnlBatchTests(unittest.TestCase):
    def test_depth_and_baseline(self):
        w=window(1797105600000,88,1797146500000)
        self.assertEqual(w["query"]["from"],"2026-09-14")
        self.assertEqual(w["query"]["to"],"2026-12-11")
        self.assertEqual(w["outside_access"],["2026-09-14"])
        safe=window(1797105600000,87,1797146500000)
        self.assertEqual(safe["query"]["from"],"2026-09-15")
        self.assertTrue(safe["baseline_accessible"])
        self.assertEqual(w["maximum_admissible_depth"],87)
        self.assertFalse(w["baseline_accessible"])
    def test_terminal_gap(self):
        with patch("whale_tracking.pnl_batch.receipt",return_value=ledger(1,page([row("2026-09-16")]))):
            s=scan(Mock(),W,Q)
        self.assertEqual(s["status"],"COMPLETE_WITH_GAPS")
        self.assertEqual(len(s["missing"]),2)
    def test_multipage_replay(self):
        pages={request_spec(DS,W,Q)[1]:ledger(1,page([row("2026-09-16")],"opaque")),request_spec(DS,W,{"cursor":"opaque"})[1]:ledger(2,page([row("2026-09-16"),row("2026-09-17"),row("2026-09-18")]))}
        with patch("whale_tracking.pnl_batch.receipt",side_effect=lambda st,ds,h:pages.get(h)):
            s=scan(Mock(),W,Q)
        self.assertEqual(s["status"],"ACQUISITION_EXHAUSTED")
        self.assertEqual(audit(s,Q)["row_reconciliation"],0)
        self.assertEqual(s["duplicates"],1)
    def test_negative_equity(self):
        a,b,d,n,c=inspect_page(page([row("2026-09-16","-1")]),W,Q,1)
        self.assertEqual(len(b),1)
        self.assertEqual(len(a),0)
    def test_flow_identity(self):
        with patch("whale_tracking.pnl_batch.receipt",return_value=ledger(1,page([row("2026-09-16"),row("2026-09-17","120","10","10"),row("2026-09-18","130","0","0")]))):
            s=scan(Mock(),W,Q)
        self.assertEqual(audit(s,Q)["flow_mismatches"],[dict(day="2026-09-18",residual="10")])
    def test_missing_flow_not_zero(self):
        with patch("whale_tracking.pnl_batch.receipt",return_value=ledger(1,page([row("2026-09-16"),row("2026-09-17","110","10",None)]))):
            s=scan(Mock(),W,Q)
        self.assertEqual(len(audit(s,Q)["unverifiable_days"]),2)
    def test_wrong_wallet(self):
        with self.assertRaises(ValueError):inspect_page(page([]),"0x"+"2"*40,Q,1)
    def test_conflicting_day(self):
        with self.assertRaises(ValueError):inspect_page(page([row("2026-09-16"),row("2026-09-16","101")]),W,Q,1)
    def test_budget(self):
        with self.assertRaises(BudgetError):budget_check(100,20,90,11,120,30,30)
    def test_unreconciled_receipt(self):
        with patch("whale_tracking.pnl_batch.receipt",side_effect=BudgetError("Unreconciled")):
            with self.assertRaises(BudgetError):scan(Mock(),W,Q)
