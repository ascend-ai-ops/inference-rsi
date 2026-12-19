"""Fixed mock timelines plus a short native integrity check, no performance assertions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import random
import shutil
from tempfile import TemporaryDirectory
import unittest

from omni import parallel_lut as bench
from omni.parallel_lut_check import verify


def fixture():
    def tile(n,worker):
        return dict(n=n,input_sha256=f'{worker:064x}',expected_sha256='0'*64,
                    verified=['baseline','unroll3'])
    now=0
    def sample(tag):
        nonlocal now
        # One bottleneck lane. Common wall time is 100 (A) or 90 (B).
        length={'a':100,'b':90,'empty':2}[tag]
        spans=[]
        for _ in range(repeats):
            now+=125
            workers=[[now-1,now,now+end] for end in (1,1,1,length)]
            spans.append(dict(release=now,workers=workers))
        return dict(kernel={'a':'unroll4','b':'unroll3','empty':'empty'}[tag],
                    tids=[1,2,3,4],ok=[True]*4,spans=spans)
    blocks=[]
    for seed in range(34021,34026):
        raw={}
        for shape,dims in bench.LOADS.items():
            lengths=[w*h*3 for w,h in dims]
            repeats=(2_000_000+sum(lengths)-1)//sum(lengths)
            workers=[[tile(n,i) for n in lengths] for i in range(4)]
            group=raw[shape]=dict(repeats=repeats,workers=workers,empty=sample('empty'),
                                  warmup={k:sample(k) for k in 'ab'},pairs=[])
            for order in ['AB','BA']*5:
                group['pairs'].append(dict(order=order,**{k:sample(k) for k in order.lower()}))
        blocks.append(dict(seed=seed,raw=raw))
    return dict(arch='arm64',os='fixture',threads=4,affinity='default',
                source_sha256=bench.ORIGINAL,baseline='unroll4',candidate='unroll3',
                tails=[tile(i,0) for i in [*range(13),255,256,257,258]],blocks=blocks)


class TestParallelLut(unittest.TestCase):
    def test_common_clock(self):
        stats=verify(fixture())
        self.assertEqual(stats['utility'],2)
        self.assertEqual(stats['verdict'],'supported')
        self.assertEqual(stats['gain_pct']['224'],10)
        self.assertEqual(stats['measured_batches']['224'],1400)
        self.assertEqual(stats['median_overlap_ns']['224'],1)
        self.assertIn('7tiles',bench.report(stats))

    def test_any_regression(self):
        doc=fixture()
        for block in doc['blocks']:
            for pair in block['raw']['7tiles']['pairs']:
                pair['b']['spans'][0]['workers'][-1][-1]+=20
        stats=verify(doc)
        self.assertEqual(stats['verdict'],'refuted')
        self.assertEqual(stats['utility'],-3)
        self.assertEqual(stats['nonpositive_pairs']['7tiles'],list(range(1,51)))

    def test_unstable_direction(self):
        doc=fixture()
        for block in doc['blocks']:
            for pair in block['raw']['7tiles']['pairs'][:3]:
                pair['b']['spans'][0]['workers'][-1][-1]+=20
        stats=verify(doc)
        self.assertEqual(stats['wins']['7tiles'],35)
        self.assertEqual(stats['utility'],0)
        self.assertEqual(stats['verdict'],'refuted')

    def test_one_missing_overlap_blocks_credit(self):
        doc=fixture()
        doc['blocks'][0]['raw']['224']['pairs'][0]['a']['spans'][0]['workers'][-1][1]+=1
        stats=verify(doc)
        self.assertEqual(stats['overlap_failures']['224'],1)
        self.assertEqual(stats['utility'],0)
        self.assertEqual(stats['verdict'],'undetermined')

    def test_bad_evidence(self):
        doc=fixture()
        group=doc['blocks'][0]['raw']['448']
        pair=group['pairs'][0]
        pair['b']['ok'][0]=False
        self.assertFalse(verify(doc)['output_verified'])
        self.assertEqual(verify(doc)['utility'],0)
        pair['order']='BA'
        with self.assertRaises(ValueError):
            verify(doc)
        pair['order']='AB'
        group['workers'][1]=group['workers'][0]
        with self.assertRaises(ValueError):
            verify(doc)

    @unittest.skipUnless(shutil.which('cc'),'C11 compiler unavailable')
    def test_native_guard(self):
        with TemporaryDirectory() as tmp, ExitStack() as stack:
            ops,_,lib=bench.compile_pair(Path(tmp))
            pools=[stack.enter_context(ThreadPoolExecutor(max_workers=1)) for _ in range(4)]
            lut=bench.base.lookup_table()
            data=[bench.prepare([(17,11)],random.Random(i),lut,ops) for i in range(4)]
            for name,fn in ops.items():
                record=bench.measure(lib,pools,data,2,name,fn)
                self.assertEqual(record['ok'],[True]*4)
                self.assertEqual(len(set(record['tids'])),4)
            data[1][1][0][1][0]=0
            record=bench.measure(lib,pools,data,2,'empty',None)
            self.assertEqual(record['ok'],[True,False,True,True])
