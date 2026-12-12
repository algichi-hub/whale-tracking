import unittest
from unittest.mock import patch
from whale_tracking.hyperdash_ranking import normalize, fetch

def rows():
    return [dict(address="0x"+format(i,"040x"),rank=i) for i in range(1,101)]

class RankingTests(unittest.TestCase):
    def test_complete(self):
        self.assertEqual(normalize({"data":rows()[::-1]}),rows())
    def test_partial(self):
        with self.assertRaises(ValueError): normalize(rows()[:-1])
    def test_duplicate(self):
        r=rows(); r[-1]=r[0]
        with self.assertRaises(ValueError): normalize(r)
    def test_invalid_address(self):
        r=rows(); r[0]["address"]="invalid"
        with self.assertRaises(ValueError): normalize(r)
    def test_paid_default_blocked(self):
        with patch("whale_tracking.hyperdash_ranking.urlopen") as call:
            with self.assertRaises(PermissionError): fetch()
            call.assert_not_called()
