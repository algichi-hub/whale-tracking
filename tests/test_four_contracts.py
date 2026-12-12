import unittest
from unittest.mock import MagicMock,patch
from whale_tracking.four_contracts import SPECS,CAP,receipt,shape,run
from whale_tracking.hyperdash_client import BudgetError,Incomplete
class FourTests(unittest.TestCase):
    def test_ceiling(self):
        self.assertEqual(sum(s[3] for s in SPECS.values()),CAP)
    def test_receipt_replay(self):
        s=MagicMock()
        s.db.execute.return_value.fetchall.return_value=[(1,"success",{"rows":[]},20,20)]
        self.assertEqual(receipt(s,"official_cts","hash")[0],1)
    def test_ambiguous(self):
        s=MagicMock()
        for rows in ([(1,"planned",None,None,20)],[(1,"success",{},None,20)],[(1,"success",{},21,20)],[(1,"success",{},20,20),(2,"success",{},20,20)]):
            s.db.execute.return_value.fetchall.return_value=rows
            with self.assertRaises(BudgetError):receipt(s,"official_cts","hash")
    def test_shape(self):
        self.assertEqual(shape({"data":{"rows":[{"a":1}]}},1),[{"a":1}])
        with self.assertRaises(ValueError):shape({"rows":[{},{}]},1)
    def test_continuation(self):
        for p in ({"rows":[],"next_cursor":"x"},{"rows":[],"meta":{"truncated":True}},{"data":{"rows":[],"next_cursor":"x"}}):
            with self.assertRaises(Incomplete):shape(p,12)
    def store(self,used=34):
        s=MagicMock()
        s.db.execute.return_value.fetchone.side_effect=[(True,),("María",),(True,500),(used,)]
        return s
    def test_reserve(self):
        with patch("whale_tracking.four_contracts.receipt",return_value=None),patch("whale_tracking.four_contracts.PaidClient") as c:
            with self.assertRaises(BudgetError):run(self.store(35),list(SPECS),True)
            c.assert_not_called()
    def test_plan(self):
        with patch("whale_tracking.four_contracts.receipt",return_value=None),patch("whale_tracking.four_contracts.PaidClient") as c:
            r=run(self.store(),list(SPECS))
            self.assertEqual(r["planned_new_max"],128)
            self.assertTrue(all(x["mode"]=="plan" for x in r["results"]))
            c.assert_not_called()
    def test_replay(self):
        row=(1,"success",{"rows":[]},20,20)
        with patch("whale_tracking.four_contracts.receipt",side_effect=[row,None,None,None]),patch("whale_tracking.four_contracts.PaidClient") as c,patch("whale_tracking.four_contracts.persist",return_value={}):
            r=run(self.store(54),["official_cts"],True)
            self.assertEqual(r["results"][0]["mode"],"durable_replay")
            c.assert_not_called()
    def test_schema_pending(self):
        row=(1,"success",{"rows":[]},20,20)
        with patch("whale_tracking.four_contracts.receipt",side_effect=[row,None,None,None]),patch("whale_tracking.four_contracts.persist",side_effect=ValueError("schema")):
            r=run(self.store(54),["official_cts"],True)
            self.assertEqual(r["results"][0]["status"],"RAW_RETAINED_SCHEMA_PENDING")
