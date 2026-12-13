import unittest
from whale_tracking.av2 import validate

class AV2Tests(unittest.TestCase):
    def setUp(self):
        self.a=dict(wallets=91,distinct_wallets=91,unique_aliases=91,terminal_wallets=91,equity_wallets=91,inherited=50,new_wallets=41,approved_wallets=0)
        self.s=dict(n=546,invalid=0)
    def test_valid(self):
        self.assertEqual(validate(self.a,self.s,91),[])
    def test_duplicate_alias(self):
        self.a["unique_aliases"]=90
        self.assertIn("unique_aliases",validate(self.a,self.s,91))
    def test_incomplete(self):
        self.a["terminal_wallets"]=90
        self.assertIn("terminal_wallets",validate(self.a,self.s,91))
    def test_unapproved(self):
        self.a["approved_wallets"]=1
        self.assertIn("unexpected approval",validate(self.a,self.s,91))
    def test_simulation(self):
        self.s["invalid"]=1
        self.assertIn("simulations",validate(self.a,self.s,91))
    def test_partition(self):
        self.a["new_wallets"]=40
        self.assertIn("partition",validate(self.a,self.s,91))
