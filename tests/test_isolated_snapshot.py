"""Opt-in synthetic end-to-end test. Never uses production credentials or network APIs."""
import os
import unittest
from unittest.mock import patch
from psycopg.conninfo import conninfo_to_dict
from whale_tracking.neon_store import NeonStore
from whale_tracking.snapshot import main
from whale_tracking.market_data import HOUR
from whale_tracking.persist_results import persist_results
from whale_tracking.sizing_metrics import sizing

@unittest.skipUnless(os.environ.get("WHALE_TEST_ISOLATED")=="1","Isolated database test disabled")
class IsolatedSnapshotTests(unittest.TestCase):
    def test_pipeline_resume_and_kpis(self):
        importer=os.environ["WHALE_TEST_IMPORTER_URL"]
        analytics=os.environ["WHALE_TEST_ANALYTICS_URL"]
        # Explicit allowlist of the isolated endpoint, never the main endpoint.
        expected=os.environ["WHALE_TEST_BRANCH_HOST"]
        self.assertEqual(expected,"ep-blue-forest-bhv3q9gy.c-10.eu-central-1.aws.neon.tech")
        for dsn in (importer,analytics):
            host=conninfo_to_dict(dsn).get("host")
            self.assertEqual(host,expected)
            self.assertTrue(host and host.startswith("ep-") and "falling-truth" not in host)
        # A fresh non-overlapping synthetic window makes retries independent of
        # previous failed or successful runs, without deleting any fixtures.
        s=NeonStore(importer)
        try:
            last=s.db.execute("SELECT max(window_end_ms) FROM whale.wallet_collection").fetchone()[0]
        finally:
            s.close()
        end=max(1800000000000,(last or 0)+91*24*HOUR)//HOUR*HOUR
        first_tid=end//HOUR*10
        def free(store,payload,allow_network=False,ttl=3600):
            typ=payload["type"]
            if typ=="portfolio":
                return [["allTime",{"accountValueHistory":[[end-2000,"1000"]],"pnlHistory":[]}]]
            if typ=="clearinghouseState":
                return {"time":end-500,"marginSummary":{"accountValue":"1000","totalNtlPos":"100","totalMarginUsed":"20"},"assetPositions":[{"position":{"coin":"SOXL" if payload.get("dex") else "BTC","marginUsed":"20","szi":"1","unrealizedPnl":"0"}}]}
            if typ=="userFillsByTime":
                return [dict(coin=c,tid=first_tid+i,oid=first_tid+i,time=end-1000,side="B",startPosition="0",sz="1",px="100",closedPnl="0",fee="0",feeToken="USDC") for i,c in enumerate(("BTC","xyz:SOXL"),1)]
            raise AssertionError(typ)
        def candles(a,b,limiter):
            return [dict(t=t,T=t+HOUR-1,s="BTC",i="1h",o="100",h="101",l="99",c="100",v="1") for t in range(a,b,HOUR)]
        with patch.dict(os.environ,{"WHALE_DATABASE_URL":importer,"WHALE_ANALYTICS_DATABASE_URL":analytics}), patch("whale_tracking.core.free_request",side_effect=free), patch("whale_tracking.market_data.request",side_effect=candles), patch("whale_tracking.snapshot.fetch",side_effect=AssertionError("Paid call forbidden")), patch("whale_tracking.snapshot.time.time",return_value=end/1000):
            import whale_tracking.snapshot as worker
            original=worker.collect
            original_config=worker.config
            calls=[]
            def interrupted(*args,**kwargs):
                if calls: raise RuntimeError("synthetic interruption")
                calls.append(args[1])
                return original(*args,**kwargs)
            # This fixture has two orders per wallet; exercise the original full pipeline
            # independently of the frequency policy (covered in test_prefilter).
            def fixture_config(name):
                return {"enabled":False} if name=="prefilter" else original_config(name)
            with patch.object(worker,"config",side_effect=fixture_config), patch.object(worker,"collect",side_effect=interrupted):
                with self.assertRaisesRegex(RuntimeError,"synthetic interruption"):
                    main(["--allow-network","--pilot"])
            with patch.object(worker,"config",side_effect=fixture_config), patch.object(worker,"collect",wraps=original) as resumed:
                main(["--allow-network","--pilot"])
                self.assertNotIn(calls[0],[c.args[1] for c in resumed.call_args_list])
            s=NeonStore(importer)
            try:
                raw=s.get("wallet:"+calls[0])
                self.assertEqual(len(raw["fills"]),2)
                self.assertEqual({m["coin"] for m in raw["historical_position_margins"]},{"BTC","xyz:SOXL"})
                k=sizing(raw,capital=1000,allocation=.5)[2]
                self.assertAlmostEqual(k["ROP"]["mean"],.1)
                self.assertAlmostEqual(k["RPP"]["mean"],.1)
                self.assertAlmostEqual(k["RMP"]["mean"],.02)
                self.assertAlmostEqual(k["CMR"]["p90"],200)
                self.assertEqual(k["POR"],100)
            finally: s.close()
            s=NeonStore(analytics)
            try:
                self.assertEqual(s.db.execute("SELECT count(*) FROM whale.evaluation_results WHERE window_end_ms=%s",(end,)).fetchone()[0],90)
            finally: s.close()
