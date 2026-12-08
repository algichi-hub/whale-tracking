import unittest
from whale_tracking.advanced import close_orders,stats,portfolio_metrics

def fill(t,oid,old,side,size,pnl,fee):
    return dict(coin="BTC",tid=t,oid=oid,time=t,startPosition=str(old),side=side,sz=str(size),px="100",closedPnl=str(pnl),fee=str(fee),feeToken="USDC")

class TestAdvanced(unittest.TestCase):
    def test_partial_orders(self):
        rows=close_orders([fill(1,1,2,"A",1,10,1),fill(2,1,1,"A",0.5,5,0.5)])
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["pnl"],13.5)
        self.assertEqual(rows[0]["notional"],150)
    def test_flip_allocates_fee(self):
        rows=close_orders([fill(1,1,1,"A",2,10,2)])
        self.assertEqual(rows[0]["pnl"],9)
    def test_low_win_rate_can_profit(self):
        s=stats([{"pnl":10,"notional":100},{"pnl":-1,"notional":100},{"pnl":-1,"notional":100}])
        self.assertAlmostEqual(s["win_rate"],1/3)
        self.assertEqual(s["profit_factor"],5)
        self.assertAlmostEqual(s["break_even_win_rate"],1/11)
    def test_empty(self):
        self.assertIsNone(stats([])["win_rate"])
    def test_sampled_drawdown(self):
        raw={"start":0,"portfolio":[["perpMonth",{"accountValueHistory":[[1,"100"],[2,"130"],[3,"110"]],"pnlHistory":[[1,"0"],[2,"30"],[3,"10"]]}]]}
        s=portfolio_metrics(raw)["perpMonth"]
        self.assertEqual(s["pnl_drawdown_usd"],20)
        self.assertEqual(s["implied_net_flow"],0)
