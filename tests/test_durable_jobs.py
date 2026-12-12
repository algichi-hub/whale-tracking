import unittest
from contextlib import nullcontext
from unittest.mock import MagicMock,patch
from whale_tracking.durable_pages import job_pages,identity,open_job,adapter_pages
from whale_tracking.hyperdash_client import BudgetError,Incomplete,PaidClient
W="0x"+"1"*40
Q={"start_time":100,"end_time":200,"limit":10}
T={"start":100,"end":200}
J=identity("completed_trades",W,"completed_trades",T)
P1={"data":[],"has_more":True,"next_cursor":"a"}
P2={"data":[],"has_more":False,"next_cursor":None}
R1=(1,"success",P1,10,20)
R2=(2,"success",P2,10,20)
class DurableJobsTests(unittest.TestCase):
    def setUp(self):
        self.store=MagicMock()
        self.client=MagicMock(approved=False,halted=False,max_pages=1)
        self.lock=patch("whale_tracking.durable_pages.job_lock",return_value=nullcontext())
        self.job=patch("whale_tracking.durable_pages.open_job",return_value=(J,Q))
        self.events=patch("whale_tracking.durable_pages.event")
        for p in (self.lock,self.job,self.events):self.addCleanup(p.stop)
        self.lock.start();self.job.start();self.event=self.events.start()
    def pages(self,cap=40):
        return job_pages(self.store,self.client,"completed_trades",W,"completed_trades",T,Q,20,credit_cap=cap)
    def test_interruption_before_ack(self):
        with patch("whale_tracking.durable_pages.receipt",return_value=R1):
            g=self.pages();self.assertEqual(next(g),P1);g.close()
            self.event.assert_not_called()
            self.client.page.assert_not_called()
    def test_resume_after_ack(self):
        with patch("whale_tracking.durable_pages.receipt",side_effect=[R1,None]):
            g=self.pages();next(g)
            with self.assertRaises(Incomplete):next(g)
            self.assertEqual(self.event.call_count,1)
        self.event.reset_mock()
        with patch("whale_tracking.durable_pages.receipt",side_effect=[R1,R2]):
            self.assertEqual(list(self.pages()),[P1,P2])
            self.assertEqual(self.event.call_args.args[2],"terminal")
            self.assertEqual(self.event.call_args.args[4]["credits"],20)
            self.client.page.assert_not_called()
    def test_accumulated_budget_after_restart(self):
        self.client.approved=True
        with patch("whale_tracking.durable_pages.receipt",side_effect=[R1,None]):
            with self.assertRaises(BudgetError):list(self.pages(20))
            self.client.page.assert_not_called()
    def test_new_page_only_once(self):
        self.client.approved=True
        with patch("whale_tracking.durable_pages.receipt",side_effect=[R1,None,R2]):
            self.assertEqual(list(self.pages()),[P1,P2])
            self.client.page.assert_called_once_with("completed_trades",W,{"limit":10,"cursor":"a"},estimate=20)
    def test_wrong_wallet(self):
        row=(1,"success",{"data":[],"meta":{"address":"0x"+"2"*40}},10,20)
        with patch("whale_tracking.durable_pages.receipt",return_value=row):
            with self.assertRaises(ValueError):list(self.pages())
            self.event.assert_not_called()
    def test_overcharge(self):
        with patch("whale_tracking.durable_pages.receipt",return_value=(1,"success",P2,21,21)):
            with self.assertRaises(BudgetError):list(self.pages())
    def test_ambiguous_receipt(self):
        with patch("whale_tracking.durable_pages.receipt",side_effect=BudgetError("unknown")):
            with self.assertRaises(BudgetError):list(self.pages())
            self.client.page.assert_not_called()
    def test_identity_stable(self):
        self.assertEqual(J,identity("completed_trades",W,"completed_trades",{"end":200,"start":100}))
        self.assertNotEqual(J,identity("completed_trades",W,"completed_trades",{"start":101,"end":200}))
    def test_production_adapter(self):
        client=PaidClient(self.store,approved=False)
        with patch("whale_tracking.durable_pages.job_pages",return_value=iter([P2])) as p:
            self.assertEqual(list(adapter_pages(self.store,client,"completed_trades",W,"completed_trades",T,Q,20)),[P2])
            p.assert_called_once()
