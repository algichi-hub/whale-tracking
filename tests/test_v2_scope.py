import unittest
from whale_tracking.scoped_metrics import scoped_metrics
from whale_tracking.sizing_metrics import sizing
from whale_tracking.core import reconstruct
from whale_tracking.neon_store import fill_record,fill_dict
DAY=86400000
def fill(coin,tid,t,side,start,sz="1",pnl="0",oid=None):
    return dict(coin=coin,tid=tid,oid=tid if oid is None else oid,time=t,side=side,startPosition=start,sz=sz,px="100",closedPnl=pnl,fee="0",feeToken="USDC")
def fixture():
    end=100*DAY
    fs=[fill("BTC",1,end-1000,"B","0"),fill("BTC",2,end-500,"A","1",pnl="10"),
        fill("xyz:SOXL",3,end-1000,"B","0"),fill("xyz:SOXL",4,end-500,"A","1",pnl="20"),
        fill("@1",5,end-500,"B","0")]
    return dict(start=end-90*DAY,end=end,fills=fs,portfolio=[["allTime",{"accountValueHistory":[[end-2000,"1000"]]}]],coverage_verified=True)
class V2Tests(unittest.TestCase):
    def test_scopes(self):
        r=scoped_metrics(fixture())[:3]
        self.assertEqual([x["fill_count"] for x in r],[2,2,4])
        self.assertEqual([x["close_statistics"]["pnl"] for x in r],[10,20,30])
        self.assertEqual([x["completed_cycles"] for x in r],[1,1,2])
    def test_native_default(self):
        t,_,_=reconstruct(fixture()["fills"])
        self.assertEqual(len(t),1)
        self.assertEqual(t[0]["pnl"],10)
    def test_sizing(self):
        r=sizing(fixture(),capital=1000,allocation=.5,minimum=10)
        self.assertEqual(len(r),9)
        self.assertAlmostEqual(r[2]["ROP"]["p50"],.1)
        self.assertEqual(r[2]["POR"],100)
        self.assertIsNone(r[2]["RMP"]["mean"])
        self.assertAlmostEqual(r[2]["CMR"]["p90"],200)
    def test_no_future_equity(self):
        raw=fixture();raw["portfolio"]=[["allTime",{"accountValueHistory":[[raw["end"],"1000"]]}]]
        self.assertIsNone(sizing(raw)[2]["POR"])
    def test_roundtrip(self):
        f=fixture()["fills"][2]
        row=fill_record("0x"+"1"*40,f)
        self.assertEqual(fill_dict(row[2:]),f)
