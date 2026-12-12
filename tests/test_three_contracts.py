import unittest
from unittest.mock import MagicMock,patch
from whale_tracking.three_contracts import SPECS,CAP,RESERVE,run
from whale_tracking.hyperdash_client import BudgetError,accepted_price_version,request_spec
from whale_tracking.hyperdash_cts import parse,compare
from whale_tracking.global_quotes import classify_receipt,optimize,specifications
from whale_tracking.hyperdash_equity import MARIA

class ThreeContractsTests(unittest.TestCase):
    def store(self,used=118):
        s=MagicMock()
        s.db.execute.return_value.fetchone.side_effect=[(True,),("María",),(True,500),(used,)]
        return s
    def test_ceiling(self):
        self.assertEqual(sum(s[2] for s in SPECS.values()),CAP)
        self.assertEqual(500-118-CAP,RESERVE)
    def test_plan(self):
        with patch("whale_tracking.three_contracts.receipt",return_value=None),patch("whale_tracking.three_contracts.PaidClient") as c:
            r=run(self.store(),list(SPECS))
            self.assertEqual(r["planned_new_max"],120)
            c.assert_not_called()
    def test_reserve(self):
        with patch("whale_tracking.three_contracts.receipt",return_value=None),patch("whale_tracking.three_contracts.PaidClient") as c:
            with self.assertRaises(BudgetError):run(self.store(119),list(SPECS),True)
            c.assert_not_called()
    def test_replay(self):
        row=(6,"success",{"rows":[]},10,20)
        with patch("whale_tracking.three_contracts.receipt",side_effect=[row,None,None]),patch("whale_tracking.three_contracts.PaidClient") as c,patch("whale_tracking.three_contracts.persist",return_value={}):
            r=run(self.store(128),["l1_updateLeverage"],True)
            self.assertEqual(r["results"][0]["mode"],"durable_replay")
            c.assert_not_called()
    def test_nonterminal(self):
        row=(6,"success",{"rows":[],"has_more":True},10,20)
        with patch("whale_tracking.three_contracts.receipt",side_effect=[row,None,None]),patch("whale_tracking.three_contracts.persist") as persist:
            r=run(self.store(128),["l1_updateLeverage"],True)
            self.assertEqual(r["results"][0]["status"],"RAW_RETAINED_SCHEMA_PENDING")
            persist.assert_not_called()
    def test_price_version(self):
        self.assertTrue(accepted_price_version("GET /v1/accounts/{address}/portfolio",2))
        self.assertTrue(accepted_price_version("GET /v1/accounts/{address}/open-orders",2))
        self.assertFalse(accepted_price_version("GET /v1/accounts/{address}/account-value",2))
        self.assertFalse(accepted_price_version("GET /v1/accounts/{address}/portfolio",3))
    def test_flat_cts(self):
        r=parse({"data":[{"copy_score":"97.734253745627510","quality":"0.8671353652966618","consistency":"0.95390974560641730","replicability":"0.9539097456064173","as_of":"2026-12-10"}],"meta":{"address":MARIA,"sample":False},"has_more":False},MARIA)
        self.assertAlmostEqual(r["score"],97.734253745627510)
        self.assertEqual(r["inputs"]["as_of_precision"],"day")
    def test_wrong_meta(self):
        with self.assertRaises(ValueError):parse({"data":[],"meta":{"address":"0x"+"1"*40}},MARIA)
    def test_receipt_excluded(self):
        spec=specifications(1797066000000)[0]
        _,h=request_spec("official_cts",MARIA,{})
        ledger=[dict(endpoint="official_cts",hash=h,status="success",actual=20,estimate=20)]
        status=classify_receipt(spec,ledger)
        self.assertEqual(status,"RECEIPT_EXISTS_REPLAY_ONLY")
        self.assertEqual(optimize([dict(spec,status=status,max_credits=0)],382)["selected"],[])
    def test_actions_route(self):
        self.assertIn("/actions?",request_spec("l1_actions",MARIA,{"limit":10})[0])

    def test_day_precision_not_exact(self):
        r=parse({"data":[{"copy_score":"97.73","quality":"0.86","consistency":"0.95","replicability":"0.95","as_of":"2026-12-10"}],"meta":{"address":MARIA}},MARIA)
        result=compare({"score":70,"status":"COMPLETE","verified_coverage_pct":100},r,r["as_of"])
        self.assertIsNone(result["delta"])
        self.assertEqual(result["status"],"NOT_COMPARABLE")
        self.assertIn("provider_cutoff_day_precision",result["reasons"])
