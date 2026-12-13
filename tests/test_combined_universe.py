import unittest
from unittest.mock import patch, Mock
from whale_tracking.combined_universe import normalize_capital, combine, summarize, validate_config, resume, admission_policy, order_config

def addr(i):
    return "0x"+format(i,"040x")

def capital():
    return {"data":[{"address":addr(i),"account_value":str(1000-i),"rank":999-i} for i in range(1,101)],
            "meta":{"sample":False}}

def cfg():
    return {"enabled":True,"protected_wallets_exempt":False,"windows":{
        str(d):{"max_orders":n} for d,n in ((7,50),(30,200),(60,400),(90,600))} | {}}

class CombinedUniverseTests(unittest.TestCase):
    def test_merge_and_rank_independence(self):
        c=normalize_capital(capital())
        rows=combine([(addr(i),i-99,{}) for i in range(100,200)],c)
        self.assertEqual(len(rows),199)
        m=dict(rows)
        self.assertEqual(m[addr(100)]["capital_rank"],100)
        self.assertEqual(m[addr(100)]["copy_rank"],1)
        self.assertEqual(m[addr(1)]["capital_rank"],1)
        self.assertEqual(m[addr(1)]["capital_metrics"]["rank"],998)

    def test_reject_partial_duplicate_sample_unsorted(self):
        for kind in ("partial","duplicate","sample","unsorted"):
            with self.subTest(kind=kind):
                p=capital()
                if kind=="partial": p["data"].pop()
                if kind=="duplicate": p["data"][-1]["address"]=p["data"][0]["address"]
                if kind=="sample": p["meta"]["sample"]=True
                if kind=="unsorted": p["data"][0]["account_value"]="1"
                with self.assertRaises(ValueError): normalize_capital(p)

    def test_prefilter_counts_and_validation(self):
        c=cfg(); c["windows"]["90"]["min_orders"]=50
        self.assertEqual(validate_config(c),c)
        self.assertEqual(summarize([addr(1),addr(2),addr(3)],{addr(1):{"status":"COMPATIBLE"},addr(2):{"status":"INDETERMINATE"}})["pending_count"],1)
        c["protected_wallets_exempt"]=True
        with self.assertRaises(ValueError): validate_config(c)
        with self.assertRaises(ValueError): summarize([addr(1)],{addr(2):{"status":"EXCLUDED"}})

    def test_resume_reuses_decisions_and_caps_wallets(self):
        c=cfg(); c["windows"]["90"]["min_orders"]=50
        ds={"prefilter_config":c,"strict_prefilter":True,"screening_run_id":2,
            "wallet_count":3,"window_end_ms":1,"prefilter":{addr(1):{"status":"COMPATIBLE"}}}
        store=Mock()
        store.db.execute.return_value.fetchone.return_value=(ds,)
        acquire=Mock(return_value={"status":"EXCLUDED","reason":"max_orders_7","fills":[1]})
        with patch("whale_tracking.combined_universe.load_members",return_value=[addr(1),addr(2),addr(3)]), patch("whale_tracking.combined_universe.persist",return_value="partial"):
            result=resume(store,9,1,acquire=acquire)
        self.assertEqual(acquire.call_count,1)
        self.assertEqual(acquire.call_args.args[1],addr(2))
        self.assertNotIn("fills",ds["prefilter"][addr(2)])
        self.assertEqual(result["pending_count"],1)
        self.assertEqual(result["accepted_count"],1)

    def test_failed_acquisition_is_not_a_decision(self):
        c=cfg(); c["windows"]["90"]["min_orders"]=50
        ds={"prefilter_config":c,"strict_prefilter":True,"screening_run_id":2,
            "wallet_count":1,"window_end_ms":1,"prefilter":{}}
        store=Mock()
        store.db.execute.return_value.fetchone.return_value=(ds,)
        with patch("whale_tracking.combined_universe.load_members",return_value=[addr(1)]), patch("whale_tracking.combined_universe.persist") as persist:
            with self.assertRaises(OSError): resume(store,9,acquire=Mock(side_effect=OSError("network")))
            persist.assert_not_called()
        self.assertEqual(ds["prefilter"],{})

    def test_default_or_policy(self):
        from whale_tracking.snapshot import config
        rule=admission_policy(config("prefilter"))
        self.assertEqual(rule, {"enabled":True,"admission_logic":"OR",
            "completed_trades":{"min_30d":3,"max_30d":100,"max_7d":25}})
        self.assertNotIn("completed_trades", order_config(config("prefilter")))

    def test_invalid_trade_thresholds(self):
        base={"enabled":True,"admission_logic":"OR","completed_trades":{"min_30d":3,"max_30d":100,"max_7d":25}}
        for value in (True,-1,101,"25"):
            bad={**base,"completed_trades":{**base["completed_trades"],"max_7d":value}}
            with self.assertRaises(ValueError): admission_policy(bad)
