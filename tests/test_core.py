import unittest
import tempfile
import json
from pathlib import Path
from unittest.mock import patch
from whale_tracking.core import Store,address,free_request,reconstruct,metrics

def fill(t,old,side,size,px,pnl=0,fee=0):
    return dict(coin="BTC",tid=t,time=t,startPosition=str(old),side=side,sz=str(size),px=str(px),closedPnl=str(pnl),fee=str(fee))

class TestCore(unittest.TestCase):
    def test_address(self):
        self.assertEqual(address("0x"+"A"*40),"0x"+"a"*40)
        with self.assertRaises(ValueError): address("bad")
    def test_no_network(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/"cache.sqlite")
            with patch("whale_tracking.core.urlopen") as mock:
                with self.assertRaises(RuntimeError): free_request(s,{"type":"portfolio"})
                mock.assert_not_called()
    def test_cache(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/"cache.sqlite")
            s.put('hl:{"type": "portfolio"}',[])
            self.assertEqual(free_request(s,{"type":"portfolio"}),[])
    def test_partial(self):
        tr,ad,u=reconstruct([fill(1,0,"B",2,100,fee=2),fill(2,2,"A",1,110,10,1),fill(3,1,"A",1,120,20,1)])
        self.assertEqual(len(tr),1); self.assertEqual(tr[0]["pnl"],26)
    def test_adverse(self):
        tr,ad,u=reconstruct([fill(1,0,"B",1,100),fill(2,1,"B",1,90)])
        self.assertTrue(ad[0]["adverse"])
    def test_flip(self):
        tr,ad,u=reconstruct([fill(1,0,"B",1,100),fill(2,1,"A",2,90,-10,2),fill(3,-1,"B",1,80,10,1)])
        self.assertEqual([x["pnl"] for x in tr],[-11,8])
    def test_unknown(self):
        tr,ad,u=reconstruct([fill(1,1,"A",1,100,5)])
        self.assertEqual(tr,[]); self.assertEqual(u,1)
    def test_unverified(self):
        cfg=json.loads(Path("config/screening.json").read_text())
        self.assertEqual(metrics([],[],cfg)["status"],"REVIEW_REQUIRED")
