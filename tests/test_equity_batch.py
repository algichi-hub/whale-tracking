import unittest
from whale_tracking.equity_batch import inspect,next_queries,initial_query,HOUR
def e(a,b,last=None,terminal=False):
    return dict(start_time=a,end_time=b,last_ms=last,terminal=terminal,exact_range=True)
class EquityBatchTests(unittest.TestCase):
    def test_initial(self):
        r=inspect([],[],0,88*24*HOUR-1)
        self.assertEqual(next_queries(r,0,88*24*HOUR-1,90),[initial_query(0,88*24*HOUR-1)])
        self.assertEqual(next_queries(r,0,88*24*HOUR-1,90)[0]["limit"],2112)
    def test_terminal_empty(self):
        r=inspect([], [e(0,100,terminal=True)],0,100)
        self.assertTrue(r["acquisition_exhausted"])
        self.assertEqual(next_queries(r,0,100,90),[])
        self.assertEqual(r["status"],"EMPTY_UNCERTIFIED")
    def test_suffix_even_short(self):
        r=inspect([(0,1),(HOUR,2)],[e(0,2*HOUR,HOUR)],0,2*HOUR)
        self.assertEqual(r["pending_ranges"],[(HOUR+1,2*HOUR)])
    def test_gap_and_suffix(self):
        r=inspect([(0,1),(4*HOUR,2)],[e(0,8*HOUR,4*HOUR)],0,8*HOUR)
        self.assertEqual(r["pending_ranges"],[(1,4*HOUR-1),(4*HOUR+1,8*HOUR)])
    def test_pilot_exhausted(self):
        r=inspect([(0,1),(4*HOUR,2),(5*HOUR,3)],[e(0,5*HOUR,4*HOUR),e(1,4*HOUR-1,terminal=True),e(4*HOUR+1,5*HOUR,terminal=True)],0,5*HOUR)
        self.assertEqual(r["status"],"COMPLETE_WITH_GAPS")
        self.assertEqual(r["pending_ranges"],[])
    def test_unresolved_empty_page(self):
        r=inspect([], [e(0,100)],0,100)
        self.assertEqual(r["status"],"BLOCKED_NONTERMINAL_EMPTY")
        self.assertEqual(next_queries(r,0,100,90),[])
    def test_segment(self):
        r=inspect([],[],0,88*24*HOUR-1)
        q=next_queries(r,0,88*24*HOUR-1,7)
        self.assertEqual(len(q),13)
        self.assertEqual(q[0]["end_time"]+1,q[1]["start_time"])
