import unittest
from unittest.mock import MagicMock,patch
from whale_tracking.hyperdash_cts import parse,save,compare,acquire
from whale_tracking.hyperdash_client import BudgetError,Incomplete
W="0x"+"1"*40
T=1797066000000
def row(**kw):return dict({"address":W,"score":75,"as_of":T,"window_days":90,"components":{"quality":80,"drawdown":50},"inputs":{"fills":42}},**kw)
def local(**kw):return dict({"score":70,"status":"COMPLETE","coverage_pct":100,"verified_coverage_pct":100,"provisional_points":70,"lower_bound":70,"upper_bound":70,"components":{"drawdown":60}},**kw)
class OfficialCtsTests(unittest.TestCase):
    def test_normalize(self):
        r=parse({"data":[row()]},W)
        self.assertEqual((r["score"],r["as_of"],r["inputs"]["fills"]),(75,T,42))
    def test_empty(self):
        self.assertIsNone(parse({"rows":[]},W))
    def test_bounds(self):
        for v in (-1,101,"NaN","Infinity",True,None):
            with self.subTest(v=v),self.assertRaises(ValueError):parse([row(score=v)],W)
        self.assertEqual(parse([row(score=0)],W)["score"],0)
        self.assertEqual(parse([row(score=100)],W)["score"],100)
    def test_wrong_wallet(self):
        with self.assertRaises(ValueError):parse([row(address="0x"+"2"*40)],W)
    def test_window(self):
        with self.assertRaises(ValueError):parse([row(window_days=30)],W)
    def test_schema(self):
        for payload in ({},[row(),row()],[row(components=None)],[row(inputs=[])],{"rows":[],"meta":{"truncated":True}}):
            with self.subTest(payload=payload),self.assertRaises(ValueError):parse(payload,W)
    def test_pagination_rejected(self):
        with self.assertRaises(Incomplete):parse({"rows":[row()],"next_cursor":"x"},W)
    def test_unknown_cutoff(self):
        self.assertIsNone(parse([row(as_of=None)],W)["as_of"])
        with self.assertRaises(ValueError):parse([row(as_of="2026-12-12")],W)
    def test_digest(self):
        r=row()
        self.assertEqual(parse([r],W)["digest"],parse([dict(reversed(list(r.items())))],W)["digest"])
        self.assertNotEqual(parse([r],W)["digest"],parse([row(score=76)],W)["digest"])
    def test_save_replay(self):
        s=MagicMock()
        s.db.execute.return_value.fetchone.side_effect=[("digest",),None]
        r=parse([row()],W)
        self.assertTrue(save(s,r));self.assertFalse(save(s,r))
        self.assertIn("ON CONFLICT DO NOTHING",s.db.execute.call_args.args[0])
    def test_no_row_no_write(self):
        s=MagicMock();self.assertFalse(save(s,None));s.db.execute.assert_not_called()
    def test_missing_official(self):
        self.assertEqual(compare(local(),None,T)["status"],"NO_OFFICIAL_DATA")
    def test_provisional(self):
        r=compare(local(score=None,status="PROVISIONAL",verified_coverage_pct=10),parse([row()],W),T)
        self.assertIsNone(r["delta"]);self.assertIn("local_score_provisional",r["reasons"])
    def test_different_cutoff(self):
        self.assertIsNone(compare(local(),parse([row()],W),T+1)["delta"])
    def test_descriptive_delta(self):
        r=compare(local(),parse([row()],W),T)
        self.assertEqual(r["delta"],5);self.assertEqual(r["status"],"DESCRIPTIVE_ONLY")
        self.assertFalse(r["comparable_components"]["drawdown"]["equivalence_verified"])
    def test_unverified_route_blocks(self):
        c=MagicMock()
        with patch("whale_tracking.hyperdash_cts.ROUTES",{}):
            with self.assertRaises(BudgetError):acquire(MagicMock(),c,W,1)
        c.page.assert_not_called()
    def test_recover_cached_page(self):
        s=MagicMock();c=MagicMock(requests=0)
        c.page.return_value=[row()]
        with patch("whale_tracking.hyperdash_cts.ROUTES",{"official_cts":"fixture"}),patch("whale_tracking.hyperdash_cts.save",side_effect=[RuntimeError("interruption"),True]):
            with self.assertRaises(RuntimeError):acquire(s,c,W,1)
            r=acquire(s,c,W,1)
        self.assertTrue(r["inserted"]);self.assertEqual(r["http_requests"],0)
    def test_budget_error_no_write(self):
        c=MagicMock(requests=0);c.page.side_effect=BudgetError("blocked")
        s=MagicMock()
        with patch("whale_tracking.hyperdash_cts.ROUTES",{"official_cts":"fixture"}):
            with self.assertRaises(BudgetError):acquire(s,c,W,1)
        s.db.execute.assert_not_called()
