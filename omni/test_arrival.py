import json
from pathlib import Path
import tempfile
import unittest
from omni import arrival


def fixture(folder):
    raw=[]
    stages=[]
    for mode,end in [('N',170),('A',130),('E',230)]:
        rows=[dict(rid=f'{mode}{i}',start=0,end=300_000_000) for i in range(6)]
        raw.append(json.dumps(dict(n=0,tag=mode,rows=rows)))
        def event(i,k,ms,tid):
            stages.append(f'{ms*1000000} 0 1 {tid} {mode}{i} preprocessing {k}')
        for i in range(2,6):
            event(i,'preprocess_start',10,i)
            event(i,'preprocess_end',end+i-2,i)
        event(1,'stage_dispatch',100,1)
        event(1,'preprocess_start',end+1,2)
    (folder/'mixed.raw').write_text('\n'.join(raw))
    (folder/'mixed.stages').write_text('\n'.join(stages))


class TestArrival(unittest.TestCase):
    def test_counterfactual(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            fixture(p)
            r=arrival.analyze(p)
            self.assertTrue(r['supported'])
            a=r['groups']['A']
            self.assertEqual(a['actual_wait_ms'],31)
            self.assertEqual([a['offsets'][str(k)]['mean_ms'] for k in arrival.OFFSETS],[90,60,30,0,0])
            self.assertEqual(a['offsets']['30']['blocked'],0)
            self.assertEqual(r['groups']['E']['offsets']['60']['mean_ms'],70)
            self.assertIn('实测',arrival.render(r))

    def test_unsupported_offset_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            self.assertEqual(arrival.analyze(p)['state'],'missing')
            fixture(p)
            trace=p/'mixed.stages'
            trace.write_text(trace.read_text().replace('10000000 0 1 2 N2','50000000 0 1 2 N2'))
            self.assertEqual(arrival.analyze(p)['state'],'invalid')

    def test_changed_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            fixture(p)
            source=p/'manifest'
            source.write_text('{}')
            self.assertEqual(arrival.analyze(p,source)['state'],'invalid')
