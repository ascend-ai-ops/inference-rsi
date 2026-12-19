import unittest,tempfile
from pathlib import Path
from unittest.mock import patch
import loop

class Tests(unittest.TestCase):
    def setUp(self):
        def pair(ms,order):
            b=dict(environment='hw',workload='w',output='answer',ttft=100,tpot=4,e2e=120)
            return dict(base=b,candidate=dict(b,ttft=ms),order=order)
        self.t=dict(kind='code',workload='w',mechanism_evidence='trace',pairs={k:[pair(v,s) for s in ('AB','BA')] for k,v in [('kp',90),('x86',100)]})
    def test_gate(self):
        self.assertIn('人工复核',loop.evaluate(self.t)['review'][0])
        del self.t['pairs']['x86']
        self.assertIn('缺跨平台对照',loop.evaluate(self.t)['review'])
    def test_unsafe(self):
        for key,value in [('workload','hot'),('output','bad'),('environment','other'),('ttft',0)]:
            self.setUp()
            self.t['pairs']['kp'][1]['candidate'][key]=value
            with self.assertRaises(ValueError):loop.evaluate(self.t)
    def test_regression(self):
        self.t['pairs']['x86'][1]['candidate']['ttft']=101
        self.t['pairs']['kp'][0]['candidate']['tpot']=6
        self.assertEqual(len(loop.evaluate(self.t)['review']),2)
    def test_duplicate(self):
        with tempfile.TemporaryDirectory() as d,patch.object(loop,'DB',Path(d)):
            loop.save('a',{},self.t)
            with self.assertRaises(ValueError):loop.save('a',{},self.t)
