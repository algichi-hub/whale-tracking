import unittest
from unittest.mock import MagicMock,patch
from whale_tracking.consolidation import shadow,favorites_plan,local_scores
from whale_tracking.durable_pages import replay,continuation
from whale_tracking.hyperdash_client import Incomplete,BudgetError,request_spec
from whale_tracking.hyperdash_equity import MARIA,DAY
from whale_tracking.discipline import parse
T=1797066000000
class ConsolidationTests(unittest.TestCase):
    def test_shadow_no_approval_no_future(self):
        raw=dict(start=T-90*DAY,end=T,fills=[],portfolio=[],historical_position_margins=[],coverage_verified=False)
        r=shadow(raw,[(T-1,100),(T+1,200)],[dict(time=T+1)],{})
        self.assertEqual(r["equity_samples"],1)
        self.assertEqual(r["position_samples"],0)
        self.assertFalse(r["approved"])
        self.assertEqual(len(r["experimental"]),9)
        self.assertNotIn("hyperdash_equity_approved",raw)
    def test_favorites_only(self):
        inv=dict(snapshot_id=7,end_ms=T,wallets=[dict(address=MARIA,favorite=True),dict(address="0x"+"1"*40,protected=True)],policy=dict(enabled=True,cap=500))
        r=favorites_plan(inv,{"max_requests_per_run":60})
        self.assertEqual(len(r["wallets"]),1)
        self.assertEqual(r["authorized_requests"],0)
    def test_cursor_chain(self):
        initial={"start_time":T-DAY,"end_time":T,"limit":10}
        rows=[(1,"success",{"data":[],"has_more":True,"next_cursor":"a"},10,20),(2,"success",{"data":[],"has_more":False},10,20)]
        with patch("whale_tracking.durable_pages.receipt",side_effect=rows) as receipt:
            self.assertEqual([i for p,i in replay(MagicMock(),"completed_trades",MARIA,initial)],[1,2])
            self.assertEqual(receipt.call_args.args[2],request_spec("completed_trades",MARIA,{"limit":10,"cursor":"a"})[1])
    def test_missing_page_no_network(self):
        with patch("whale_tracking.durable_pages.receipt",return_value=None):
            with self.assertRaises(Incomplete):list(replay(MagicMock(),"completed_trades",MARIA,{"limit":10}))
    def test_cached_pages_not_new_budget(self):
        rows=[(1,"success",{"next_cursor":"a"},10,20),None,(2,"success",{"data":[]},10,20)]
        c=MagicMock(approved=True,halted=False)
        with patch("whale_tracking.durable_pages.receipt",side_effect=rows):
            self.assertEqual(len(list(replay(MagicMock(),"completed_trades",MARIA,{"limit":10},client=c,max_new=1,estimate=20))),2)
            c.page.assert_called_once()
    def test_repeated_cursor(self):
        row=(1,"success",{"next_cursor":"a"},10,20)
        with patch("whale_tracking.durable_pages.receipt",return_value=row):
            with self.assertRaises(Incomplete):list(replay(MagicMock(),"completed_trades",MARIA,{"limit":10}))
    def test_invalid_continuation(self):
        for payload in ({"has_more":True},{"has_more":False,"next_cursor":"a"},{"meta":{"sample":True}},{"truncated":True}):
            with self.assertRaises(Incomplete):continuation(payload)
    def test_risk_timestamp(self):
        e=parse({"data":[],"meta":{"input_at":1797105989551,"address":MARIA}},MARIA,"risk")
        self.assertEqual(e["time"],1797105989551)

    def test_local_scores_uses_analytics_view(self):
        a=MagicMock()
        a.execute.return_value.fetchall.return_value=[(MARIA,{"score":None,"provisional_points":71})]
        self.assertEqual(local_scores(a,T)[MARIA]["provisional_points"],71)
        sql,args=a.execute.call_args.args
        self.assertIn("whale.dashboard_kpis",sql)
        self.assertNotIn("whale.evaluation_results",sql)
        self.assertEqual(args,(T,))
