import unittest
from unittest.mock import patch, sentinel

import feedback
from omni import eight_compare


def example(b=80):
    doc = dict(arch='arm64', os='Darwin', threads=1, affinity='default',
               baseline='unroll4', candidate='unroll8', blocks=[])
    shapes = {'224': [224*224], '448': [448*448], '672': [672*672],
              '7tiles': [546*364]+[448*448]*6, 'wide': [1600*400]}
    for seed in range(84021, 84026):
        raw = {}
        for name, dims in shapes.items():
            tiles = [dict(n=3*n, verified=['baseline', 'unroll8']) for n in dims]
            pairs = [dict(a=100, b=b, order=order) for order in ['AB','BA']*5]
            raw[name] = dict(tiles=tiles, pairs={'unroll8': pairs})
        doc['blocks'].append(dict(seed=seed, raw=raw))
    return doc


class EightTest(unittest.TestCase):
    def test_reference_is_four(self):
        ops = dict(unroll4=sentinel.four, unroll8=sentinel.eight)
        with patch.object(eight_compare.platform, 'machine', return_value='arm64'), \
             patch.object(eight_compare, 'subprocess'), patch.object(eight_compare, 'base') as base:
            base.compile_ops.return_value = (ops, {'command':['cc']})
            base.measure.return_value = ({}, {})
            eight_compare.run(unittest.mock.MagicMock())
            self.assertEqual(base.measure.call_count, 5)
            for args, _ in base.measure.call_args_list:
                self.assertEqual(args[0], {'baseline':sentinel.four, 'unroll8':sentinel.eight})
                self.assertEqual(args[1], ['unroll8'])

    def test_feedback_and_falsifier(self):
        for time, result in [(80,(2,0,True)), (120,(0,3,False)), (100,(0,0,False))]:
            row = feedback.compare_eight(example(time))
            self.assertEqual((row['reward'],row['punish'],row['hypothesis_supported']),result)
        doc = example()
        for block in doc['blocks']:
            for p in block['raw']['wide']['pairs']['unroll8']:
                p['b'] = 110
        row = feedback.compare_eight(doc)
        self.assertEqual((row['wins']['wide'],row['gain_pct']['wide'],row['punish']), (0,-10,3))
        self.assertFalse(row['hypothesis_supported'])

    def test_median_and_consistency_are_distinct(self):
        doc = example()
        for block in doc['blocks']:
            for p in block['raw']['448']['pairs']['unroll8'][:3]:
                p['b'] = 120
        row = feedback.compare_eight(doc)
        self.assertEqual((row['wins']['448'],row['reward'],row['punish']), (35,0,0))
        self.assertTrue(row['hypothesis_supported'])

    def test_rejects_incomplete_or_mislabelled_data(self):
        for key in ('order','pairs','tiles','verified','seed','baseline'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                doc = example()
                group = doc['blocks'][0]['raw']['7tiles']
                if key=='order': group['pairs']['unroll8'][0]['order']='BA'
                if key=='pairs': group['pairs']['unroll8'].pop()
                if key=='tiles': group['tiles'].pop()
                if key=='verified': group['tiles'][3]['verified'].pop()
                if key=='seed': doc['blocks'][1]['seed']=84021
                if key=='baseline': doc['baseline']='unroll2'
                feedback.compare_eight(doc)
