import io
import json
import os
import unittest
from unittest.mock import patch, MagicMock
from contextlib import nullcontext
from whale_tracking.hyperdash_client import request_spec, plan, transport, PaidClient, BudgetError, Incomplete
from whale_tracking.hyperdash_ranking import fetch

W="0x"+"1"*40
class ClientTests(unittest.TestCase):
    def test_hash_canonical(self):
        self.assertEqual(request_spec("equity_history",W,{"b":2,"a":1}),request_spec("equity_history",W,{"a":1,"b":2}))
        with self.assertRaises(ValueError): request_spec("equity_history","../")
    def test_offline_plan(self):
        p=plan(["equity_history","completed_trades"],[W,W],{"equity_history":2},1)
        self.assertEqual(p["initial_requests"],2)
        self.assertIsNone(p["estimated_credits"])
        self.assertFalse(p["within_request_cap"])
    def test_transport(self):
        response=MagicMock()
        response.__enter__.return_value=response
        response.headers={"X-Credits-Charged":"2"}
        response.read.return_value=b'{"rows":[]}'
        costs=[]
        with patch.dict(os.environ,{"HYPERDASH_API_KEY":"fake"}):
            self.assertEqual(transport(request_spec("equity_history",W)[0],opener=lambda *a,**k:response,on_credits=costs.append,max_credits=2),{"rows":[]})
        self.assertEqual(costs,[2])
    def test_ranking_not_approved(self):
        with self.assertRaises(PermissionError): fetch()
    def test_ranking_regression(self):
        rows=[{"address":"0x"+format(i,"040x"),"rank":i} for i in range(1,101)]
        with patch("whale_tracking.hyperdash_ranking.quote",return_value=3), patch("whale_tracking.hyperdash_ranking.transport",return_value={"data":rows}) as f:
            self.assertEqual(fetch(True,max_credits=3),rows)
            f.assert_called_once()
    def client(self,results,**kw):
        store=MagicMock()
        store.db.transaction.return_value=nullcontext()
        store.db.execute.side_effect=[self.cursor(v) for v in results]
        kw.setdefault('quoter',lambda url: 1)
        return PaidClient(store,**kw)
    @staticmethod
    def cursor(v):
        c=MagicMock()
        c.fetchone.return_value=v
        return c
    def test_cache_no_approval(self):
        c=self.client([None,({"rows":[1]},)],approved=False)
        self.assertEqual(c.page("equity_history",W),{"rows":[1]})
        self.assertEqual(c.requests,0)
    def test_unknown_estimate_block(self):
        c=self.client([None,None],approved=True)
        with self.assertRaises(BudgetError): c.page("equity_history",W)
    def test_cap_block(self):
        c=self.client([None,None,(True,10),(False,),(10,)],approved=True)
        with self.assertRaises(BudgetError): c.page("equity_history",W,estimate=2)
    def test_reservation_and_success(self):
        def fake(url,on_credits,max_credits):
            self.assertEqual(max_credits,1)
            on_credits(1)
            return {"rows":[1]}
        c=self.client([None,None,(True,10),(False,),(0,),(123,),None],approved=True,fetch=fake)
        self.assertEqual(c.page("equity_history",W,estimate=2),{"rows":[1]})
        self.assertEqual(c.requests,1)
        self.assertFalse(c.halted)
    def test_ambiguous_request_blocks(self):
        c=self.client([None,None,(True,10),(True,)],approved=True)
        with self.assertRaises(BudgetError): c.page("equity_history",W,estimate=1)
    def test_cursor_limit(self):
        c=PaidClient(MagicMock(),max_pages=1)
        c.page=MagicMock(return_value={"next_cursor":"a"})
        with self.assertRaises(Incomplete): list(c.pages("equity_history",W))
    def test_cursor_repeat(self):
        c=PaidClient(MagicMock())
        c.page=MagicMock(return_value={"next_cursor":"a"})
        with self.assertRaises(Incomplete): list(c.pages("equity_history",W))
    def test_unknown_charge_halts(self):
        c=self.client([None,None,(True,10),(False,),(0,),(123,),None],approved=True,fetch=lambda *a,**kw:{"rows":[]})
        c.page("equity_history",W,estimate=1)
        self.assertTrue(c.halted)

if __name__=="__main__": unittest.main()
