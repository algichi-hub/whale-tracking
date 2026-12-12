import unittest
from decimal import Decimal
from unittest.mock import patch, MagicMock
from whale_tracking.hyperdash_equity import parse_page, missing_ranges, acquire, HOUR, DAY, MARIA
from whale_tracking.sizing_metrics import sizing

class EquityTests(unittest.TestCase):
    def test_normalize(self):
        page={"data":[{"time":HOUR,"account_value":"123.45"},{"time":HOUR,"account_value":"123.45"}]}
        self.assertEqual(parse_page(page,0,2*HOUR),[(HOUR,Decimal("123.45"))])
    def test_zero_preserved(self):
        self.assertEqual(parse_page({"rows":[{"time":HOUR,"account_value":0}]},0,2*HOUR),[(HOUR,Decimal(0))])
    def test_invalid_values(self):
        for value in ("NaN","Infinity","-1",None,True):
            with self.subTest(value=value),self.assertRaises(ValueError):
                parse_page([{"time":HOUR,"account_value":value}],0,2*HOUR)
    def test_bounds_and_conflicting_duplicates(self):
        for rows in ([{"time":3*HOUR,"account_value":10}],
                     [{"time":HOUR,"account_value":10},{"time":HOUR,"account_value":20}]):
            with self.assertRaises(ValueError): parse_page(rows,0,2*HOUR)
    def test_missing_ranges(self):
        self.assertEqual(missing_ranges([],0,4*HOUR),[(0,4*HOUR-1)])
        self.assertEqual(missing_ranges([HOUR//2,HOUR,2*HOUR,3*HOUR],0,4*HOUR),[])
        self.assertEqual(missing_ranges([0,2*HOUR,3*HOUR],0,4*HOUR),[(0,2*HOUR-1)])
    def test_incremental_no_duplicate_requests(self):
        store=MagicMock()
        client=MagicMock(requests=1,halted=False)
        client.pages.return_value=iter([{"rows":[{"time":0,"account_value":100},{"time":HOUR,"account_value":200}]}])
        rows={}
        def loader(*args): return sorted(rows.items())
        def saver(store,wallet,values): rows.update(values)
        with patch("whale_tracking.hyperdash_equity.load",side_effect=loader),patch("whale_tracking.hyperdash_equity.save",side_effect=saver):
            r=acquire(store,client,MARIA,0,2*HOUR,10)
            self.assertTrue(r["complete"])
            self.assertEqual(r["new_samples"],2)
            r=acquire(store,client,MARIA,0,2*HOUR,10)
            self.assertEqual(r["new_samples"],0)
            client.pages.assert_called_once()
    def raw(self):
        end=100*DAY
        t=end-HOUR
        f=dict(coin="BTC",oid=1,time=t,side="B",startPosition="0",sz="1",px="100")
        return dict(start=end-90*DAY,end=end,fills=[f],portfolio=[["allTime",{"accountValueHistory":[[t-HOUR,"1000"]]}]],
                    hyperdash_equity=[[t-1000,"2000"]],coverage_verified=False)
    def test_approval_and_premium_precedence(self):
        raw=self.raw()
        self.assertAlmostEqual(sizing(raw)[2]["ROP"]["mean"],.1)
        raw["hyperdash_equity_approved"]=True
        self.assertAlmostEqual(sizing(raw)[2]["ROP"]["mean"],.05)
    def test_no_future_equity_and_fallback(self):
        raw=self.raw(); raw["hyperdash_equity_approved"]=True
        raw["hyperdash_equity"]=[[raw["end"],2000]]
        self.assertAlmostEqual(sizing(raw)[2]["ROP"]["mean"],.1)
    def test_invalid_denominator(self):
        raw=self.raw(); raw["hyperdash_equity_approved"]=True
        raw["hyperdash_equity"]=[[raw["end"]-HOUR-1000,"0.00001"]]
        self.assertIsNone(sizing(raw)[2]["ROP"]["mean"])
    def test_stale_premium_fallback(self):
        raw=self.raw(); raw["hyperdash_equity_approved"]=True
        raw["hyperdash_equity"]=[[raw["end"]-4*HOUR,2000]]
        self.assertAlmostEqual(sizing(raw)[2]["ROP"]["mean"],.1)

if __name__=="__main__": unittest.main()
