import unittest
import tempfile
import json
from pathlib import Path
from unittest.mock import patch
import feedback
import council
import iterate

def sample(b):
    pairs=[dict(order='AB' if i%2==0 else 'BA',a=100,b=b) for i in range(10)]
    return {k:{'pairs':{'code':pairs}} for k in ['224','448','7tiles']}

class TestFeedback(unittest.TestCase):
    def test_grades(self):
        self.assertEqual(feedback.micro('t',sample(50),'code')['reward'],2)
        e=feedback.micro('t',sample(120),'code')
        self.assertEqual((e['reward'],e['punish'],e['evidence']),(0,3,1))
        self.assertEqual(feedback.micro('t',sample(100),'code')['reward'],0)
        self.assertEqual(feedback.service({'valid_output':False})['punish'],6)

    def test_model_cannot_boost(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)
            (path/'result.json').write_text('{"reward":200,"accepted":true}')
            row=feedback.measure(path,{'kind':'codex','name':'unverified'})[0]
            self.assertEqual((row['reward'],row['evidence']),(0,0))

    def test_ranking(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/'omni').mkdir()
            (root/'omni/x.py').write_text('pass')
            opts=[(a,'hyp','x',()) for a in ('lose','win')]
            priority=dict(lose=-3,win=2)
            self.assertEqual(iterate.pending(opts,root,root,priority)['name'],'win')
            self.assertEqual(council.shortlist(dict(priority=priority)),['win'])

    def test_model_cache_and_rejection(self):
        with tempfile.TemporaryDirectory() as d,patch.object(council,'HOME',Path(d)),patch.object(council,'ask') as ask:
            ask.side_effect=[dict(reported='test',role='research',answer=dict(topic='win')),
                             dict(reported='test',role='review',answer=dict(verdict='reject'))]
            dct=dict(priority={'win':1},events=[])
            council.run(dct)
            council.run(dct)
            self.assertEqual(ask.call_count,2)
            self.assertEqual(json.loads((Path(d)/'current.json').read_text())['verdict'],'reject')
