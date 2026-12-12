import unittest
from unittest.mock import MagicMock,patch
from whale_tracking.discipline import parse,save,acquire,protection,order_history,risk,discipline
from whale_tracking.hyperdash_client import BudgetError,Incomplete
W="0x"+"1"*40
T=1797066000000
def evidence(rows=(),dataset="open_orders",**meta):
    return parse({"rows":list(rows),"meta":{"snapshot_time":T,"dexes":["","xyz"],**meta}},W,dataset)
def stop(**kw):
    return dict({"coin":"BTC","oid":1,"tpsl":"sl","side":"A","reduceOnly":True,"triggerPx":"90","sz":"1"},**kw)
def pos(**kw):return dict({"coin":"BTC","size":2,"mark":100},**kw)
def fill(t,start,sz,px,oid,side="B",coin="BTC"):
    return dict(coin=coin,time=t,tid=t,oid=oid,startPosition=str(start),sz=str(sz),px=str(px),side=side)
class DisciplineTests(unittest.TestCase):
    def test_missing(self):
        self.assertEqual(protection([pos()],None,T)[0]["status"],"UNKNOWN")
    def test_sl(self):
        r=protection([pos()],evidence([stop()]),T)[0]
        self.assertEqual((r["status"],r["sl_nominal_coverage"]),("SL_OBSERVED",.5))
    def test_short(self):
        r=protection([pos(size=-2)],evidence([stop(side="B",triggerPx=110)]),T)[0]
        self.assertEqual(r["status"],"SL_OBSERVED")
    def test_tp_not_sl(self):
        r=protection([pos()],evidence([stop(tpsl="tp",triggerPx=110)]),T)[0]
        self.assertEqual((r["status"],r["tp_count"]),("NO_SL_OBSERVED",1))
    def test_stale(self):
        self.assertEqual(protection([pos()],evidence([stop()]),T+60001)[0]["status"],"UNKNOWN")
    def test_wrong_side(self):
        self.assertEqual(protection([pos()],evidence([stop(side="B")]),T)[0]["status"],"NO_SL_OBSERVED")
    def test_non_reduce_only(self):
        self.assertEqual(protection([pos()],evidence([stop(reduceOnly=False)]),T)[0]["sl_count"],0)
    def test_unknown_trigger(self):
        self.assertEqual(protection([pos()],evidence([stop(tpsl="other",isTrigger=True)]),T)[0]["status"],"UNKNOWN")
    def test_truncation(self):
        self.assertEqual(protection([pos()],evidence(truncated=True),T)[0]["status"],"UNKNOWN")
    def test_dex_coverage(self):
        self.assertEqual(protection([pos(coin="xyz:NVDA")],evidence(dexes=[""]),T)[0]["status"],"UNKNOWN")
    def test_hip3(self):
        self.assertEqual(protection([pos(coin="xyz:NVDA")],evidence([stop(coin="xyz:NVDA")]),T)[0]["status"],"SL_OBSERVED")
    def test_duplicate_order(self):
        r=protection([pos()],evidence([stop(),stop()]),T)[0]
        self.assertEqual(r["sl_count"],1)
    def test_history(self):
        a=dict(coin="BTC",oid=1,status="open",time=T)
        r=order_history(evidence([a,a,dict(a,status="canceled")],dataset="order_history"))
        self.assertEqual(r["counts"],{"open":1,"canceled":1})
        self.assertEqual(r["status"],"OBSERVED_PARTIAL")
    def test_risk_unknown(self):
        self.assertEqual(risk(evidence(dataset="risk"))["status"],"UNKNOWN")
    def test_projection(self):
        r=risk(evidence([{"coin":"BTC"}],dataset="risk",btc_projection=True,btc_move=-.1))
        self.assertEqual(r["btc_move"],-.1)
    def test_projection_disabled(self):
        self.assertIsNone(risk(evidence([{"coin":"BTC"}],dataset="risk",btc_projection=False,btc_move=-.1))["btc_move"])
    def test_pattern(self):
        fs=[fill(1,0,1,100,1),fill(2,1,1,90,2),fill(3,2,2,80,3)]
        r=discipline(fs,0,10)
        self.assertEqual((r["adverse_additions"],r["pattern_status"]),(2,"PATTERN_OBSERVED"))
    def test_equal_additions(self):
        fs=[fill(1,0,1,100,1),fill(2,1,1,90,2),fill(3,2,1,80,3)]
        self.assertEqual(discipline(fs,0,10)["pattern_status"],"NO_PATTERN_IN_OBSERVED_FILLS")
    def test_reduction_breaks(self):
        fs=[fill(1,0,1,100,1),fill(2,1,1,90,2),fill(3,2,1,85,3,"A"),fill(4,1,2,80,4)]
        self.assertEqual(discipline(fs,0,10)["patterns"],[])
    def test_partial_open(self):
        fs=[fill(1,0,1,100,1),fill(2,1,1,90,1)]
        self.assertEqual(discipline(fs,0,10)["additions"],0)
    def test_partial_add(self):
        fs=[fill(1,0,1,100,1),fill(2,1,1,90,2),fill(3,2,1,80,2)]
        self.assertEqual(discipline(fs,0,10)["additions"],1)
    def test_unknown_basis(self):
        self.assertEqual(discipline([fill(1,1,1,90,2)],0,10)["pattern_status"],"UNKNOWN")
    def test_wrong_wallet(self):
        with self.assertRaises(ValueError):parse({"rows":[{"wallet":"0x"+"2"*40}]},W,"risk")
    def test_pagination(self):
        with self.assertRaises(Incomplete):parse({"rows":[],"next_cursor":"x"},W,"risk")
    def test_save_replay(self):
        s=MagicMock();s.db.execute.return_value.fetchone.side_effect=[("x",),None]
        e=evidence()
        self.assertTrue(save(s,e));self.assertFalse(save(s,e))
    def test_budget_guard(self):
        c=MagicMock()
        with patch("whale_tracking.discipline.ROUTES",{}):
            with self.assertRaises(BudgetError):acquire(MagicMock(),c,W,"risk",1)
        c.page.assert_not_called()
    def test_recovery(self):
        c=MagicMock(requests=0);c.page.return_value={"rows":[]}
        with patch("whale_tracking.discipline.ROUTES",{"discipline_risk":"fixture"}),patch("whale_tracking.discipline.save",side_effect=[RuntimeError("interruption"),True]):
            with self.assertRaises(RuntimeError):acquire(MagicMock(),c,W,"risk",1)
            self.assertTrue(acquire(MagicMock(),c,W,"risk",1)["inserted"])
