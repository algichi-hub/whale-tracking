import unittest
from whale_tracking.portfolio_history import window,portfolio_window,DAY
from whale_tracking.eligibility import admission,copy_score
class TestPortfolioHistory(unittest.TestCase):
    def test_withdrawal_not_loss(self):
        r=window([(0,100,0),(DAY,50,0),(2*DAY,45,-5)],0,2*DAY)
        self.assertAlmostEqual(r["drawdown"],.1)
        self.assertEqual(r["pnl"],-5)
        self.assertEqual(r["implied_flow"],-50)
    def test_deposit_not_profit(self):
        r=window([(0,100,0),(DAY,200,0),(2*DAY,220,20)],0,2*DAY)
        self.assertEqual(r["pnl"],20)
        self.assertEqual(r["drawdown"],0)
    def test_gap_and_no_extrapolation(self):
        self.assertIsNone(window([(0,100,0),(9*DAY,100,0)],0,9*DAY))
        self.assertIsNone(window([(DAY,100,0),(2*DAY,100,0)],0,2*DAY))
    def test_90_days_independent_of_fills(self):
        p=[[i*DAY,str(100+i)] for i in range(91)]
        pnl=[[i*DAY,str(i)] for i in range(91)]
        m,a=portfolio_window(dict(end=90*DAY,portfolio=[["perpAllTime",dict(accountValueHistory=p,pnlHistory=pnl)]]))
        self.assertEqual(m["pnl_90d"],90)
        self.assertEqual(m["positive_blocks"],3)
        self.assertEqual(m["drawdown_90d"],0)
    def test_estimate_not_verified(self):
        m=dict(drawdown_90d=.1,quality={"drawdown_90d":"ESTIMATED"})
        r=admission(m,{"dd":dict(metric="drawdown_90d",enabled=True,op="max",value=.2)},True)
        self.assertEqual(r["status"],"REVIEW_REQUIRED")
        s=copy_score(m,dict(weights={"drawdown_90d":100},normalization={"drawdown_90d":[.3,0]}),True)
        self.assertIsNone(s["score"])
        self.assertEqual(s["lower_bound"],0)
