import unittest
from unittest.mock import MagicMock,patch
from whale_tracking.market_catalog import parse,venue,digest,parse_mapping,resolve,classified_stats,publish,acquire
from whale_tracking.hyperdash_client import Incomplete
T=1797000000000
def row(**kw):
    return dict({"coin":"xyz:NVDA","updated_at":T,"asset_class":"stocks","sector":"stocks","category":"equities","display_name":"NVIDIA"},**kw)
class CatalogTests(unittest.TestCase):
    def test_taxonomy(self):
        r=parse({"data":[row()]})[0]
        self.assertEqual((r["market"],r["asset_class"],r["sector"]),("xyz:NVDA","stocks","stocks"))
    def test_venues(self):
        self.assertEqual([venue(x) for x in ("BTC","xyz:BTC","@107","#123","ETH/USDC")],["native","hip3","spot","outcome","spot"])
    def test_empty_fields(self):
        self.assertIsNone(parse([row(sector="")])[0]["sector"])
    def test_invalid_class(self):
        with self.assertRaises(ValueError):parse([row(asset_class="hip3")])
    def test_truncated(self):
        with self.assertRaises(ValueError):parse({"data":[],"meta":{"truncated":True}})
    def test_duplicates(self):
        self.assertEqual(len(parse([row(),row()])),1)
        with self.assertRaises(ValueError):parse([row(),row(sector="alts")])
    def test_timestamp_required(self):
        with self.assertRaises(ValueError):parse([row(updated_at=None)])
    def test_digest_order(self):
        a=parse([row(),row(coin="BTC")])
        self.assertEqual(digest(a),digest(a[::-1]))
    def test_mapping(self):
        a=parse_mapping([{"asset_id":0,"market":"BTC"}],T)
        self.assertEqual(resolve(0,T,a),"BTC")
        self.assertIsNone(resolve(0,T-1,a))
        self.assertIsNone(resolve(1,T,a))
    def test_mapping_conflict(self):
        with self.assertRaises(ValueError):parse_mapping([{"asset_id":0,"market":"BTC"},{"asset_id":0,"market":"ETH"}],T)
        self.assertIsNone(resolve(0,T+1,[{"asset_id":0,"market":"BTC","time":T},{"asset_id":0,"market":"ETH","time":T+1}]))
    def test_explicit(self):
        self.assertEqual(resolve(999,T,[],"xyz:NVDA"),"xyz:NVDA")
    def test_grouping(self):
        orders=[dict(coin="xyz:NVDA",pnl=10,notional=100),dict(coin="BTC",pnl=-5,notional=100)]
        c={"xyz:NVDA":{"asset_class":"stocks","sector":"stocks","category":"equities","time":T}}
        r=classified_stats(orders,c,T)
        self.assertEqual(r["asset_class"]["stocks"]["pnl"],10)
        self.assertEqual(r["asset_class"]["unmapped"]["pnl"],-5)
        self.assertEqual(r["venue"]["hip3"]["n"],1)
        self.assertEqual(classified_stats(orders,c,T-1)["asset_class"]["unmapped"]["n"],2)
    def test_empty_publish(self):
        with self.assertRaises(ValueError):publish(MagicMock(),[])
    def test_replay(self):
        s=MagicMock()
        cur=s.db.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value=None
        self.assertFalse(publish(s,parse([row()])))
        cur.executemany.assert_not_called()
    def test_interruption(self):
        c=MagicMock(requests=0)
        def pages(*a,**kw):
            yield {"data":[row()]}
            raise Incomplete("interrupted")
        c.pages.side_effect=pages
        with patch("whale_tracking.market_catalog.publish") as p:
            with self.assertRaises(Incomplete):acquire(MagicMock(),c,1)
            p.assert_not_called()
    def test_completed_pages(self):
        c=MagicMock(requests=0);c.pages.return_value=iter([{"data":[row()]},{"data":[row()]}])
        with patch("whale_tracking.market_catalog.publish",return_value=True) as p:
            self.assertEqual(acquire(MagicMock(),c,1)["rows"],1)
            p.assert_called_once()
