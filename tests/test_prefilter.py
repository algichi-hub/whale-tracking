import unittest
from unittest.mock import patch
from whale_tracking.prefilter import screen,DAY

CFG={"windows":{"7":{"max_orders":50},"30":{"max_orders":200},"60":{"max_orders":400},"90":{"min_orders":50,"max_orders":600}},"max_pages_per_window":2}
END=100*DAY
W="0x"+"1"*40

def fill(i,t,coin="BTC",oid=None):
    return {"coin":coin,"tid":i,"oid":i if oid is None else oid,"time":t}

class Store:
    def __init__(self,rows=()): self.rows=list(rows)
    def get(self,key): return self.rows

class PrefilterTests(unittest.TestCase):
    def test_existing_excess_stops_without_network(self):
        rows=[fill(i,END-1) for i in range(51)]
        with patch("whale_tracking.core.free_request",side_effect=AssertionError("network")):
            r=screen(Store(rows),W,END,CFG)
        self.assertEqual((r["status"],r["reason"],r["pages"]),("EXCLUDED","max_orders_7",0))

    def test_staged_intervals_and_dedup(self):
        rows=[fill(i,END-8*DAY) for i in range(60)]
        rows += [fill(100+i,END-8*DAY,oid=1) for i in range(100)]
        rows += [fill(300+i,END-1,"#123") for i in range(100)]
        def request(store,payload,*args):
            return [f for f in rows if payload["startTime"]<=f["time"]<=payload["endTime"]]
        with patch("whale_tracking.core.free_request",side_effect=request) as req:
            r=screen(Store(),W,END,CFG)
        self.assertEqual(r["status"],"COMPATIBLE")
        self.assertEqual(r["counts"],{"7":0,"30":60,"60":60,"90":60})
        self.assertEqual(req.call_count,4)
        intervals=[(c.args[1]["startTime"],c.args[1]["endTime"]) for c in req.call_args_list]
        self.assertEqual(intervals[0],(END-7*DAY,END))
        for a,b in zip(intervals,intervals[1:]): self.assertEqual(b[1],a[0]-1)

    def test_minimum_unknown(self):
        with patch("whale_tracking.core.free_request",return_value=[]):
            r=screen(Store(),W,END,CFG)
        self.assertEqual((r["status"],r["reason"]),("INDETERMINATE","minimum_not_verified"))

    def test_saturated_boundary_is_indeterminate(self):
        rows=[fill(i,END-7*DAY,oid=1) for i in range(2000)]
        with patch("whale_tracking.core.free_request",return_value=rows):
            r=screen(Store(),W,END,CFG)
        self.assertEqual((r["status"],r["reason"]),("INDETERMINATE","pagination_boundary_7"))

    def test_prior_finished_sweep_reused(self):
        rows=[fill(i,END-8*DAY,"xyz:SOXL") for i in range(60)]
        previous={"start":END-90*DAY,"end":END,"fill_audit":{"sweep_finished":True}}
        with patch("whale_tracking.core.free_request",side_effect=AssertionError("network")):
            r=screen(Store(rows),W,END,CFG,previous)
        self.assertEqual((r["status"],r["pages"]),("COMPATIBLE",0))

    def test_many_fills_do_not_exclude_low_order_count(self):
        rows=[fill(i,END-8*DAY,oid=i%60) for i in range(12000)]
        previous={"start":END-90*DAY,"end":END,"fill_audit":{"sweep_finished":True}}
        with patch("whale_tracking.core.free_request",side_effect=AssertionError("network")):
            r=screen(Store(rows),W,END,CFG,previous)
        self.assertEqual((r["status"],r["counts"]["90"],r["observed_fills"]),("COMPATIBLE",60,12000))

    def test_page_rejects_before_older_history(self):
        rows=[fill(i,END-1) for i in range(51)]
        with patch("whale_tracking.core.free_request",return_value=rows) as req:
            r=screen(Store(),W,END,CFG)
        self.assertEqual((r["status"],r["reason"],req.call_count),("EXCLUDED","max_orders_7",1))
