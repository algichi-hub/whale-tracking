import unittest
from unittest.mock import Mock,patch
from whale_tracking.risk_batch import validate_retained_pilot
W="0x"+"1"*40
V="0x"+"2"*40
T=1797149000000
def payload(w,rows):
    return dict(data=rows,meta=dict(address=w,snapshot_time=T,sample=False))
class RiskPilotRecovery(unittest.TestCase):
    def check(self,other,empty=True):
        store=Mock();store.db.execute.return_value.fetchone.return_value=(empty,)
        with patch("whale_tracking.risk_batch.pilot_ok",return_value=False),patch("whale_tracking.risk_batch.receipt",side_effect=[(344,"success",payload(W,[]),10,10),other]),patch("whale_tracking.risk_batch.record") as rec:
            ok=validate_retained_pilot(store,8,[W,V],T-1,T+1)
            return ok,rec.call_count
    def test_retained_nonempty(self):
        self.assertEqual(self.check((4,"success",payload(V,[dict(coin="BTC")]),10,10)),(True,1))
    def test_no_nonempty(self):
        self.assertEqual(self.check((4,"success",payload(V,[]),10,10)),(False,0))
    def test_wrong_identity(self):
        self.assertEqual(self.check((4,"success",payload(W,[dict(coin="BTC")]),10,10)),(False,0))
    def test_no_primary_attestation(self):
        self.assertEqual(self.check(None,False),(False,0))
    def test_missing_receipt(self):
        self.assertEqual(self.check(None),(False,0))
    def test_invalid_nonempty(self):
        self.assertEqual(self.check((4,"success",payload(V,[dict(coin="BTC",notional_usd="-1")]),10,10)),(False,0))
