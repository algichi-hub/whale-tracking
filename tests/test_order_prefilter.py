import unittest
from unittest.mock import patch
from whale_tracking.order_prefilter import acquire,order_index,DAY

END=100*DAY
W="0x"+"1"*40
CFG={"windows":{"7":{"max_orders":50},"30":{"max_orders":200},"60":{"max_orders":400},"90":{"min_orders":50,"max_orders":600}},"max_pages_per_window":6,"max_pages_per_wallet":12}

def fill(i,t,oid=None,coin="BTC"):
    return {"coin":coin,"tid":i,"oid":i if oid is None else oid,"time":t,"px":"100","sz":"1"}

class Store:
    def __init__(self,rows=()):
        self.raw={(f["coin"],f["tid"]):f for f in rows}
        self.light={}; self.full={}; self.writes=0
    def _fills(self,wallet,start,end):
        return [f for f in self.raw.values() if start<=f["time"]<=end]
    def order_evidence(self,wallet,start,end): return order_index(self._fills(wallet,start,end),end)
    def load_order_progress(self,wallet): return self.light
    def save_order_progress(self,wallet,p): self.light=p
    def load_prefilter_progress(self,wallet): return self.full
    def save_prefilter_page(self,wallet,rows,p):
        self.writes+=1
        self.raw.update({(f["coin"],f["tid"]):f for f in rows})
        self.full=p

def request(rows):
    return lambda store,payload,*args: [f for f in rows if payload["startTime"]<=f["time"]<=payload["endTime"]][:2000]

class CompactTests(unittest.TestCase):
    def test_excluded_stores_orders_only_and_no_new_calls_same_window(self):
        rows=[fill(i,END-1) for i in range(51)]
        store=Store()
        with patch("whale_tracking.core.free_request",side_effect=request(rows)) as req:
            r=acquire(store,W,END,CFG)
            self.assertEqual((r["status"],r["reason"],req.call_count),("EXCLUDED","max_orders_7",1))
            self.assertEqual((len(store.light["orders"]),len(store.raw),store.writes),(51,0,0))
            r=acquire(store,W,END,CFG)
            self.assertEqual((r["status"],req.call_count),("EXCLUDED",1))
            self.assertEqual(store.full,{})

    def test_admitted_reuses_buffer_without_second_download(self):
        rows=[fill(i,END-8*DAY+i,oid=i%60) for i in range(1200)]
        store=Store()
        with patch("whale_tracking.core.free_request",side_effect=request(rows)) as req:
            r=acquire(store,W,END,CFG)
        self.assertEqual((r["status"],r["counts"]["90"],len(store.raw)),("COMPATIBLE",60,1200))
        self.assertEqual((r["pages"],r["detail_pages"],req.call_count),(4,0,4))
        self.assertEqual(store.full["covered"],[[END-90*DAY,END]])

    def test_readmission_hydrates_only_missing_detail(self):
        rows=[fill(i,END-1) for i in range(51)]
        store=Store()
        with patch("whale_tracking.core.free_request",side_effect=request(rows)):
            self.assertEqual(acquire(store,W,END,CFG)["status"],"EXCLUDED")
        calls=[]
        def fetch(store,payload,*args):
            calls.append((payload["startTime"],payload["endTime"]))
            return request(rows)(store,payload,*args)
        with patch("whale_tracking.core.free_request",side_effect=fetch):
            r=acquire(store,W,END+8*DAY,CFG)
        self.assertEqual((r["status"],r["counts"]["7"],r["counts"]["90"]),("COMPATIBLE",0,51))
        self.assertEqual(len(store.raw),51)
        self.assertEqual(r["detail_pages"],1)
        self.assertIn((END-7*DAY,END),calls)

    def test_unrecoverable_compact_evidence_blocks_admission(self):
        rows=[fill(i,END-1) for i in range(51)]
        store=Store()
        with patch("whale_tracking.core.free_request",side_effect=request(rows)):
            acquire(store,W,END,CFG)
        with patch("whale_tracking.core.free_request",return_value=[]):
            r=acquire(store,W,END+8*DAY,CFG)
        self.assertEqual((r["status"],r["reason"]),("INDETERMINATE","detail_evidence_not_recovered"))
        self.assertEqual(len(store.raw),0)

    def test_partial_fill_latest_time_and_market(self):
        rows=[fill(1,END-8*DAY,oid=9),fill(2,END-1,oid=9),fill(3,END-1,oid=9,coin="xyz:SOXL"),fill(4,END-1,oid=10,coin="#123")]
        orders,unknown=order_index(rows,END)
        self.assertEqual(orders,{("BTC","9"):END-1,("xyz:SOXL","9"):END-1})
        self.assertIsNone(unknown)

    def test_paused_screen_does_not_store_raw(self):
        rows=[fill(i,END-8*DAY+i,oid=i%60) for i in range(4500)]
        store=Store()
        with patch("whale_tracking.core.free_request",side_effect=request(rows)):
            r=acquire(store,W,END,dict(CFG,max_pages_per_window=1))
        self.assertEqual(r["reason"],"page_budget_30")
        self.assertEqual(len(store.raw),0)
        self.assertEqual(len(store.light["orders"]),60)

    def test_legacy_full_history_reused(self):
        rows=[fill(i,END-8*DAY) for i in range(60)]
        store=Store(rows)
        previous={"start":END-90*DAY,"end":END,"fill_audit":{"sweep_finished":True}}
        with patch("whale_tracking.core.free_request",side_effect=AssertionError("network")):
            r=acquire(store,W,END,CFG,previous)
        self.assertEqual((r["status"],r["pages"],r["detail_pages"],store.writes),("COMPATIBLE",0,0,0))

    def test_earlier_snapshot_is_not_silently_counted(self):
        store=Store()
        store.light={"end":END+1}
        with self.assertRaisesRegex(ValueError,"rewind"):
            acquire(store,W,END,CFG)
