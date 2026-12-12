import unittest
from unittest.mock import patch,MagicMock
from urllib.parse import parse_qs,urlsplit
from whale_tracking.hyperdash_client import quote,quote_url,request_spec,BudgetError
from whale_tracking.contract_pilot import PARAMS,CEILING,run,START
from whale_tracking.hyperdash_equity import MARIA
class QuoteContractTests(unittest.TestCase):
    def url(self):return request_spec("equity_history",MARIA,PARAMS)[0]
    def fixture(self,**kw):
        return dict({"route":"GET /v1/accounts/{address}/account-value","price_version":1,"max_credits":"34","limit":24,"max_rows":24,"range_ms":None},**kw)
    def test_route_and_params(self):
        q=parse_qs(urlsplit(quote_url(self.url())).query)
        self.assertEqual(q["route"],["GET /v1/accounts/{address}/account-value"])
        self.assertEqual(q["limit"],["24"])
        self.assertEqual(q["start_time"],[str(START)])
    def test_real_quote_fixture(self):
        with patch("whale_tracking.hyperdash_client.transport",return_value=self.fixture()) as t:
            self.assertEqual(quote(self.url()),CEILING)
            self.assertEqual(t.call_args.kwargs["max_credits"],0)
    def test_mismatch(self):
        for kw in ({"route":"wrong"},{"limit":500},{"price_version":2},{"max_credits":"3.4"},{"max_credits":True}):
            with patch("whale_tracking.hyperdash_client.transport",return_value=self.fixture(**kw)):
                with self.assertRaises(BudgetError):quote(self.url())
    def test_unknown_route(self):
        with self.assertRaises(BudgetError):quote_url("https://data.hyperdash.com/v1/unknown")
    def test_replay_without_network(self):
        s=MagicMock()
        s.db.execute.return_value.fetchone.side_effect=[(True,),("María",),("success",{"rows":[{"time":START,"account_value":"100"}]},11,34,1)]
        with patch("whale_tracking.contract_pilot.load",return_value=[]),patch("whale_tracking.contract_pilot.save") as save,patch("whale_tracking.contract_pilot.PaidClient") as client:
            r=run(s,True)
            self.assertEqual(r["mode"],"durable_replay")
            self.assertEqual(r["network_calls"],0)
            client.assert_not_called();save.assert_called_once()
    def test_uncertain_receipt(self):
        s=MagicMock()
        s.db.execute.return_value.fetchone.side_effect=[(True,),("María",),("planned",None,None,34,1)]
        with patch("whale_tracking.contract_pilot.load",return_value=[]),patch("whale_tracking.contract_pilot.PaidClient") as client:
            with self.assertRaises(BudgetError):run(s,True)
            client.assert_not_called()
