import json
from pathlib import Path
import tempfile
import unittest

from iterate import pending
from omni.locality import layouts

class Tests(unittest.TestCase):
    def test_multiset(self):
        for width,data in layouts(77):
            keys=[a+256*b for a,b in zip(data[::2],data[1::2])]
            self.assertEqual(sorted(keys),list(range(65536)))
            self.assertTrue(all(i//width==k//width for i,k in enumerate(keys)))

    def test_new_candidate_and_no_repeat(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            folder=root/'omni'
            folder.mkdir()
            src=folder/'trial.py'
            src.write_text('1')
            trials=[('trial','question','trial',())]
            job=pending(trials,root,root)
            (folder/'record.json').write_text(json.dumps({'trial_key':job['trial_key']}))
            self.assertIsNone(pending(trials,root,root))
            src.write_text('2')
            self.assertIsNotNone(pending(trials,root,root))
