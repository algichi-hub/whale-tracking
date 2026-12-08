import unittest
import json
from pathlib import Path
from whale_tracking.classification import bucket,validate_classification,order_features,classify
from whale_tracking.eligibility import admission,validate
from whale_tracking.presentation import tables

class TestClassification(unittest.TestCase):
    def setUp(self):
        self.cfg=validate_classification(json.loads(Path("config/classification.json").read_text(encoding="utf-8")))
    def test_seven_filters(self):
        c=validate(json.loads(Path("config/evaluation.json").read_text(encoding="utf-8")))
        self.assertTrue(all(len(p)==7 for p in c["profiles"].values()))
        self.assertEqual(c["simulation"]["capital"],1000)
    def test_boundaries(self):
        d=self.cfg["dimensions"]
        self.assertEqual(bucket(3,d["frequency"]["ranges"]),"Muy baja frecuencia")
        self.assertEqual(bucket(3.00001,d["frequency"]["ranges"]),"Baja frecuencia")
        self.assertEqual(bucket(72,d["style"]["ranges"]),"Swing")
        self.assertEqual(bucket(.2,d["risk"]["ranges"]),"Agresivo")
        self.assertIsNone(bucket(None,d["risk"]["ranges"]))
    def test_lower_bound_admission(self):
        rule=lambda op:dict(metric="orders_90d",enabled=True,op=op,value=15)
        self.assertEqual(admission({"orders_90d":20},{"n":rule("min")},False)["status"],"ELIGIBLE")
        self.assertEqual(admission({"orders_90d":10},{"n":rule("min")},False)["status"],"REVIEW_REQUIRED")
    def test_order_dedup(self):
        f=dict(coin="BTC",oid=1,tid=1,time=3600000)
        raw=dict(end=7200000,fills=[f,dict(f,tid=2),dict(f,oid=2,tid=3,coin="ETH")])
        r=order_features(raw)
        self.assertEqual(r["main_asset_ratio"],.5)
        self.assertEqual(r["dominant_hour_ratio"],1)
        self.assertEqual(r["average_weekly_orders_90d"],14/90)
    def test_provisional(self):
        r=classify({"profit_factor":4},{"score":90},{},self.cfg,False)
        self.assertEqual(r["dimensions"]["profitability"]["status"],"ESTIMATED")
        self.assertIsNone(r["dimensions"]["global"]["label"])
    def test_empty_tables(self):
        t=tables(dict(profile="copytrade",wallets=[dict(wallet="x",status="NO_DATA")]))
        self.assertEqual(t["wallets"][0]["status"],"NO_DATA")
        self.assertEqual(t["labels"],[])
