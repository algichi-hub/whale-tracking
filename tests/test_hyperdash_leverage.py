import unittest
from decimal import Decimal
from unittest.mock import MagicMock
from whale_tracking.hyperdash_leverage import (EARLIEST,DAY,parse_actions,parse_positions,range_for,distribution,merge_margins,acquire_actions,save_positions)
from whale_tracking.hyperdash_client import Incomplete
T=EARLIEST+DAY
W="0x"+"1"*40
def action(**kw):
    r=dict(id="event",time=T,coin="BTC",action={"type":"updateLeverage","asset":0,"isCross":True,"leverage":20},response={"status":"ok"})
    r.update(kw);return r
def position(**kw):
    r=dict(kind="perp",coin="BTC",signed_size="2",leverage={"type":"cross","value":20},margin_usd="100",notional_usd="2000")
    r.update(kw);return r
def payload(rows):return {"data":rows,"meta":{"snapshot_time":T}}
class LeverageTests(unittest.TestCase):
    def test_action(self):
        r=parse_actions(payload([action()]),T,T,"updateLeverage")[0]
        self.assertEqual((r["mode"],r["leverage"],r["accepted"]),("cross",20,True))
    def test_rejected_action(self):
        self.assertFalse(parse_actions(payload([action(response={"status":"err"})]),T,T,"updateLeverage")[0]["accepted"])
    def test_unknown_response(self):
        self.assertIsNone(parse_actions(payload([action(response={})]),T,T,"updateLeverage")[0]["accepted"])
    def test_isolated_delta_not_usd(self):
        a=action(action={"type":"updateIsolatedMargin","asset":0,"ntli":-1000000})
        r=parse_actions(payload([a]),T,T,"updateIsolatedMargin")[0]
        self.assertEqual(r["delta"],Decimal(-1000000));self.assertIsNone(r["leverage"])
    def test_unknown_asset(self):
        self.assertIsNone(parse_actions(payload([action(coin=None)]),T,T,"updateLeverage")[0]["market"])
    def test_duplicate(self):
        self.assertEqual(len(parse_actions(payload([action(),action()]),T,T,"updateLeverage")),1)
    def test_conflict(self):
        with self.assertRaises(ValueError):parse_actions(payload([action(),action(response={"status":"err"})]),T,T,"updateLeverage")
    def test_outside_window(self):
        with self.assertRaises(ValueError):parse_actions(payload([action(time=T+1)]),T,T,"updateLeverage")
    def test_position(self):
        r=parse_positions(payload([position()]))[0]
        self.assertEqual((r["leverage"],r["margin_usd"],r["mode"]),(20,Decimal(100),"cross"))
    def test_hip3(self):
        r=parse_positions(payload([position(coin="xyz:TSLA",leverage={"type":"isolated","value":5})]))[0]
        self.assertEqual((r["coin"],r["mode"]),("xyz:TSLA","isolated"))
    def test_no_inferred_margin(self):
        r=parse_positions(payload([position(margin_usd=None)]))[0]
        self.assertIsNone(r["margin_usd"])
    def test_flat_and_spot(self):
        self.assertEqual(parse_positions(payload([position(signed_size=0),{"kind":"spot"}])),[])
    def test_invalid_leverage(self):
        for v in (0,-1,1.5,True):
            with self.assertRaises(ValueError):parse_positions(payload([position(leverage=v)]))
    def test_negative_margin(self):
        with self.assertRaises(ValueError):parse_positions(payload([position(margin_usd=-1)]))
    def test_range_floor_and_overlap(self):
        self.assertEqual(range_for({},0,T),(EARLIEST,T))
        self.assertEqual(range_for({"start":EARLIEST,"end":T},EARLIEST,T+DAY),(EARLIEST,T+DAY))
        self.assertIsNone(range_for({"start":EARLIEST,"end":T},EARLIEST,T))
    def test_distribution_ties(self):
        rows=parse_positions(payload([position(),position(coin="ETH",leverage=5)]))
        d=distribution(rows)["all_perps"]
        self.assertEqual(d["modes"],[5,20]);self.assertEqual(d["observations"],2)
    def test_distribution_conflict(self):
        rows=parse_positions(payload([position()]))
        d=distribution(rows+[dict(rows[0],leverage=10)])["BTC"]
        self.assertEqual(d["known_leverage"],0);self.assertEqual(d["conflicting_observations"],1)
    def test_merge_precedence(self):
        existing=[dict(time=T,coin="BTC",margin_usd=80)]
        self.assertEqual(merge_margins(existing,parse_positions(payload([position()]))),existing)
    def test_merge_new_margin(self):
        self.assertEqual(merge_margins([],parse_positions(payload([position()])))[0]["margin_usd"],100)
    def test_replay(self):
        s=MagicMock();s.db.execute.return_value.fetchone.return_value=({"start":EARLIEST,"end":T},)
        c=MagicMock()
        self.assertEqual(acquire_actions(s,c,W,EARLIEST,T,"updateLeverage",1)["http_requests"],0)
        c.pages.assert_not_called()
    def test_interrupt_no_checkpoint(self):
        s=MagicMock();s.db.execute.return_value.fetchone.return_value=None
        c=MagicMock(requests=0)
        def pages(*a,**k):
            yield payload([action()])
            raise Incomplete("interrupt")
        c.pages.side_effect=pages
        with self.assertRaises(Incomplete):acquire_actions(s,c,W,EARLIEST,T,"updateLeverage",1)
        self.assertEqual(s.db.execute.call_count,1)
        s.db.cursor.return_value.__enter__.return_value.executemany.assert_called_once()
    def test_position_sql_idempotence(self):
        s=MagicMock();save_positions(s,W,parse_positions(payload([position()])))
        sql,_=s.db.cursor.return_value.__enter__.return_value.executemany.call_args.args
        self.assertIn("ON CONFLICT DO NOTHING",sql)

    def test_real_portfolio_contract(self):
        p={"data":[{"dex":"native","coin":"BTC","kind":"perp","size":"-0.593260","value":"28341.216720","leverage":20,"margin_used":"1417.06083600","leverage_type":"cross"}],"meta":{"as_of":1797106489735,"address":W,"sample":False},"has_more":False,"next_cursor":None}
        row=parse_positions(p,W)[0]
        self.assertEqual((row["time"],row["size"],row["mode"],row["leverage"],row["margin_usd"],row["notional"]),(1797106489735,Decimal("-0.593260"),"cross",20,Decimal("1417.06083600"),Decimal("28341.216720")))
    def test_portfolio_wrong_wallet(self):
        p=payload([position()])
        p["meta"]["address"]="0x"+"2"*40
        with self.assertRaises(ValueError):parse_positions(p,W)
    def test_portfolio_sample_and_continuation(self):
        for extra in ({"has_more":True},{"next_cursor":"x"}):
            with self.assertRaises(ValueError):parse_positions(dict(payload([position()]),**extra),W)
        p=payload([position()]);p["meta"]["sample"]=True
        with self.assertRaises(ValueError):parse_positions(p,W)
