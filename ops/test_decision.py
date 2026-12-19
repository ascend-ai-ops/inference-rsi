import copy
import json
from pathlib import Path
import unittest

from ops.decision import evaluate_suite
from ops.scenarios import fingerprint, simulated_image_trace


HERE = Path(__file__).parent


def fixture(scenario):
    doc = json.loads((HERE/'example.json').read_text())
    doc['service'].update(scenario=scenario, workload='synthetic-'+scenario,
                          concurrency=2 if scenario == 'mixed' else 1)
    for pair in doc['pairs']:
        for side in ('baseline', 'candidate'):
            row = pair[side][0]
            row.update(input=fingerprint(row['input']), prefix_cache=dict(prompt_tokens=16, cached_tokens=0))
            row['role'] = 'text' if scenario == 'text' else 'image'
            if scenario == 'mixed':
                pair[side].append(dict(row, id='short-'+row['id'], role='short'))
    if scenario != 'text':
        doc['image_cache'] = simulated_image_trace(doc)
    return doc


class SuiteTests(unittest.TestCase):
    def setUp(self):
        self.policy = json.loads((HERE/'example_slo.json').read_text())
        self.required = ['new', 'replay', 'mixed']
        self.docs = [fixture(s) for s in self.required]

    def blocked(self, reason):
        result = evaluate_suite(self.docs, self.policy, self.required)
        self.assertEqual(result['state'], 'hold')
        self.assertFalse(result['auto_promote'])
        self.assertFalse(result['eligible_nodes'])
        self.assertIn(reason, result['reasons'])
        return result

    def test_multimodal_common_capacity(self):
        self.docs[0]['nodes'][0]['free_cores'] = 24
        self.docs[1]['nodes'].reverse()
        before = copy.deepcopy(self.docs)
        result = evaluate_suite(self.docs, self.policy, self.required)
        self.assertEqual(self.docs, before)
        self.assertEqual(result['state'], 'manual_review')
        self.assertEqual(result['eligible_nodes'], [dict(node='a', resource_upper_bound=1)])
        self.assertEqual(result['rollback'], 'v1')
        self.assertFalse(result['auto_promote'])
        self.assertEqual(set(result['scenarios']), set(self.required))
        self.assertFalse(result['reasons'])
        self.assertNotIn('out1', json.dumps(result))

    def test_text_only_and_partial_slo_miss(self):
        self.docs, self.required = [fixture('text')], ['text']
        self.assertEqual(evaluate_suite(self.docs, self.policy, self.required)['state'], 'manual_review')
        # Improvement over baseline can still miss the absolute objective.
        self.policy['limits_ms']['text']['ttft'] = 135
        self.blocked('text:slo:text:1/2')

    def test_no_bypass_via_missing_or_duplicate_scenarios(self):
        self.docs.pop()
        self.blocked('missing_scenario:mixed')
        self.docs.append(fixture('new'))
        self.blocked('duplicate_scenario:new')
        self.required = []
        self.blocked('invalid_required_scenarios')

    def test_same_service(self):
        for field in ('engine', 'model', 'baseline', 'candidate', 'environment',
                      'platform', 'device', 'cores', 'devices'):
            with self.subTest(field=field):
                other = fixture('replay')
                other['service'][field] = 2 if field in ('cores', 'devices') else 'other'
                self.docs[1] = other
                self.assertIsNone(self.blocked('service_mismatch:replay:'+field)['rollback'])

    def test_placement_needs_common_free_node(self):
        self.docs[2]['nodes'][0]['node'] = 'another'
        self.blocked('no_common_node')
        self.docs[2]['nodes'][0]['free_devices'] = 0
        self.blocked('no_capacity:mixed')
        self.docs[2].pop('nodes')
        self.blocked('no_capacity:mixed')
        self.docs[2]['nodes'] = self.docs[0]['nodes'] * 2
        self.blocked('invalid_inventory:mixed')

    def test_all_provided_scenarios_checked(self):
        self.required = ['new', 'replay']
        row = self.docs[2]['pairs'][0]['candidate'][1]
        row['output'] = 'different'
        self.assertEqual(self.blocked('mixed:output_mismatch')['rollback'], 'v1')
        row['input'] = 'different'
        self.blocked('mixed:unmatched')

    def test_one_role_regression_prevents_review(self):
        self.docs[2]['pairs'][1]['candidate'][1]['end_ns'] += 1_000_000
        self.blocked('mixed:warning:short.mean_ms.tpot')

    def test_incomplete_evidence_and_invalid_limits(self):
        self.docs[0]['pairs'].pop()
        self.blocked('new:insufficient')
        self.docs[0]['pairs'][0]['candidate'][0]['role'] = 'private-example'
        self.assertNotIn('private-example', json.dumps(self.blocked('invalid_evidence:0')))
        self.policy['limits_ms']['image']['ttft'] = float('nan')
        self.blocked('invalid_policy')
