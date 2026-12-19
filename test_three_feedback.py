"""The reviewed 3-vs-4 falsifier must not replace the performance credit gate."""
import unittest
from unittest.mock import MagicMock, patch, sentinel

import feedback
from omni import three_compare
from test_eight_feedback import example


def sample():
    doc = example()
    doc['candidate'] = 'unroll3'
    doc['tails'] = [dict(n=n, verified=['baseline','unroll3'])
                    for n in [*range(13),255,256,257,258]]
    for i,block in enumerate(doc['blocks']):
        block['seed'] = 34021+i
        for group in block['raw'].values():
            group['pairs']['unroll3'] = group['pairs'].pop('unroll8')
            for t in group['tiles']:
                t['verified'] = ['baseline','unroll3']
    return doc


class TestThree(unittest.TestCase):
    def test_only_factor_changes(self):
        base = three_compare.base
        initial = base.FACTORS
        def build(_):
            self.assertEqual(base.FACTORS, (*initial,3))
            return dict(unroll4=sentinel.four,unroll3=sentinel.three), {'command':['cc']}
        with patch.object(three_compare.platform,'machine',return_value='arm64'), \
             patch.object(three_compare,'subprocess'), patch.object(base,'compile_ops',side_effect=build), \
             patch.object(base,'buffers'), patch.object(base,'write_json'), \
             patch.object(base,'measure',return_value=({},{})) as measure:
            three_compare.run(MagicMock())
            self.assertEqual(base.FACTORS,initial)
            self.assertEqual([c.args[3] for c in measure.call_args_list],list(range(34021,34026)))
            for call in measure.call_args_list:
                self.assertEqual(call.args[0],dict(baseline=sentinel.four,unroll3=sentinel.three))
                self.assertEqual(call.args[1],['unroll3'])

    def test_falsifier_and_score(self):
        for wins,supported,reward,punish in [(0,False,0,3),(25,False,0,0),
                                             (26,True,0,0),(40,True,2,0)]:
            doc = sample()
            pairs = [p for b in doc['blocks'] for p in b['raw']['224']['pairs']['unroll3']]
            for p in pairs[wins:]:
                p['b'] = 105
            row = feedback.compare_three(doc)
            self.assertEqual(row['topic'],'arm64/3-vs-4')
            self.assertEqual((row['hypothesis_supported'],row['reward'],row['punish']),
                             (supported,reward,punish))
            self.assertEqual(sum(x['wins'] for x in row['block_stats']['224']),wins)
            self.assertEqual(len(row['block_stats']['224']),5)

    def test_rejects_mismatched_group_or_tail(self):
        for key in ('factor','order','tail','seed'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                doc = sample()
                if key=='factor': doc['candidate']='unroll8'
                if key=='order': doc['blocks'][3]['raw']['wide']['pairs']['unroll3'][9]['order']='AB'
                if key=='tail': doc['tails'][-1]['verified'].pop()
                if key=='seed': doc['blocks'][4]['seed']=34022
                feedback.compare_three(doc)
