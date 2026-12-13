import unittest
from decimal import Decimal
from whale_tracking.risk_batch import inspect,compare
from whale_tracking.hyperdash_client import Incomplete,BudgetError
from whale_tracking.trades_batch import budget_check
W="0x"+"1"*40
T=1797149000000
def payload(rows,**kw):
    return dict(data=rows,meta=dict(dict(address=W,snapshot_time=T,sample=False),**kw))
def run(rows,**kw):return inspect(payload(rows,**kw),W,T-1,T+10)
class RiskBatchTests(unittest.TestCase):
    def test_projection(self):
        a=run([dict(coin="BTC")],btc_projection=True,btc_move="-0.1")
        self.assertEqual(a["projection"]["btc_move"],-.1)
        self.assertFalse(a["approved_kpis"])
    def test_missing_projection(self):
        self.assertIsNone(run([dict(coin="BTC")],btc_move="-0.1")["projection"]["btc_move"])
    def test_empty(self):
        self.assertEqual(run([])["status"],"NO_RISK_ROWS_RETURNED")
    def test_duplicate(self):
        a=run([dict(coin="BTC")]*2)
        self.assertEqual((a["duplicates"],a["row_reconciliation"]),(1,0))
    def test_negative(self):
        a=run([dict(coin="BTC",notional_usd="-1")])
        self.assertEqual(a["status"],"DATA_QUALITY_ERROR")
        self.assertEqual(a["row_reconciliation"],0)
    def test_ratios(self):
        a=run([dict(coin="BTC")],account_value="100",notional_usd="500",margin_used="50")
        self.assertEqual(a["effective_leverage_candidate"],Decimal(5))
        self.assertEqual(a["margin_ratio_candidate"],Decimal("0.5"))
    def test_zero_equity(self):
        self.assertIsNone(run([dict(coin="BTC")],account_value="0",notional_usd="500")["effective_leverage_candidate"])
    def test_wrong_wallet(self):
        with self.assertRaises(ValueError):inspect(payload([]),"0x"+"2"*40,T,T)
    def test_sample(self):
        with self.assertRaises(Incomplete):run([],sample=True)
    def test_stale(self):
        a=inspect(payload([]),W,T-1,T+3600001)
        self.assertEqual(a["freshness"],"STALE")
        self.assertEqual(compare(a,dict(observed_ms=T-60001))["status"],"NON_CONTEMPORANEOUS")
    def test_scope_unknown(self):
        a=run([dict(coin="xyz:NVDA")],account_value="100")
        p=dict(observed_ms=T,account_equity=Decimal(0),rows=[{}],margin_to_equity=None,dex_exposure={})
        c=compare(a,p)
        self.assertEqual(c["status"],"SCOPE_UNVERIFIED")
        self.assertTrue(c["portfolio_zero_with_positions"])
        self.assertFalse(c["approved"])
    def test_budget(self):
        with self.assertRaises(BudgetError):budget_check(100,20,90,11,120,30,30)
