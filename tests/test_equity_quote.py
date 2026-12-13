import unittest
from unittest.mock import Mock
from urllib.error import HTTPError
from whale_tracking.equity_quote import QuoteCache,retry_delay
from whale_tracking.hyperdash_client import request_spec
def url(w):
    return request_spec("equity_history","0x"+w*40,dict(start_time=1,end_time=2,limit=5))[0]
def error(code,delay="1"):
    return HTTPError(url("1"),code,"test",{"Retry-After":delay},None)
class QuoteTests(unittest.TestCase):
    def test_equivalent_and_fresh(self):
        q=Mock(return_value=15);c=QuoteCache(q,sleep=Mock(),pace=0)
        self.assertEqual(c(url("1")),15);self.assertEqual(c(url("2")),15)
        self.assertEqual(q.call_count,1)
        c(url("2"),fresh=True);self.assertEqual(q.call_count,2)
    def test_transient(self):
        q=Mock(side_effect=[error(429,"3"),error(503,"2"),15]);sleep=Mock()
        c=QuoteCache(q,sleep=sleep,pace=0)
        self.assertEqual(c(url("1")),15)
        self.assertEqual([x.args[0] for x in sleep.call_args_list],[3,2])
    def test_no_retry_400(self):
        q=Mock(side_effect=error(400));c=QuoteCache(q,sleep=Mock(),pace=0)
        with self.assertRaises(HTTPError):c(url("1"))
        q.assert_called_once()
    def test_long_retry_after(self):
        q=Mock(side_effect=error(503,"60"));c=QuoteCache(q,sleep=Mock(),pace=0)
        with self.assertRaises(HTTPError):c(url("1"))
        q.assert_called_once()
