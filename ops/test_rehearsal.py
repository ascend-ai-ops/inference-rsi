"""Two engines, two windows and no hardware, deployment or real traffic."""
from copy import deepcopy
from itertools import product
import json
import unittest
from unittest.mock import patch

from . import parity, pipeline, rehearsal, rollout, scenarios, summary


def alignment(pair, policy):
    a, b = pair
    return parity.compare(a, pipeline.run(a, policy), b, pipeline.run(b, policy), policy)


def move(row, delta):
    row['start_ns'] += delta
    if 'events' in row:
        for event in row['events']:
            event[0] += delta
    else:
        for key in ('first_ns', 'end_ns'):
            row[key] += delta


def repeat_pattern(bundle, pattern, label):
    doc = bundle['documents'][1]
    for pair, slots in zip(doc['pairs'], pattern):
        for arm in ('baseline', 'candidate'):
            for row, sample in zip(pair[arm], slots):
                row['input'] = pipeline.fingerprint([label, sample])
    doc['image_cache'] = scenarios.simulated_image_trace(doc)


class JointRehearsalTests(unittest.TestCase):
    def setUp(self):
        self.policy = pipeline.read(summary.POLICY)
        self.initial = [scenarios.fixture(engine) for engine in ('vllm', 'sglang')]
        self.later = [scenarios.fixture(engine, True) for engine in ('vllm', 'sglang')]

    def args(self):
        return self.initial, self.later, alignment(self.initial, self.policy), self.policy

    def result(self):
        result = rehearsal.rehearse(*self.args())
        self.assertIs(result['auto_promote'], False)
        self.assertNotIn('rollback', result)
        return result

    def test_one_decode_per_document_and_no_operational_details(self):
        self.later[1]['documents'].reverse()
        args = self.args()
        before = deepcopy(args)
        with patch.object(pipeline, 'normalize', wraps=pipeline.normalize) as normalize:
            report = rehearsal.rehearse(*args)
            self.assertEqual(normalize.call_count, 16)
        self.assertEqual(args, before)
        self.assertEqual(report['state'], 'manual_review')
        self.assertEqual(report['holdout']['state'], 'matched')
        self.assertIsNone(report['suggestion'])
        self.assertEqual(set(report['engines']), {'left', 'right'})
        for i, name in enumerate(('left', 'right')):
            frozen = pipeline.run(self.initial[i], self.policy)
            plan = rollout.plan(self.initial[i], frozen, self.policy, self.later[i])
            self.assertEqual(report['engines'][name]['plan_sha256'], pipeline.fingerprint(plan))
        self.assertEqual(report['holdout']['parity_sha256'], pipeline.fingerprint(alignment(self.later, self.policy)))
        doc = self.initial[0]['documents'][0]
        row = doc['pairs'][0]['baseline'][0]
        rendered = json.dumps(report)
        for field in (row['id'], row['input'], doc['image_cache'][0]['image_sha256'], 'original',
                      'proposal', 'node-a', '910B2', 'start_ns', 'data:', 'eligible_nodes'):
            self.assertNotIn(field, rendered)
        self.assertEqual(rehearsal.verify(*args, json.loads(rendered)), report)

    def test_bind_both_windows_engine_order_policy_and_decision(self):
        args = self.args()
        saved = rehearsal.rehearse(*args)
        for index in (0, 1):
            changed = deepcopy(args)
            changed[index].reverse()
            with self.assertRaisesRegex(ValueError, 'drift'):
                rehearsal.verify(*changed, saved)
        for index in (0, 1):
            changed = deepcopy(args)
            changed[1][index]['documents'][0]['service']['workload'] = 'other'
            with self.assertRaisesRegex(ValueError, 'joint rehearsal drift'):
                rehearsal.verify(*changed, saved)
        with self.assertRaisesRegex(ValueError, 'initial parity drift'):
            rehearsal.rehearse(*args[:3], dict(self.policy, arrival_tolerance_ns=1))
        with self.assertRaisesRegex(ValueError, 'initial parity drift'):
            rehearsal.rehearse(*args[:2], dict(args[2], auto_promote=0), self.policy)
        with self.assertRaisesRegex(ValueError, 'joint rehearsal drift'):
            rehearsal.verify(*args, dict(saved, auto_promote=0))
        with self.assertRaisesRegex(ValueError, 'two engines'):
            rehearsal.rehearse(self.initial[:1], *args[1:])

    def test_initial_drift_and_mixed_sources_stop_before_rehearsing(self):
        self.later[1]['source'] = 'recorded'
        report = self.result()
        self.assertEqual(report['reasons'], ['source_mismatch'])
        self.assertFalse(report['engines'])
        self.initial[1] = deepcopy(self.initial[0])
        report = self.result()
        self.assertEqual(report['reasons'], ['initial:same_engine'])
        self.assertIsNone(report['holdout'])
        self.assertFalse(report['engines'])

    def test_local_success_does_not_override_held_output_drift(self):
        for arm in ('baseline', 'candidate'):
            event = self.later[1]['documents'][2]['pairs'][1][arm][2]['events'][0]
            event[1] = event[1].replace('"ok"', '"different"')
        report = self.result()
        self.assertEqual(report['state'], 'hold')
        self.assertEqual(report['reasons'], ['holdout:mixed:output'])
        self.assertEqual(report['suggestion']['topic'], 'engine_output')
        self.assertTrue(all(p['state'] == 'manual_review' for p in report['engines'].values()))
        first = report['holdout']['scenarios']['mixed']['first_mismatch']
        self.assertEqual(first, dict(round=1, arm='candidate', slot=2, code='output'))

    def test_diagonal_spread_boundary(self):
        self.policy['arrival_tolerance_ns'] = 100
        for arm in ('baseline', 'candidate'):
            move(self.initial[0]['documents'][2]['pairs'][1][arm][2], -50)
            move(self.later[1]['documents'][2]['pairs'][1][arm][2], 50)
        self.assertEqual(self.result()['state'], 'manual_review')
        move(self.later[1]['documents'][2]['pairs'][1]['candidate'][2], 1)
        report = self.result()
        self.assertEqual(report['state'], 'hold')
        self.assertEqual(report['reasons'], ['joint_arrival_mismatch:mixed'])
        self.assertEqual(report['arrival']['mixed']['max_spread_ns'], 101)
        self.assertEqual(report['suggestion']['topic'], 'arrival_schedule')
        self.assertEqual(report['holdout']['state'], 'matched')
        self.assertTrue(all(p['state'] == 'manual_review' for p in report['engines'].values()))

    def test_compare_all_eight_offsets_to_pairwise_oracle(self):
        def evaluation(a, b):
            def wave(delta):
                return [dict(start_ns=500), dict(start_ns=500+delta)]
            return None, [dict(service=dict(scenario='text'), pairs=[dict(baseline=wave(a), candidate=wave(b))])]
        options = {(a,b): evaluation(a,b) for a,b in product(range(3), repeat=2)}
        for values in product(range(3), repeat=8):
            observations = [options[values[i:i+2]] for i in range(0, 8, 2)]
            result = rehearsal._arrivals(observations, dict(arrival_tolerance_ns=1))['text']
            worst = max(abs(x-y) for x in values for y in values)
            self.assertEqual(result['max_spread_ns'], worst)
            self.assertEqual(result['over_limit'], int(worst > 1))

    def test_engine_regression_kept_local_and_reuse_has_priority(self):
        for event in self.later[0]['documents'][2]['pairs'][0]['candidate'][2]['events'][1:]:
            event[0] += 170_000_000
        report = self.result()
        self.assertEqual(report['engines']['left']['state'], 'rollback_review')
        self.assertEqual(report['state'], 'hold')
        self.assertEqual(report['suggestion']['topic'], 'slo')
        self.later[1] = deepcopy(self.initial[1])
        report = self.result()
        self.assertEqual(report['engines']['left']['state'], 'rollback_review')
        self.assertIn('reused_input', report['engines']['right']['reasons'])
        self.assertEqual(report['suggestion']['topic'], 'holdout_conditions')
        self.assertFalse(report['arrival'])

    def test_same_repetition_counts_in_different_waves(self):
        for pair, label in ((self.initial, 'original'), (self.later, 'fresh')):
            for bundle in pair:
                repeat_pattern(bundle, ['aa', 'bb', 'cc', 'dd'], label)
        self.assertEqual(self.result()['state'], 'manual_review')
        for bundle in self.later:
            repeat_pattern(bundle, ['ab', 'ab', 'cd', 'cd'], 'fresh')
        report = self.result()
        self.assertEqual(report['holdout']['state'], 'matched')
        self.assertEqual(report['state'], 'hold')
        self.assertEqual(report['engines']['right']['reasons'], ['wave_profile_changed'])

    def test_shared_image_collapse_despite_distinct_inputs(self):
        for bundle in self.later:
            for r in bundle['documents'][1]['image_cache']:
                r['image_sha256'] = 'c'*64
        report = self.result()
        self.assertEqual(report['holdout']['state'], 'matched')
        self.assertEqual(report['engines']['left']['reasons'], ['image_reuse_changed'])
        self.assertEqual(report['suggestion']['topic'], 'cache')

    def test_shared_prompt_length_change_with_constant_cache_hits(self):
        for bundle in self.later:
            doc = bundle['documents'][2] = pipeline.normalize(bundle['documents'][2])
            for arm in ('baseline', 'candidate'):
                doc['pairs'][0][arm][0]['prefix_cache']['prompt_tokens'] = 512
        report = self.result()
        self.assertEqual(report['holdout']['state'], 'matched')
        self.assertEqual(report['engines']['left']['reasons'], ['prompt_profile_changed'])
        self.assertEqual(report['suggestion']['topic'], 'holdout_conditions')

    def test_common_order_change_and_timing_change(self):
        for bundle in self.later:
            for pair in bundle['documents'][2]['pairs']:
                pair['order'] = pair['order'][::-1]
                for arm in ('baseline', 'candidate'):
                    earlier = (pair['order'] == 'AB') == (arm == 'baseline')
                    for row in pair[arm]:
                        move(row, -1_000_000_000 if earlier else 1_000_000_000)
        report = self.result()
        self.assertEqual(report['holdout']['state'], 'matched')
        self.assertEqual(report['engines']['right']['reasons'], ['wave_profile_changed'])
        self.later[1] = scenarios.fixture('sglang', True)
        self.later[1]['documents'][0] = pipeline.normalize(self.later[1]['documents'][0])
        self.later[1]['documents'][0]['timing'] = 'last_token'
        self.assertEqual(self.result()['engines']['right']['reasons'], ['wave_profile_changed'])

    def test_placement_is_checked_per_engine_across_time(self):
        self.policy.update(target_replicas=3, tolerated_node_failures=1, min_device_memory_mib=40960)
        self.initial = [scenarios.with_cluster(b) for b in self.initial]
        self.later = [scenarios.with_cluster(b) for b in self.later]
        self.later[1] = scenarios.with_cluster(self.later[1], (1, 2, 2))
        report = self.result()
        self.assertEqual(report['holdout']['state'], 'matched')
        self.assertEqual(report['engines']['right']['reasons'], ['insufficient_failover'])
        self.assertEqual(report['suggestion']['topic'], 'capacity')
        self.assertFalse(report['arrival'])
