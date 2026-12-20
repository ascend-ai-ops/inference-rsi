import copy
import json
from pathlib import Path
import unittest

from ops.contract import evaluate, fit
from ops.service import compare, summarize

HERE = Path(__file__).parent


class TestContract(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads((HERE/'example.json').read_text())
        self.policy = json.loads((HERE/'example_slo.json').read_text())
        self.pairs = self.doc['pairs']
        self.row = self.pairs[0]['baseline'][0]

    def test_smoke(self):
        result = evaluate(self.doc, self.policy)
        self.assertFalse(result['auto_promote'])
        self.assertEqual(result['state'], 'inspect')
        self.assertEqual(result['baseline']['passed'], 1)
        self.assertEqual(result['candidate']['passed'], 2)
        self.assertEqual(result['baseline']['roles']['text']['p95_ms']['ttft'], 160)
        self.assertAlmostEqual(result['baseline']['slo_requests_s'], 1/.334)
        self.assertNotIn('in1', json.dumps(result))
        self.assertNotIn('out2', json.dumps(result))

    def test_concurrent_window(self):
        other = dict(self.row, id='other', start_ns=5_000_000, end_ns=180_000_000)
        result = summarize([[self.row, other]], self.policy, 2)
        self.assertEqual(result['passed'], 1)
        self.assertEqual(result['seconds'], .18)
        self.assertAlmostEqual(result['per_device_slo_requests_s'], .5/.18)
        self.assertAlmostEqual(result['device_seconds_per_pass'], .36)
        self.policy['limits_ms']['text']['ttft'] = 1
        self.assertIsNone(summarize([[self.row]], self.policy, 1)['device_seconds_per_pass'])

    def test_outputs_and_order(self):
        b = self.pairs[0]['candidate'][0]
        b['finish'] = 'length'
        self.assertEqual(evaluate(self.doc, self.policy)['state'], 'output_mismatch')
        b['input'] = 'new-input'
        self.assertEqual(evaluate(self.doc, self.policy)['state'], 'unmatched')
        self.pairs[0]['order'] = 'BA'
        with self.assertRaisesRegex(ValueError, 'order'):
            evaluate(self.doc, self.policy)

    def test_only_hex_digests_ignore_case(self):
        first = self.pairs[0]
        for key, mismatch in (('input', 'unmatched'), ('output', 'output_mismatch')):
            for value in ('ab'*32, 'ab'*31, 'ab'*31+'xx', 'legacy-id'):
                first['baseline'][0][key] = value
                first['candidate'][0][key] = value.upper()
                expected = 'inspect' if value == 'ab'*32 else mismatch
                self.assertEqual(evaluate(self.doc, self.policy)['state'], expected)
                first['candidate'][0][key] = value

    def test_metric_regression(self):
        self.pairs[0]['candidate'][0]['end_ns'] += 1_000_000
        result = evaluate(self.doc, self.policy)
        self.assertIn('text.mean_ms.tpot', result['warnings'])
        self.assertEqual(result['state'], 'retest')

    def test_partial_pair_and_overlapping_waves(self):
        self.pairs.pop()
        self.assertEqual(evaluate(self.doc, self.policy)['state'], 'insufficient')
        base = [self.pairs[0]['baseline']]
        with self.assertRaisesRegex(ValueError, 'unpaired'):
            compare(base + [self.pairs[0]['candidate']], base, self.policy, 1)
        with self.assertRaisesRegex(ValueError, 'overlapping'):
            summarize([base[0], [dict(self.row, id='other')]], self.policy, 1)
        self.pairs[0]['candidate'].clear()
        with self.assertRaises(ValueError):
            evaluate(self.doc, self.policy)

    def test_bad_evidence(self):
        for fields in [dict(tokens=1), dict(start_ns=-1), dict(first_ns=float('nan')),
                       dict(end_ns=1400), dict(finish='error'), dict(output=''), dict(id='')]:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                summarize([[dict(self.row, **fields)]], self.policy, 1)
        for x in [0, -1, float('nan'), True]:
            policy = copy.deepcopy(self.policy)
            policy['limits_ms']['text']['ttft'] = x
            with self.assertRaises(ValueError):
                evaluate(self.doc, policy)

    def test_fake_mixed_or_concurrency(self):
        self.doc['service']['scenario'] = 'mixed'
        with self.assertRaisesRegex(ValueError, 'mixed'):
            evaluate(self.doc, self.policy)
        self.doc['service'].update(scenario='text', concurrency=2)
        self.pairs[0]['baseline'].append(dict(self.row, id='late', start_ns=self.row['end_ns']))
        with self.assertRaisesRegex(ValueError, 'concurrency'):
            evaluate(self.doc, self.policy)

    def test_fit(self):
        service, nodes = self.doc['service'], self.doc['nodes']
        self.assertEqual([p['resource_upper_bound'] for p in fit(service, nodes)], [1, 0])
        nodes[0]['free_devices'] = 0
        self.assertEqual(fit(service, nodes)[0]['resource_upper_bound'], 0)
        with self.assertRaises(ValueError):
            fit(service, nodes*2)
