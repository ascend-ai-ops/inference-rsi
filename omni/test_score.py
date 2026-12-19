"""Synthetic records for protocol validation, never real performance data."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

if __package__:
    from . import bench, score
else:
    import bench, score


def wave(n, mode):
    ns = 1_000_000
    rows = []
    for i in range(6):
        start = (0 if i==0 else 130 if i==1 else 40)*ns
        first = start + (20 if i==0 else 100 if mode==score.BATCH else 120)*ns
        prompt = (37,22,489,489,489,489)[i]
        rows.append(dict(rid=f'{n}-{mode}-{i}',sha=score.digest([i,n if i>=2 else 0]),
                         start=start,target=start,end=first+(1000 if i==0 else 35)*ns,
                         finish='length' if i==0 else 'stop',items=[[first,'示例']],
                         usage=dict(prompt_tokens=prompt,completion_tokens=64 if i==0 else 2)))
    cpu = mode in (score.BASE,score.CPU)
    events = [dict(mode=mode,tiles=7,start=55*ns,end=115*ns,
                   device='cpu' if cpu else 'npu:0') for _ in range(4)]
    probes = [dict(start=60*ns,end=110*ns,calls=(7 if mode==score.CPU else 0),tag=mode)
              for _ in range(4)] if cpu else []
    return dict(n=n,mode=mode,rows=rows,events=events,cpu=probes,
                prefill=['Prefill batch, #new-seq: 6, #new-token: 2015, #cached-token: 0'])


class TestScore(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(rounds=4,size=[1152,768],images='synthetic',warmups_per_mode=1,
                        delay_ms=90,version=score.VERSION)
        self.data = [wave(n,m) for n in range(-1,4) for m in score.order(n)]

    def result(self):
        return score.evaluate(self.cfg,self.data)

    def test_valid(self):
        result = self.result()
        self.assertEqual(result['status'],'review')
        self.assertAlmostEqual(result['modes']['N']['short_ttft'],120)
        self.assertAlmostEqual(result['modes']['batch_lut']['image_ttft'],100)
        self.assertAlmostEqual(result['modes']['N']['long_tpot'],1000/63)
        self.assertFalse(result['auto_promote'])

    def test_reject_unmatched_load(self):
        for key in ['sha','rid']:
            self.setUp()
            self.data[5]['rows'][2][key]=self.data[4]['rows'][3][key]
            with self.assertRaises(ValueError):
                self.result()

    def test_reject_cache_or_incomplete_counts(self):
        for sample in ['#new-seq: 6, #new-token: 1631, #cached-token: 384',
                       '#new-seq: 6, #new-token: 2014, #cached-token: 0','malformed']:
            self.data[4]['prefill']=[sample]
            with self.assertRaises(ValueError):
                self.result()

    def test_reject_non_overlap_and_cpu_fallback(self):
        self.data[4]['events'][0]['end']=1_500_000_000
        with self.assertRaises(ValueError):
            self.result()
        self.setUp()
        self.data[5]['cpu'][0]['calls']=0
        with self.assertRaises(ValueError):
            self.result()

    def test_mismatch_and_regression(self):
        row=self.data[6]['rows'][1]
        row['items'][0][1]='不同'
        self.assertEqual(self.result()['status'],'mismatch')
        row['items'][0][1]='示例'
        row['items'][0][0]+=100_000_000
        row['end']+=100_000_000
        self.assertEqual(self.result()['status'],'regression')

    def test_cli_rescore(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            folder=Path(tmp)
            (folder/'bench.json').write_text(json.dumps(self.cfg))
            raw=folder/'mixed.raw'
            raw.write_text('\n'.join(map(json.dumps,self.data)))
            self.assertEqual(score.report(folder),0)
            expected=(folder/'score.json').read_bytes()
            self.assertEqual(score.report(folder),0)
            self.assertEqual((folder/'score.json').read_bytes(),expected)
            raw.write_text(raw.read_text()[:-4])
            self.assertNotEqual(score.report(folder),0)
            self.assertEqual(json.loads((folder/'score.json').read_text())['status'],'invalid')

    def test_text_request_limit_and_temperature(self):
        x=json.loads(bench.request('示例',64))
        self.assertEqual(x['temperature'],0)
        self.assertEqual(x['max_tokens'],64)
        self.assertTrue(x['stream'] and x['stream_options']['include_usage'])


if __name__=='__main__':
    unittest.main()
