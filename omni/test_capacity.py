"""Adversarial event order tests. No dependency on the Omni checkout."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from omni.capacity_check import verify, IMAGES
import feedback


def example(split,early=False):
    image,text=('image','text') if split else ('shared','shared')
    events=[]
    for key in IMAGES:
        events.extend([['enq',key],['get',key],['dispatch',key],
                       ['route',[key,image]],['start',key]])
    events.extend([['idle',text],['enq','t']])
    release=[['release','i0'],['end','i0']]
    route=[['get','t'],['dispatch','t'],['route',['t',text]],['start','t'],['end','t']]
    if early:
        events+=route+release
    else:
        events+=[['wait',IMAGES],['blocked',IMAGES]]+release+[['wake',None]]+route
    for i in IMAGES[1:]:
        events.extend([['release',i],['end',i]])
    events.extend([['out',i] for i in ['t',*IMAGES]])
    return dict(pools={'image':4,'text':1} if split else {'shared':5},limit=4,events=events)


def fixture(early=False):
    return dict(cases=[example(False),example(True,early)])


class Admission(unittest.TestCase):
    def test_observed_wait(self):
        result=verify(fixture())
        self.assertEqual(result['verdict'],'supported')
        self.assertEqual(result['positive'],[True,True])
        self.assertEqual(result['completed'],[5,5])

    def test_early_start_is_counterexample(self):
        self.assertEqual(verify(fixture(True))['verdict'],'refuted')

    def test_no_block_proof_or_positive(self):
        doc=fixture()
        rows=doc['cases'][1]['events']
        rows.remove(['blocked',IMAGES])
        self.assertEqual(verify(doc)['verdict'],'undetermined')
        rows.remove(['wake',None])
        rows.insert(rows.index(['release','i0']),['wake',None])
        self.assertEqual(verify(doc)['positive'],[True,False])

    def test_invalid_cases(self):
        for key,value in [('limit',5),('pools',{'image':4,'text':2})]:
            doc=fixture()
            doc['cases'][1][key]=value
            with self.assertRaises(ValueError):
                verify(doc)
        for step in (['end','i0'],['idle','text'],['out','t'],['wake',None]):
            doc=fixture()
            doc['cases'][1]['events'].remove(step)
            with self.assertRaises(ValueError):
                verify(doc)
        doc=fixture()
        rows=doc['cases'][1]['events']
        rows[rows.index(['route',['t','text']])]=['route',['t','image']]
        with self.assertRaises(ValueError):
            verify(doc)

    def test_missing_source_never_gets_credit(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)
            (p/'result.json').write_text(json.dumps(dict(trace=fixture())))
            row=feedback.capacity(p)
            self.assertEqual((row['verdict'],row['evidence']),('undetermined',0))
