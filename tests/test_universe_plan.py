import unittest
from whale_tracking.universe_plan import build,tier,BASIC,DEEP
from whale_tracking.hyperdash_client import request_spec
T=1797066000000
A="0x"+"1"*40
B="0x"+"2"*40
C="0x"+"3"*40
D="0x"+"4"*40
def wallet(a=A,**kw):
    return dict({"address":a,"alias":a,"favorite":False,"protected":False,"decision":"COMPATIBLE"},**kw)
def inventory(**kw):
    return dict({"snapshot_id":7,"end_ms":T,"wallets":[wallet()],"evidence":[],"checkpoints":[],"ledger":[],"catalog_runs":0,"policy":{"enabled":False,"cap":0}},**kw)
CFG={"enabled":False,"estimates":{}}
class UniverseTests(unittest.TestCase):
    def test_tiers(self):
        self.assertEqual(tier(wallet(favorite=True,protected=True)),"deep")
        self.assertEqual(tier(wallet(decision="EXCLUDED",protected=True)),"deep")
        self.assertEqual(tier(wallet()),"basic")
        self.assertEqual(tier(wallet(decision="INDETERMINATE")),"review")
        self.assertEqual(tier(wallet(decision="EXCLUDED")),"excluded")
    def test_counts(self):
        r=build(inventory(wallets=[wallet(favorite=True,protected=True),wallet(B),wallet(C,decision="INDETERMINATE"),wallet(D,decision="EXCLUDED")]),CFG)
        self.assertEqual(r["total_candidates"],len(DEEP)+len(BASIC)+1)
        self.assertEqual(r["wallet_counts"],{"deep":1,"basic":1,"review":1,"excluded":1})
        self.assertEqual(r["endpoint_counts"]["market_catalog"],1)
    def test_blocked(self):
        r=build(inventory(),CFG,1)
        self.assertEqual(r["authorized_requests"],0)
        self.assertEqual(r["network_calls"],0)
        self.assertIsNone(r["estimated_credits"])
        self.assertTrue(all("paid_disabled" in x["blockers"] for x in r["items"]))
        self.assertEqual(r["first_batch_candidates"],1)
    def test_no_fake_coverage(self):
        r=build(inventory(evidence=[dict(address=A,endpoint="equity_history",n=2160,first_ms=T-90*86400000,last_ms=T)]),CFG)
        x=next(x for x in r["items"] if x["endpoint"]=="equity_history")
        self.assertTrue(x["request_needed"])
        self.assertEqual(x["coverage"],"PARTIAL_OR_UNVERIFIED")
    def test_checkpoint(self):
        r=build(inventory(checkpoints=[dict(address=A,dataset="completed_trades",details={"start":T-90*86400000,"end":T})]),CFG)
        x=next(x for x in r["items"] if x["endpoint"]=="completed_trades")
        self.assertFalse(x["request_needed"])
    def test_overlap(self):
        r=build(inventory(checkpoints=[dict(address=A,dataset="completed_trades",details={"start":T-90*86400000,"end":T-86400000})]),CFG)
        x=next(x for x in r["items"] if x["endpoint"]=="completed_trades")
        self.assertEqual(x["start_ms"],T-2*86400000)
    def test_cache_exact(self):
        _,h=request_spec("completed_trades",A,{"start_time":T-90*86400000,"end_time":T,"limit":500})
        r=build(inventory(ledger=[dict(endpoint="completed_trades",hash=h,status="success",cached=True,current_month=True,actual=2)]),CFG)
        self.assertEqual(r["cached_first_pages"],1)
        self.assertEqual(r["recorded_monthly_credits"],2)
    def test_unreconciled(self):
        r=build(inventory(ledger=[dict(endpoint="x",hash="x",status="planned",current_month=True,estimate=3)]),CFG)
        self.assertTrue(r["unresolved_ledger"])
        self.assertTrue(all("unreconciled_ledger" in x["blockers"] for x in r["items"]))
    def test_stable_replay(self):
        a=inventory(wallets=[wallet(A),wallet(B)])
        b=inventory(wallets=[wallet(B),wallet(A)])
        self.assertEqual(build(a,CFG)["plan_id"],build(b,CFG)["plan_id"])
    def test_duplicate_inventory(self):
        with self.assertRaises(ValueError):build(inventory(wallets=[wallet(),wallet()]),CFG)
    def test_missing_snapshot(self):
        with self.assertRaises(ValueError):build(inventory(end_ms=None),CFG)
    def test_catalog_reuse(self):
        self.assertNotIn("market_catalog",build(inventory(catalog_runs=1),CFG)["endpoint_counts"])
    def test_budget_enabled_still_no_authority(self):
        r=build(inventory(policy={"enabled":True,"cap":100}),{"enabled":True,"estimates":{e:1 for e in BASIC}},60)
        self.assertEqual(r["authorized_requests"],0)
        self.assertTrue(all("contract_unverified" in x["blockers"] for x in r["items"]))
