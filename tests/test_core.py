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
            try:
                with patch("whale_tracking.core.urlopen") as mock:
                    with self.assertRaises(RuntimeError): free_request(s,{"type":"portfolio"})
                    mock.assert_not_called()
            finally:
                s.db.close()
    def test_cache(self):
        with tempfile.TemporaryDirectory() as d:
            s=Store(Path(d)/"cache.sqlite")
            try:
                s.put('hl:{"type": "portfolio"}',[])
                self.assertEqual(free_request(s,{"type":"portfolio"}),[])
            finally:
                s.db.close()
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

    def test_same_millisecond_shuffled_tid(self):
        a=fill(1,0,"B",1,100); a["tid"]=90; a["oid"]=1
        b=fill(1,1,"B",1,101); b["tid"]=10; b["oid"]=1
        c=fill(2,2,"A",2,110,19)
        tr,ad,u=reconstruct([b,a,c])
        self.assertEqual(len(tr),1)
        self.assertEqual(tr[0]["pnl"],19)
        self.assertEqual(ad,[])
        self.assertEqual(u,0)

    def test_add_partial_fills_single_order(self):
        a=fill(1,0,"B",1,100)
        b=fill(2,1,"B",0.5,90); b["oid"]=20
        c=fill(3,1.5,"B",0.5,95); c["oid"]=20
        tr,ad,u=reconstruct([a,b,c])
        self.assertEqual(len(ad),1)
        self.assertTrue(ad[0]["adverse"])
        self.assertEqual(ad[0]["increase"],1)

    def test_ambiguous_group_not_invented(self):
        a=fill(1,0,"B",1,100)
        b=fill(1,0,"B",2,100)
        tr,ad,u=reconstruct([a,b])
        self.assertEqual(tr,[])
        self.assertEqual(u,1)
