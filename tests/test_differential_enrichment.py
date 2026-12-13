import unittest
from unittest.mock import Mock, patch
from whale_tracking.differential_enrichment import validate_manifest,load_context,run

def addr(i): return "0x"+format(i,"040x")

def manifest():
    return dict(manifest_version=1,historical_depth_days=88,calendar_depth_days=87,
        window_end_ms=1797105600000,source_snapshot_id=8,prefilter_run_id=9,screening_run_id=2,
        source_wallets=[addr(1)],new_wallets=[addr(2)],wallet_count=2,inherited_count=1,new_count=1,
        members={addr(1):dict(inherited=True,admission_status="COMPATIBLE_ORDERS",order_status="COMPATIBLE",trade_status="INDETERMINATE"),
                 addr(2):dict(inherited=False,admission_status="COMPATIBLE_TRADES",order_status="EXCLUDED",trade_status="COMPATIBLE")})

class DifferentialTests(unittest.TestCase):
    def test_partition(self):
        self.assertEqual(validate_manifest(manifest()),([addr(1)],[addr(2)]))
    def test_invalid_partition(self):
        d=manifest();d["new_wallets"]=[addr(1)]
        with self.assertRaises(ValueError):validate_manifest(d)
    def test_invalid_admission(self):
        d=manifest();d["members"][addr(2)]["trade_status"]="EXCLUDED"
        with self.assertRaises(ValueError):validate_manifest(d)
    def test_pilot_source_and_depth(self):
        d=manifest();s=Mock();s.db.execute.return_value.fetchone.return_value=({"window_end_ms":d["window_end_ms"]},)
        with patch("whale_tracking.full_enrichment.eligible",return_value=[addr(1)]):
            self.assertEqual(load_context(s,10,d,88),([addr(2)],8,[addr(1)]))
            with self.assertRaises(ValueError):load_context(s,10,d,87)
            self.assertEqual(load_context(s,10,d,87,"pnl_calendar"),([addr(2)],8,[addr(1)]))
    def test_inherited_wallet_cannot_be_acquired(self):
        with patch("whale_tracking.differential_enrichment.load_manifest",return_value=(manifest(),[addr(1)],[addr(2)])):
            with self.assertRaises(ValueError):run(Mock(),10,dataset="equity_history",wallets=[addr(1)])
    def test_missing_budget_blocks(self):
        with patch("whale_tracking.differential_enrichment.load_manifest",return_value=(manifest(),[addr(1)],[addr(2)])):
            with self.assertRaises(ValueError):run(Mock(),10,dataset="equity_history",execute=True)
    def test_quote_dispatch_no_execution(self):
        with patch("whale_tracking.differential_enrichment.load_manifest",return_value=(manifest(),[addr(1)],[addr(2)])), patch("whale_tracking.pnl_batch.batch",return_value={}) as batch,patch("whale_tracking.pnl_batch.compact",return_value={}):
            run(Mock(),10,dataset="pnl_calendar",quote_only=True)
            self.assertEqual(batch.call_args.kwargs["depth"],87)
            self.assertTrue(batch.call_args.kwargs["quote_only"])
            self.assertFalse(batch.call_args.kwargs["execute"])
