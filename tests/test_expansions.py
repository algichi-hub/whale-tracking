import unittest
from whale_tracking.expansions import expansion_events
from whale_tracking.market_data import HOUR
from whale_tracking.anticipation import forward_study

def fill(t,oid,old,side,size,px=50000,tid=None):
    return dict(coin="BTC",time=t,tid=t if tid is None else tid,oid=oid,
        startPosition=str(old),side=side,sz=str(size),px=str(px))

class TestExpansions(unittest.TestCase):
    def test_partial_open_excluded_and_multiple_orders_aggregated(self):
        rows=[fill(1,1,0,"B",4),fill(2,1,4,"B",6),
              fill(3,2,10,"B",1),fill(4,3,11,"B",2)]
        e=expansion_events(rows)
        self.assertEqual(len(e),1)
        self.assertEqual(e[0]["time"],HOUR)
        self.assertEqual(e[0]["increase_pct"],30)
        self.assertEqual(e[0]["orders"],2)
        self.assertEqual(e[0]["added_notional_usd"],150000)
    def test_short_existing_position(self):
        e=expansion_events([fill(1,1,-10,"A",3)])
        self.assertEqual(e[0]["side"],-1)
        self.assertIsNone(e[0]["adverse_at_start"])
    def test_both_thresholds(self):
        self.assertEqual(expansion_events([fill(1,1,100,"B",3)]),[])
        self.assertEqual(expansion_events([fill(1,1,1,"B",1)]),[])
    def test_reduction_breaks_burst(self):
        rows=[fill(1,1,10,"B",1.5),fill(2,2,11.5,"A",1),fill(3,3,10.5,"B",1.5)]
        self.assertEqual(expansion_events(rows),[])
    def test_flip_is_opening(self):
        self.assertEqual(expansion_events([fill(1,1,10,"A",20),fill(2,1,-10,"A",5)]),[])
    def test_gap_breaks_burst(self):
        rows=[fill(1,1,10,"B",1.5),fill(2,2,10,"B",1.5)]
        self.assertEqual(expansion_events(rows),[])
    def test_hour_end_no_lookahead(self):
        e=expansion_events([fill(1,1,10,"B",3)])
        bar=lambda p:dict(o=p,h=p,l=p,c=p,v=1)
        r=forward_study(e,{0:bar(1),HOUR:bar(100)},horizons=(1,),cost_bps=0)["1"]
        self.assertEqual(r["samples"][0]["execution"],HOUR)
        self.assertEqual(r["samples"][0]["entry_price"],100)
    def test_adverse_known(self):
        e=expansion_events([fill(1,1,0,"B",10),fill(2,2,10,"B",3,49000)])
        self.assertTrue(e[0]["adverse_at_start"])
