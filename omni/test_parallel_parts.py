"""Synthetic schedules with known decompositions. Never rerun a timing experiment."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from omni import parallel_parts as parts
from omni.test_parallel_lut import fixture


def trace(candidate):
    doc=fixture()
    for block in doc['blocks']:
        for group in block['raw'].values():
            def assign(entry,durations):
                for i,span in enumerate(entry['spans']):
                    t=span['release']*1000
                    span['release']=t
                    span['workers']=[[t-1000,t,t+1000*d] for d in durations(i)]
            assign(group['empty'],lambda i:[1]*4)
            for tag in 'ab':
                assign(group['warmup'][tag],lambda i:[40]*4)
            for pair in group['pairs']:
                assign(pair['a'],lambda i:[40,40,40,60])
                assign(pair['b'],lambda i:candidate(pair['order'],i))
    return doc


def checked(raw):
    return parts.verify(raw,parts.analyze(raw))


class TestParts(unittest.TestCase):
    def test_last_completion_is_not_longest(self):
        span=dict(release=10,workers=[[8,10,30],[9,10,31],[9,10,34],[9,18,36]])
        self.assertEqual(parts.split(span),(52,41,7,4))
        span['workers'][3][1]=30
        with self.assertRaises(ValueError):
            parts.split(span)

    def test_repeat_means_and_groups(self):
        raw=trace(lambda order,i:[40,40,40,64 if i%2==0 else 96])
        doc=parts.analyze(raw)
        stats=parts.verify(raw,doc)
        self.assertEqual(stats['totals_ns']['wide'],[1000000,0,1000000,0])
        self.assertEqual(stats['order_ns']['wide']['BA'],[500000,0,500000,0])
        self.assertEqual(stats['block_ns']['wide'][1],[200000,0,200000,0])
        self.assertEqual(stats['quantized']['wide'],'pass')
        self.assertEqual(stats['quantized']['7tiles'],'uncertain')
        self.assertEqual(stats['verdict'],'undetermined')
        self.assertIn('50 BA',parts.render(doc,stats))
        doc['loads']['wide']['pairs'][0]['a'][0]+=2
        with self.assertRaises(ValueError):
            parts.verify(raw,doc)

    def test_half_is_insufficient(self):
        stats=checked(trace(lambda order,i:[50,50,50,80]))
        self.assertEqual(stats['verdict'],'refuted')
        self.assertEqual(stats['block_failures']['wide'],[1,2,3,4,5])
        self.assertEqual(stats['counterexamples']['7tiles'],list(range(1,51)))

    def test_zero_wall_delta_and_order_effect(self):
        stats=checked(trace(lambda order,i:[10,10,10,60]))
        self.assertEqual(stats['verdict'],'refuted')
        stats=checked(trace(lambda order,i:[40,40,40,100] if order=='AB' else [50,50,50,70]))
        self.assertEqual(stats['quantized']['7tiles'],'pass')
        self.assertEqual(stats['verdict'],'undetermined')
        self.assertIn('wide',stats['order_flip'])

    def test_support_and_invalid_timeline(self):
        raw=trace(lambda order,i:[40,40,40,80])
        stats=checked(raw)
        self.assertEqual((stats['verdict'],stats['batches'],stats['pairs']),('supported',2300,250))
        raw['blocks'][0]['raw']['7tiles']['pairs'][0]['b']['ok'][2]=False
        with self.assertRaises(ValueError):
            checked(raw)

    def test_drift(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/parts.SOURCE
            p.mkdir()
            (p/'pairs.json').write_text('{}')
            with self.assertRaises(ValueError):
                parts.read_trace(Path(tmp))

    def test_missing_frozen_data_skips_trial(self):
        import iterate
        trial=[t for t in iterate.TRIALS if t[0]=='parallel-parts']
        self.assertEqual(len(trial),1)
        with TemporaryDirectory() as tmp:
            db=Path(tmp)
            root=Path(__file__).resolve().parents[1]
            self.assertIsNone(iterate.pending(trial,root,db))
            p=db/parts.SOURCE
            p.mkdir()
            (p/'pairs.json').write_text('{}')
            key=iterate.pending(trial,root,db)['trial_key']
            (p/'pairs.json').write_text('[]')
            self.assertNotEqual(key,iterate.pending(trial,root,db)['trial_key'])
