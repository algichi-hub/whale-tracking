import unittest
from unittest.mock import MagicMock,patch
from whale_tracking.full_enrichment import eligible,specs,run,DAY
from whale_tracking.hyperdash_client import BudgetError,request_spec
T=1797066000000
W=["0x"+format(i,"040x") for i in range(1,101)]
def details():
    d={w:{"status":"EXCLUDED"} for w in W}
    d[W[0]]={"status":"COMPATIBLE"}
    d[W[1]]={"status":"PROTECTED"}
    d[W[2]]={"status":"INDETERMINATE"}
    return dict(strict_prefilter=True,prefilter_config={"enabled":True,"protected_wallets_exempt":False},
        wallet_count=100,accepted_count=1,prefilter=d,window_end_ms=T)
def store(cap=500):
    s=MagicMock()
    s.db.execute.return_value.fetchone.side_effect=[(True,),(7,details()),(True,cap),(213,),(True,),(213,)]
    return s
class FullEnrichmentTests(unittest.TestCase):
    def test_strict_admission(self):
        self.assertEqual(eligible(details()),[W[0]])
    def test_exemption_rejected(self):
        d=details();d["prefilter_config"]["protected_wallets_exempt"]=True
        with self.assertRaises(ValueError):eligible(d)
    def test_no_strict_snapshot(self):
        d=details();d["strict_prefilter"]=False
        with self.assertRaises(ValueError):eligible(d)
    def test_incomplete_ranking(self):
        d=details();d["prefilter"].pop(W[-1])
        with self.assertRaises(ValueError):eligible(d)
    def test_count_mismatch(self):
        d=details();d["accepted_count"]=2
        with self.assertRaises(ValueError):eligible(d)
    def test_zero_admitted(self):
        d=details();d["prefilter"][W[0]]={"status":"EXCLUDED"};d["accepted_count"]=0
        self.assertEqual(specs(eligible(d),T),[])
    def test_all_supported_routes(self):
        r=specs([W[0]],T)
        self.assertEqual(len(r),11)
        self.assertEqual({w for _,w,_,_,_ in r},{None,W[0]})
        for route,w,ds,q,multi in r:request_spec(route,w,q)
        self.assertEqual(next(q for r,w,ds,q,m in r if ds=="equity_history")["start_time"],T-88*DAY)
    def test_plan_no_network(self):
        with patch("whale_tracking.full_enrichment.receipt",return_value=None),patch("whale_tracking.full_enrichment.quote") as q,patch("whale_tracking.full_enrichment.PaidClient") as c:
            r=run(store(),7)
            self.assertEqual(r["eligible_count"],1)
            self.assertIsNone(r["first_page_new_max"])
            self.assertFalse(r["approved_kpis"])
            q.assert_not_called();c.assert_not_called()
    def test_policy_blocks_before_quote(self):
        with patch("whale_tracking.full_enrichment.quote") as q,patch("whale_tracking.full_enrichment.PaidClient") as c:
            with self.assertRaises(BudgetError):run(store(),7,execute=True,monthly_cap=501)
            q.assert_not_called();c.assert_not_called()
    def test_preflight_budget_blocks(self):
        with patch("whale_tracking.full_enrichment.receipt",return_value=None),patch("whale_tracking.full_enrichment.quote",return_value=400) as q,patch("whale_tracking.full_enrichment.pilot_ok",return_value=True) as validated,patch("whale_tracking.full_enrichment.PaidClient") as c:
            with self.assertRaisesRegex(BudgetError,"First-page quote total exceeds ceiling"):
                run(store(),7,execute=True,monthly_cap=500,selected=["risk"])
            q.assert_called_once()
            validated.assert_called_once()
            c.assert_not_called()
    def test_missing_pilot_blocks_acquisition(self):
        with patch("whale_tracking.full_enrichment.receipt",return_value=None),patch("whale_tracking.full_enrichment.quote",return_value=1),patch("whale_tracking.full_enrichment.pilot_ok",return_value=False),patch("whale_tracking.full_enrichment.PaidClient") as c:
            with self.assertRaisesRegex(BudgetError,"Pilot validation required"):
                run(store(),7,execute=True,monthly_cap=500,selected=["risk"])
            c.assert_not_called()
