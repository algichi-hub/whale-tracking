import unittest
from urllib.parse import urlsplit,parse_qs
from unittest.mock import Mock
from whale_tracking.global_quotes import specifications,probe,optimize
class GlobalQuoteTests(unittest.TestCase):
    def test_inventory(self):
        s=specifications(1797066000000)
        self.assertEqual(len(s),12)
        self.assertEqual(len({x["endpoint"] for x in s}),12)
    def test_quote_only(self):
        s=specifications(1797066000000)[-1]
        f=Mock(return_value=dict(route=s["route"],price_version=1,max_credits="34",limit=24))
        self.assertEqual(probe(s,f)["max_credits"],34)
        url=f.call_args.args[0]
        self.assertEqual(urlsplit(url).path,"/v1/quote")
        self.assertEqual(f.call_args.kwargs["max_credits"],0)
        self.assertEqual(parse_qs(urlsplit(url).query)["limit"],["24"])
    def test_mismatch(self):
        s=specifications(1797066000000)[-1]
        for q in (dict(route="wrong"),dict(route=s["route"],price_version=2),dict(route=s["route"],price_version=1,max_credits="34",limit=25)):
            self.assertEqual(probe(s,Mock(return_value=q))["status"],"UNVERIFIED")
    def test_optimization(self):
        q=[dict(endpoint="a",weight=5,max_credits=5,status="QUOTED"),dict(endpoint="b",weight=4,max_credits=3,status="QUOTED"),dict(endpoint="c",weight=4,max_credits=3,status="QUOTED")]
        r=optimize(q,6)
        self.assertEqual(r["selected"],["b","c"])
        self.assertEqual(r["max_credits"],6)
        self.assertFalse(r["authorized"])
    def test_unknown_excluded(self):
        self.assertEqual(optimize([dict(endpoint="x",weight=99,max_credits=None,status="UNVERIFIED")],466)["selected"],[])
    def test_zero_budget(self):
        self.assertEqual(optimize([dict(endpoint="x",weight=1,max_credits=1,status="QUOTED")],0)["max_credits"],0)
