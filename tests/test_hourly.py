import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from whale_tracking.core import Store
from whale_tracking.market_data import HOUR, sync, ranges, load
from whale_tracking.anticipation import forward_study

def bar(o,h,l,c):
    return dict(o=o,h=h,l=l,c=c,v=1)

class TestHourly(unittest.TestCase):
    def test_signal_bar_excluded(self):
        candles={0:bar(100,999,1,100),HOUR:bar(100,110,95,108)}
        result=forward_study([dict(time=1,side=1)],candles,horizons=(1,),cost_bps=0)["1"]
        self.assertEqual(result["n"],1)
        self.assertAlmostEqual(result["mean_net_bps"],800)
        self.assertAlmostEqual(result["mean_mfe_bps"],1000)
        self.assertAlmostEqual(result["mean_mae_bps"],-500)
    def test_short_and_fee(self):
        r=forward_study([dict(time=1,side=-1)],{HOUR:bar(100,110,80,90)},horizons=(1,))["1"]
        self.assertAlmostEqual(r["mean_net_bps"],981)
        self.assertAlmostEqual(r["mean_mfe_bps"],2000)
        self.assertAlmostEqual(r["mean_mae_bps"],-1000)
    def test_missing_middle_bar(self):
        r=forward_study([dict(time=1,side=1)],{HOUR:bar(100,100,100,100),3*HOUR:bar(100,100,100,100)},horizons=(3,))["3"]
        self.assertEqual(r["n"],0)
        self.assertEqual(r["missing"],1)
    def test_overlap(self):
        candles={i*HOUR:bar(100,100,100,100) for i in range(1,5)}
        r=forward_study([dict(time=1,side=1),dict(time=2,side=-1)],candles,horizons=(2,))["2"]
        self.assertEqual(r["overlap_excluded"],1)
    def test_ranges(self):
        self.assertEqual(list(ranges([0,HOUR,3*HOUR])),[(0,2*HOUR),(3*HOUR,4*HOUR)])
    def test_cache_incremental(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/"cache.sqlite")
            try:
                end=48*HOUR
                def mock(a,b,limiter):
                    self.assertIs(limiter,s.limiter)
                    return [dict(t=t,T=t+HOUR-1,s="BTC",i="1h",**bar(100,101,99,100)) for t in range(a,b,HOUR)]
                with patch("whale_tracking.market_data.request",side_effect=mock) as req:
                    self.assertEqual(sync(s,1,False,now=end)["missing"],24)
                    req.assert_not_called()
                    self.assertEqual(sync(s,1,True,now=end)["missing"],0)
                    self.assertEqual(sync(s,1,True,now=end)["network_calls"],0)
                    self.assertEqual(req.call_count,1)
                    self.assertEqual(sync(s,1,True,now=end+HOUR)["network_calls"],1)
                    self.assertEqual(len(load(s)),25)
            finally:
                s.db.close()
