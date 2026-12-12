import unittest
from decimal import Decimal
from unittest.mock import MagicMock,patch
from whale_tracking.hyperdash_trades import parse_page,next_range,acquire,compare,save,DAY
from whale_tracking.hyperdash_client import Incomplete
W="0x"+"1"*40
def trade(**kw):
    return dict({"id":"1","coin":"BTC","side":"long","open_time":100,"close_time":200,"entry_px":"100","exit_px":"110","size":"2","net_pnl":"19","fees":"2","funding_pnl":"1"},**kw)
def fill(t,side,start,pnl,fee):
    return dict(coin="BTC",tid=t,oid=t,time=t,side=side,startPosition=str(start),sz="2",px="100",closedPnl=str(pnl),fee=str(fee))
class TradesTests(unittest.TestCase):
    def test_normalize(self):
        r=parse_page({"data":[trade()]},0,300)[0]
        self.assertEqual((r["notional"],r["net"],r["funding"]),(Decimal(200),Decimal(19),Decimal(1)))
    def test_duplicate(self):
        self.assertEqual(len(parse_page([trade(),trade()],0,300)),1)
    def test_conflict(self):
        with self.assertRaises(ValueError): parse_page([trade(),trade(net_pnl="9")],0,300)
    def test_invalid(self):
        for row in (trade(side="x"),trade(entry_px="bad"),trade(exit_px="0"),trade(close_time=301),trade(open_time=201),trade(net_pnl="NaN"),trade(id="")):
            with self.subTest(row=row),self.assertRaises(ValueError): parse_page([row],0,300)
    def test_truncated(self):
        with self.assertRaises(ValueError): parse_page({"rows":[],"meta":{"truncated":True}},0,300)
    def test_missing_pnl(self):
        self.assertIsNone(parse_page([trade(net_pnl=None)],0,300)[0]["net"])
    def test_prior_open(self):
        self.assertEqual(parse_page([trade()],150,300)[0]["open"],100)
    def test_ranges(self):
        self.assertIsNone(next_range({"start":0,"end":10*DAY},DAY,10*DAY))
        self.assertEqual(next_range({"start":0,"end":10*DAY},DAY,11*DAY),(9*DAY,11*DAY))
        self.assertEqual(next_range({},DAY,11*DAY),(DAY,11*DAY))
    def test_invalid_window(self):
        with self.assertRaises(ValueError): next_range({},0,91*DAY)
    def test_complete_replay(self):
        s=MagicMock(); c=MagicMock(requests=0)
        with patch("whale_tracking.hyperdash_trades.checkpoint",return_value={"start":0,"end":300}):
            self.assertEqual(acquire(s,c,W,0,300,1)["pages"],0)
        c.pages.assert_not_called()
    def test_interruption_preserves_page_not_checkpoint(self):
        s=MagicMock(); c=MagicMock(requests=1)
        def pages(*a,**k):
            yield [trade()]
            raise Incomplete("interrupted")
        c.pages.side_effect=pages
        with patch("whale_tracking.hyperdash_trades.checkpoint",return_value={}),patch("whale_tracking.hyperdash_trades.save") as persist:
            with self.assertRaises(Incomplete): acquire(s,c,W,0,300,1)
            persist.assert_called_once()
            s.db.execute.assert_not_called()
    def test_empty_success_checkpoint(self):
        s=MagicMock(); c=MagicMock(requests=1); c.pages.return_value=iter([[]])
        with patch("whale_tracking.hyperdash_trades.checkpoint",return_value={}),patch("whale_tracking.hyperdash_trades.save"):
            self.assertTrue(acquire(s,c,W,0,300,1)["complete"])
        s.db.execute.assert_called_once()
    def test_reconcile(self):
        raw={"fills":[fill(100,"B",0,0,1),fill(200,"A",2,20,1)]}
        remote=parse_page([trade()],0,300)
        r=compare(raw,remote,0,300)
        self.assertEqual((r["exact_matches"],r["comparable_pnl"],r["mean_abs_pnl_difference"]),(1,1,0))
    def test_ambiguous_and_boundary(self):
        raw={"fills":[fill(100,"B",0,0,1),fill(200,"A",2,20,1)]}
        remote=parse_page([trade(),trade(id="2"),trade(id="3",open_time=0)],50,300)
        r=compare(raw,remote,50,300)
        self.assertEqual((r["exact_matches"],r["ambiguous_keys"],r["provider_opened_before_window"]),(0,1,1))
    def test_no_funding_comparison(self):
        raw={"fills":[fill(100,"B",0,0,1),fill(200,"A",2,20,1)]}
        r=compare(raw,parse_page([trade(funding_pnl=None)],0,300),0,300)
        self.assertEqual(r["comparable_pnl"],0)
    def test_insert_idempotent_sql(self):
        s=MagicMock()
        save(s,W,parse_page([trade()],0,300))
        sql,rows=s.db.cursor.return_value.__enter__.return_value.executemany.call_args.args
        self.assertIn("ON CONFLICT(address,source,trade_id) DO NOTHING",sql)
        self.assertEqual(len(rows),1)
