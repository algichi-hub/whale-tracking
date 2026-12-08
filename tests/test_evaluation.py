import unittest
from whale_tracking.eligibility import admission,copy_score,norm
from whale_tracking.conviction import cumulative
from whale_tracking.predictive import matched_study
from whale_tracking.simulation import simulate
from whale_tracking.market_data import HOUR

def fill(t,oid,old,size,side="B"):
    return dict(coin="BTC",time=t,tid=t,oid=oid,startPosition=str(old),sz=str(size),side=side,px="50000")
def bar(o,h,l,c): return dict(o=o,h=h,l=l,c=c,v=1)

class TestEvaluation(unittest.TestCase):
    def test_unknown_not_pass(self):
        rules={"dd":dict(metric="dd",enabled=True,op="max",value=.2)}
        self.assertEqual(admission({},rules,False)["status"],"REVIEW_REQUIRED")
    def test_known_failure(self):
        rules={"x":dict(metric="orders_7d",enabled=True,op="max",value=14)}
        self.assertEqual(admission({"orders_7d":15},rules,False)["status"],"NOT_ELIGIBLE")
    def test_partial_score(self):
        cfg=dict(weights={"a":50,"b":50},normalization={"a":[0,1],"b":[0,1]})
        r=copy_score({"a":1},cfg)
        self.assertIsNone(r["score"])
        self.assertEqual((r["lower_bound"],r["upper_bound"]),(50,100))
    def test_cumulative_small_adds(self):
        fs=[fill(1,1,10,1),fill(HOUR+1,2,11,1),fill(2*HOUR+1,3,12,1)]
        r=cumulative(fs,dict(windows=[1,4,12,24,72],min_pct=25,min_usd=100000))
        self.assertEqual(len(r),1)
        self.assertEqual(r[0]["increase_pct"],30)
        self.assertEqual(r[0]["window_hours"],4)
    def test_reductions_offset_adds(self):
        fs=[fill(1,1,10,1),fill(HOUR+1,2,11,1,"A"),fill(2*HOUR+1,3,10,1)]
        self.assertEqual(cumulative(fs,dict(windows=[4],min_pct=25,min_usd=100000)),[])
    def test_empty_study(self):
        r=matched_study([],{},dict(horizon_hours=24,train_fraction=.7,min_controls=3,confidence_k=10))
        self.assertIsNone(r["holdout"]["score"])
    def test_adverse_first(self):
        cfg=dict(capital=100,allocation=.25,leverage=2,cost_bps=0,slippage_bps=0,funding_bps_8h=0,delay_hours=0,stop_pct=2,take_pct=4,maintenance_margin=.005,min_order=10,horizon_hours=1)
        r=simulate([dict(time=1,side=1)],{HOUR:bar(100,105,97,103)},cfg)
        self.assertEqual(r["trades"][0]["reason"],"stop")
        self.assertEqual(r["final"],99)
