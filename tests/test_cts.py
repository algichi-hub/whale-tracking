import unittest
import json
from pathlib import Path
from whale_tracking.eligibility import copy_score,validate
from whale_tracking.presentation import tables

class TestCTS(unittest.TestCase):
    def setUp(self):
        self.cfg=validate(json.loads(Path("config/evaluation.json").read_text(encoding="utf-8")))
    def test_default_risk_penalizes(self):
        good=copy_score(dict(profit_factor=4,adverse_ratio=.1,exposure=1),self.cfg)
        bad=copy_score(dict(profit_factor=4,adverse_ratio=.98,exposure=12),self.cfg)
        self.assertGreater(good["provisional_points"],bad["provisional_points"])
        self.assertEqual(bad["components"]["adverse_ratio"],0)
        self.assertEqual(bad["components"]["exposure"],0)
    def test_unverified_bounds(self):
        s=copy_score(dict(profit_factor=4,exposure=12,orders_7d=49),self.cfg,False)
        self.assertIsNone(s["score"])
        self.assertEqual(s["lower_bound"],0)
        self.assertEqual(s["upper_bound"],85)
        self.assertEqual(s["verified_coverage_pct"],10)
    def test_weights_editable(self):
        cfg=dict(weights={"x":100,"y":0},normalization={"x":[0,1],"y":[0,1]})
        s=copy_score({"x":.7},cfg)
        self.assertEqual(s["score"],70)
        self.assertEqual(s["coverage_pct"],100)
    def test_invalid_sum(self):
        self.cfg["weights"]["profit_factor"]+=1
        with self.assertRaises(ValueError): validate(self.cfg)
    def test_component_export(self):
        s=copy_score(dict(exposure=1),self.cfg,False)
        t=tables(dict(profile="copytrade",wallets=[dict(wallet="x",status="REVIEW_REQUIRED",copy_trade_score=s)]))
        self.assertEqual(len(t["cts_components"]),10)
        self.assertEqual(t["wallets"][0]["cts_verified_coverage"],10)
