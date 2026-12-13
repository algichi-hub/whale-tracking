import unittest
from unittest.mock import Mock,patch
from whale_tracking.trades_batch import *
from whale_tracking.hyperdash_client import request_spec
W="0x"+"1"*40
Q=query(100,200)
def page(q,rows,cursor=None):
    return dict(meta=dict(address=W,sample=False,start_time=q["start_time"],end_time=q["end_time"]),data=rows,has_more=bool(cursor),next_cursor=cursor)
def trade(i,t):
    return dict(trade_id=str(i),coin="xyz:NVDA",side="long",open_time=90,close_time=t,net_pnl="5",fees="1",funding_pnl="-1")
def receipt_row(i,p):
    return (i,"success",p,45+4*len(p["data"]),445)
class Extended(unittest.TestCase):
    def test_split_replay_and_overlap(self):
        a,b=split(Q)
        pages={request_spec(DATASET,W,Q)[1]:receipt_row(210,page(Q,[trade(1,120)],"opaque")),
               request_spec(DATASET,W,a)[1]:receipt_row(211,page(a,[trade(1,120)])),
               request_spec(DATASET,W,b)[1]:receipt_row(212,page(b,[trade(2,170)]))}
        with patch("whale_tracking.trades_batch.receipt",side_effect=lambda st,ds,h:pages.get(h)):
            s=scan(Mock(),W,Q,{(100,200)})
        r=report(W,s,root=Q)
        self.assertEqual(r["status"],"ACQUISITION_EXHAUSTED")
        self.assertEqual(r["duplicate_rows"],1)
        self.assertEqual(r["row_reconciliation"],0)
        self.assertEqual(r["billing"]["difference"],0)
        self.assertEqual(r["opened_before_window"],2)
    def test_split_persisted_before_first_child(self):
        with patch("whale_tracking.trades_batch.receipt",side_effect=lambda st,ds,h:receipt_row(210,page(Q,[],"opaque")) if h==request_spec(DATASET,W,Q)[1] else None):
            s=scan(Mock(),W,Q,{(100,200)})
        self.assertEqual([x["params"] for x in s["pending"]],list(split(Q)))
    def test_budget_all_three(self):
        budget_check(100,20,90,10,110,30,20)
        for caps in [(109,30,20),(110,29,20),(110,30,19)]:
            with self.assertRaises(BudgetError):budget_check(100,20,90,10,*caps)
    def test_cursor_isolation(self):
        x=dict(params={"cursor":"secret"},ceiling=None,diagnostic={"http_status":400})
        self.assertTrue(can_isolate([x]))
        self.assertFalse(can_isolate([dict(x,params=Q)]))
        self.assertFalse(can_isolate([dict(x,diagnostic={"http_status":403})]))
    def test_redaction(self):
        d=quote_diagnostic(Incomplete('{"http_status":400,"body":"bad secret"}'),{"cursor":"secret"})
        self.assertEqual(d["body"],"bad [REDACTED]")
    def test_empty_terminal_vs_pending(self):
        with patch("whale_tracking.trades_batch.receipt",return_value=receipt_row(1,page(Q,[]))):
            self.assertEqual(report(W,scan(Mock(),W,Q))["activity_status"],"NO_CLOSED_TRADES_RETURNED")
        with patch("whale_tracking.trades_batch.receipt",return_value=None):
            self.assertEqual(report(W,scan(Mock(),W,Q))["activity_status"],"INCOMPLETE_SCOPE")
    def test_billing_mismatch_reported(self):
        with patch("whale_tracking.trades_batch.receipt",return_value=(1,"success",page(Q,[trade(1,120)]),50,445)):
            self.assertEqual(report(W,scan(Mock(),W,Q))["billing"]["difference"],1)
