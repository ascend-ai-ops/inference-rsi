import io
import json
import tempfile
import urllib.error
import unittest
from pathlib import Path
from unittest.mock import patch

import offline


def fixture():
    waves, stages = [], []
    for mode in ('N', 'A', 'device_lut', 'batch_lut'):
        rows = [dict(rid=f'{mode}-{j}', start=0, end=200000000) for j in range(6)]
        waves.append(json.dumps(dict(n=0, mode=mode, rows=rows)))

        def record(i, event, ms, tid):
            stages.append(f"{ms*1000000} 0 101 {tid} {rows[i]['rid']} preprocessing {event}")

        for i in range(2, 6):
            record(i, 'preprocess_start', 2, i)
            record(i, 'preprocess_end', 98+i, i)
        record(1, 'stage_dispatch', 11, 1)
        record(1, 'preprocess_start', 101, 2)
    return '\n'.join(waves), '\n'.join(stages)


class OfflineTests(unittest.TestCase):
    def test_wait(self):
        raw, stages = fixture()
        sample = offline.thread_evidence(raw, stages)['N']
        self.assertEqual([sample[k] for k in ('n','all_busy','reused','reused_first')], [1]*4)
        self.assertEqual(sample['wait_ms'], 90)
        self.assertEqual(sample['gap_ms'], 1)
        with self.assertRaises(KeyError):
            offline.thread_evidence(raw, stages.split('\n', 1)[1])
        with self.assertRaises(ValueError):
            offline.thread_evidence(raw, stages+'\n'+stages)

    def test_unavailable(self):
        with patch('urllib.request.urlopen', side_effect=urllib.error.URLError('failure')):
            state, report = offline.upstream(True, 1)
            self.assertEqual(state, 'unavailable')
            self.assertEqual(report['pulls']['state'], 'unknown')

    def test_duplicate_review(self):
        data=dict(total_count=5, incomplete_results=False, items=[dict(number=2487, title='MiniCPM image',
                  html_url='https://github.com/sgl-project/sglang-omni/pull/2487',
                  state='closed',pull_request={'merged_at':'example'})])
        with patch('urllib.request.urlopen', return_value=io.BytesIO(json.dumps(data).encode())):
            result=offline.fetch('pulls', 2)
        self.assertEqual(result['state'], 'partial')
        self.assertTrue(result['matches'][0]['merged'])

    def test_standalone(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)/'rsi'
            out=root/'out'
            d=offline.analyze(root,network=False)
            self.assertEqual(d['historical']['state'], 'unknown')
            first=offline.write_report(out,d)
            second=offline.write_report(out,d)
            self.assertTrue(first['changed'])
            self.assertFalse(second['changed'])
            self.assertIn('无法定位', (out/'offline.md').read_text())
            raw, stages=fixture()
            (root/'mixed.raw').write_text(raw)
            (root/'stages.raw').write_text(stages)
            trial=offline.analyze(root, root, network=False)
            self.assertNotEqual(d['id'], trial['id'])
            self.assertIn('平均等待未下降', trial['next'])
            self.assertTrue(offline.write_report(out,trial)['changed'])

    def test_observation_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for i in range(2):
                path=root/'archive'/str(i)/'record.json'
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps(dict(id=i, timestamp=i, next='check')))
            self.assertEqual(len(offline.history(root)), 1)

    def test_source_markers(self):
        source=b'flat=np.concatenate(a)\nix=torch.from_numpy(flat).to(device)\ny=torch.index_select(lut,0,ix)\nreturn_cpu=y.cpu().numpy()'
        self.assertEqual(offline.inspect_source(source)['lines'],
                         dict(merge=[1],pixel_upload=[2],lookup=[3],cpu_return=[4]))

if __name__=='__main__':
    unittest.main()
