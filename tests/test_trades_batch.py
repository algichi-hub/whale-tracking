import unittest
from unittest.mock import patch,Mock
from whale_tracking.trades_batch import analyze,scan,split,query,report,DATASET
from whale_tracking.hyperdash_client import request_spec,BudgetError
W="0x"+"1"*40
Q=query(100,200)
def trade(i=1):
    return dict(trade_id=str(i),coin="BTC",side="long",open_time=90,close_time=150,net_pnl="5",fees="1",funding_pnl="-1")
def page(rows,cursor=None,q=Q):
    return dict(data=rows,meta=dict(address=W,sample=False,start_time=q["start_time"],end_time=q["end_time"]),has_more=bool(cursor),next_cursor=cursor)
def ledger(payload,id=191):return (id,"success",payload,109,445)
class TradesBatchTests(unittest.TestCase):
    def test_terminal_replay(self):
        with patch("whale_tracking.trades_batch.receipt",return_value=ledger(page([trade()]))):
            s=scan(Mock(),W,Q)
        self.assertEqual(s["status"],"ACQUISITION_EXHAUSTED")
        self.assertEqual(s["pending"],[])
        self.assertEqual(report(W,s)["credits_actual"],109)
    def test_missing_cursor_page(self):
        with patch("whale_tracking.trades_batch.receipt",side_effect=[ledger(page([trade()],"opaque")),None,None,None]):
            s=scan(Mock(),W,Q)
        self.assertEqual(s["pending"][0]["params"],dict(limit=100,cursor="opaque"))
        self.assertEqual(s["status"],"PARTIAL")
    def test_split(self):
        a,b=split(Q)
        self.assertEqual(a["end_time"]+1,b["start_time"])
        self.assertEqual((a["start_time"],b["end_time"]),(100,200))
    def test_empty_terminal(self):
        with patch("whale_tracking.trades_batch.receipt",return_value=ledger(page([]))):
            self.assertEqual(scan(Mock(),W,Q)["status"],"EMPTY_UNCERTIFIED")
    def test_quarantine(self):
        a=analyze(page([trade(),dict(coin="BTC")]),W,Q,191)
        self.assertEqual(len(a["rows"]),1)
        self.assertEqual(a["issues"][0]["row_number"],2)
    def test_conflict(self):
        t=trade();u=dict(t,net_pnl="6")
        with self.assertRaises(ValueError):analyze(page([t,u]),W,Q,191)
    def test_duplicate(self):
        a=analyze(page([trade(),trade()]),W,Q,191)
        self.assertEqual(a["duplicates"],1)
    def test_wrong_range(self):
        with self.assertRaises(ValueError):analyze(page([],q=query(101,200)),W,Q,191)
    def test_unknown_charge(self):
        with patch("whale_tracking.trades_batch.receipt",side_effect=BudgetError("Unreconciled")):
            with self.assertRaises(BudgetError):scan(Mock(),W,Q)
