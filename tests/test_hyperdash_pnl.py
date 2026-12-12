import unittest
from datetime import date,timedelta
from decimal import Decimal
from unittest.mock import MagicMock,patch
from whale_tracking.hyperdash_pnl import CALENDAR,PERP,parse,missing,evaluate_window,acquire,summary,approved_metrics
from whale_tracking.hyperdash_client import Incomplete
D=date(2026,12,1)
E=D+timedelta(days=1)
P=D-timedelta(days=1)
W="0x"+"1"*40
def row(d,e,p,f):
    return dict(day=d,equity=Decimal(str(e)) if e is not None else None,pnl=Decimal(str(p)),flow=Decimal(str(f)) if f is not None else None,raw={})
def wire(d,e,p,f):
    return dict(day=d.isoformat(),account_value=str(e),pnl=str(p),net_flows=str(f))
class PnlTests(unittest.TestCase):
    def test_parse(self):
        r=parse({"data":[wire(D,110,0,10)]},CALENDAR,D,E)[0]
        self.assertEqual((r["equity"],r["pnl"],r["flow"]),(Decimal(110),Decimal(0),Decimal(10)))
    def test_perp_scope(self):
        r=parse({"rows":[wire(D,110,5,10)]},PERP,D,E)[0]
        self.assertEqual(r["pnl"],5);self.assertIsNone(r["equity"]);self.assertIsNone(r["flow"])
    def test_invalid(self):
        for v in ("NaN","Infinity","bad"):
            with self.assertRaises(ValueError): parse({"rows":[wire(D,100,v,0)]},CALENDAR,D,E)
    def test_truncated(self):
        with self.assertRaises(ValueError): parse({"rows":[],"meta":{"truncated":True}},CALENDAR,D,E)
    def test_duplicate(self):
        a=wire(D,100,0,0)
        self.assertEqual(len(parse({"rows":[a,a]},CALENDAR,D,E)),1)
        with self.assertRaises(ValueError): parse({"rows":[a,wire(D,101,1,0)]},CALENDAR,D,E)
    def test_outside_window(self):
        with self.assertRaises(ValueError): parse({"rows":[wire(P,100,0,0)]},CALENDAR,D,E)
    def test_deposit_withdrawal(self):
        r=evaluate_window([row(P,100,0,0),row(D,200,0,100),row(E,80,0,-120)],D,E)
        self.assertEqual((r["pnl"],r["drawdown"]),(0,0))
    def test_loss_with_deposit(self):
        r=evaluate_window([row(P,100,0,0),row(D,150,-10,60)],D,D)
        self.assertAlmostEqual(r["drawdown"],.1)
    def test_drawdown_peak(self):
        r=evaluate_window([row(P,100,0,0),row(D,120,20,0),row(E,90,-30,0)],D,E)
        self.assertAlmostEqual(r["drawdown"],.25)
    def test_flow_mismatch(self):
        r=evaluate_window([row(P,100,0,0),row(D,150,0,0)],D,D)
        self.assertIsNone(r["drawdown"]);self.assertEqual(r["flow_mismatches"],[D.isoformat()])
    def test_missing_baseline(self):
        self.assertIsNone(evaluate_window([row(D,100,0,0)],D,D)["drawdown"])
    def test_missing_flow(self):
        self.assertIsNone(evaluate_window([row(P,100,0,0),row(D,100,0,None)],D,D)["drawdown"])
    def test_zero_equity(self):
        self.assertIsNone(evaluate_window([row(P,0,0,0),row(D,100,0,100)],D,D)["drawdown"])
    def test_missing_days_no_zero_fill(self):
        self.assertEqual(missing([row(D,100,0,0)],D,E),[E])
        self.assertIsNone(summary([row(D,100,0,0)],D,E))
    def test_summary(self):
        self.assertEqual(summary([row(D,None,3,None),row(E,None,-1,None)],D,E),2)
    def test_replay_no_network(self):
        c=MagicMock()
        with patch("whale_tracking.hyperdash_pnl.load",return_value=[row(D,100,0,0)]):
            self.assertEqual(acquire(MagicMock(),c,W,CALENDAR,D,D,1)["http_requests"],0)
        c.pages.assert_not_called()
    def test_interruption(self):
        c=MagicMock(requests=1)
        def pages(*a,**k):
            yield {"rows":[wire(D,100,0,0)]}
            raise Incomplete("interrupted")
        c.pages.side_effect=pages
        with patch("whale_tracking.hyperdash_pnl.load",return_value=[]),patch("whale_tracking.hyperdash_pnl.save") as save:
            with self.assertRaises(Incomplete): acquire(MagicMock(),c,W,CALENDAR,D,E,1)
            save.assert_called_once()
    def test_unapproved(self):
        self.assertEqual(approved_metrics({}),({},None))
    def test_approval_preserves_scope(self):
        end=date(2026,12,12)
        ms=int(__import__("datetime").datetime(2026,12,12,tzinfo=__import__("datetime").timezone.utc).timestamp()*1000)
        rows=[row(end-timedelta(days=i),100,0,0) for i in range(1,92)]
        m,a=approved_metrics({"end":ms,"hyperdash_pnl_approved":True,"hyperdash_pnl_calendar":rows})
        self.assertEqual(m,{"drawdown_30d":0,"drawdown_90d":0})
        self.assertEqual(a["quality"],"ESTIMATED")
