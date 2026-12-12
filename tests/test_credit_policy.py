import io
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch
from whale_tracking.hyperdash_ranking import fetch
from whale_tracking.snapshot import ensure_ranking

ROWS=[{"address":"0x"+format(i,"040x"),"rank":i} for i in range(1,101)]
def result(value):
    r=Mock();r.fetchone.return_value=value;return r

class CreditTests(unittest.TestCase):
    def test_header(self):
        class Response(io.BytesIO):
            headers={"X-Credits-Charged":"7"}
        callback=Mock()
        with patch.dict(os.environ,{"HYPERDASH_API_KEY":"synthetic"}),patch("whale_tracking.hyperdash_ranking.quote",return_value=7),patch("whale_tracking.hyperdash_client.build_opener") as opener:
            request=opener.return_value.open
            request.return_value=Response(json.dumps(ROWS).encode())
            self.assertEqual(fetch(True,callback,max_credits=10),ROWS)
            callback.assert_called_once_with(7)
            request.assert_called_once()
            self.assertEqual(request.call_args.args[0].get_header("X-max-credits"),"7")
    def test_cached_no_approval(self):
        s=Mock();s.db.execute.side_effect=[result(None),result((ROWS,)),result((1,))]
        with patch("whale_tracking.snapshot.fetch") as f:
            ensure_ranking(s,SimpleNamespace(ranking_file=None,approve_ranking=False,estimated_credits=None))
            f.assert_not_called()
    def test_budget_block(self):
        s=Mock();s.db.execute.side_effect=[result(None),result(None),result((True,10)),result((9,))]
        with patch("whale_tracking.snapshot.fetch") as f:
            with self.assertRaisesRegex(RuntimeError,"policy"):
                ensure_ranking(s,SimpleNamespace(ranking_file=None,approve_ranking=True,estimated_credits=2))
            f.assert_not_called()
    def test_unresolved_request_blocks(self):
        s=Mock();s.db.execute.side_effect=[result(None),result(None),result((True,100)),result((0,)),result((True,))]
        with patch("whale_tracking.snapshot.fetch") as f:
            with self.assertRaisesRegex(RuntimeError,"Unresolved"):
                ensure_ranking(s,SimpleNamespace(ranking_file=None,approve_ranking=True,estimated_credits=2))
            f.assert_not_called()
