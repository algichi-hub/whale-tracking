import io
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from whale_tracking.network import RateLimiter,request_json,estimate_weight
from whale_tracking.core import Store,collect

class FakeClock:
    def __init__(self): self.t=0
    def now(self): return self.t
    def sleep(self,s): self.t+=s

class TestNetwork(unittest.TestCase):
    def limiter(self,**kwargs):
        c=FakeClock()
        return RateLimiter(clock=c.now,sleep=c.sleep,**kwargs),c
    def test_budget(self):
        l,c=self.limiter()
        for _ in range(7): l.acquire(120)
        self.assertEqual(c.t,0)
        l.acquire(120)
        self.assertGreaterEqual(c.t,60)
        self.assertEqual(l.used,120)
    def test_retry_429(self):
        l,c=self.limiter()
        err=HTTPError("https://example.test",429,"rate",{"Retry-After":"75"},None)
        with patch("whale_tracking.network.urlopen",side_effect=[err,io.BytesIO(b"[]")]) as op:
            self.assertEqual(request_json({"type":"portfolio"},l),[])
            self.assertEqual(op.call_count,2)
        self.assertGreaterEqual(c.t,75)
        self.assertEqual(l.retry_count,1)
    def test_no_retry_400(self):
        l,c=self.limiter()
        with patch("whale_tracking.network.urlopen",side_effect=HTTPError("https://example.test",400,"bad",{},None)) as op:
            with self.assertRaises(HTTPError): request_json({"type":"portfolio"},l)
            self.assertEqual(op.call_count,1)
    def test_weights(self):
        self.assertEqual(estimate_weight({"type":"userFillsByTime"}),120)
        self.assertEqual(estimate_weight({"type":"clearinghouseState"}),2)
        self.assertEqual(estimate_weight({"type":"candleSnapshot"}),104)
    def test_incremental_retains_old(self):
        s=Store(":memory:"); w="0x"+"a"*40; end=100*86400000
        old={"time":end-2*86400000,"tid":1}
        new={"time":end-1000,"tid":2}
        s.put("wallet:"+w,dict(start=end-91*86400000,end=end-86400000,fills=[old],fill_audit=dict(sweep_finished=True)))
        try:
            with patch("whale_tracking.core.time.time",return_value=end/1000),patch("whale_tracking.core.free_request",side_effect=[[],{},[new]]) as req:
                r=collect(s,w,allow_network=True)
            self.assertEqual(r["fill_audit"]["mode"],"incremental")
            self.assertEqual(req.call_args.args[1]["startTime"],end-2*86400000)
            self.assertEqual(r["fills"],[old,new])
        finally: s.db.close()
    def test_page_saved_after_error(self):
        s=Store(":memory:"); w="0x"+"b"*40; end=100*86400000
        page=[dict(time=end-4000+i,tid=i) for i in range(2000)]
        try:
            with patch("whale_tracking.core.time.time",return_value=end/1000),patch("whale_tracking.core.free_request",side_effect=[[],{},page,RuntimeError("fail")]):
                with self.assertRaises(RuntimeError): collect(s,w,allow_network=True)
            self.assertEqual(len(s.get("fills_archive:"+w)),2000)
            self.assertIsNone(s.get("wallet:"+w))
            with patch("whale_tracking.core.time.time",return_value=end/1000),patch("whale_tracking.core.free_request",side_effect=[[],{},[page[-1]]]) as req:
                r=collect(s,w,allow_network=True)
            self.assertEqual(req.call_args.args[1]["startTime"],page[-1]["time"])
            self.assertEqual(len(r["fills"]),2000)
        finally: s.db.close()
