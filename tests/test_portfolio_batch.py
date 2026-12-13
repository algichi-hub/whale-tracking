import unittest
from decimal import Decimal
from whale_tracking.portfolio_batch import inspect
from whale_tracking.trades_batch import budget_check
from whale_tracking.hyperdash_client import BudgetError,Incomplete
W="0x"+"1"*40
T=1797106489735
def pos(**kw):
    return dict(dict(dex="native",coin="BTC",kind="perp",size="-0.5",value="1000",leverage=20,margin_used="50",leverage_type="cross"),**kw)
def payload(rows,**meta):
    return dict(data=rows,meta=dict(dict(as_of=T,address=W,sample=False),**meta),has_more=False,next_cursor=None)
def run(rows,**meta):return inspect(payload(rows,**meta),W,T-1,T+100)
class PortfolioBatchTests(unittest.TestCase):
    def test_exposure(self):
        a=run([pos()],account_value="200")
        self.assertEqual(a["effective_leverage"],Decimal(5))
        self.assertEqual(a["margin_to_equity"],Decimal("0.25"))
        self.assertEqual(a["margin_modes"],{"cross":1})
    def test_missing_equity(self):
        self.assertIsNone(run([pos()])["effective_leverage"])
    def test_unknown_notional(self):
        self.assertIsNone(run([pos(value=None)],account_value="200")["effective_leverage"])
    def test_stale(self):
        a=inspect(payload([pos()]),W,T-1,T+3600001)
        self.assertEqual(a["freshness"],"STALE")
        self.assertEqual(a["snapshot_relation"],"AFTER_SNAPSHOT")
    def test_wrong_wallet(self):
        with self.assertRaises(ValueError):inspect(payload([]), "0x"+"2"*40,T,T)
    def test_sample(self):
        with self.assertRaises(ValueError):run([],sample=True)
    def test_quarantine(self):
        a=run([pos(),pos(coin="ETH",margin_used="-1")])
        self.assertEqual(a["status"],"DATA_QUALITY_ERROR")
        self.assertIsNone(a["gross_notional"])
        self.assertEqual(a["row_reconciliation"],0)
    def test_dedup(self):
        a=run([pos(),pos(),dict(kind="spot"),pos(coin="ETH",size="0")])
        self.assertEqual((a["duplicates"],a["spot_rows"],a["flat_rows"],a["row_reconciliation"]),(1,1,1,0))
    def test_conflict(self):
        with self.assertRaises(ValueError):run([pos(),pos(value="2000")])
    def test_dex(self):
        a=run([pos(coin="xyz:NVDA",dex="xyz",leverage_type="isolated")])
        self.assertEqual(a["dex_exposure"]["xyz"]["positions"],1)
    def test_budget(self):
        with self.assertRaises(BudgetError):budget_check(100,20,90,81,500,100,500)
    def test_empty(self):
        self.assertEqual(run([])["status"],"NO_PERP_POSITIONS_RETURNED")
