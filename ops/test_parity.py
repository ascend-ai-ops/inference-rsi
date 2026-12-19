"""Cross-engine controls that independent service summaries cannot resolve."""
from copy import deepcopy
import json
import unittest

from . import parity, pipeline, scenarios, summary


class EngineParityTests(unittest.TestCase):
    def setUp(self):
        self.policy = pipeline.read(summary.POLICY)
        self.left = scenarios.fixture()
        self.right = scenarios.fixture('sglang')

    def inputs(self):
        return (self.left, pipeline.run(self.left, self.policy),
                self.right, pipeline.run(self.right, self.policy), self.policy)

    def compare(self):
        return parity.compare(*self.inputs())

    def waves(self, index):
        doc = self.right['documents'][index] = pipeline.normalize(self.right['documents'][index])
        return doc

    def test_aligned_mixed_protocols_different_request_ids_and_labels(self):
        doc = self.waves(0)
        for pair in doc['pairs']:
            for arm in ('baseline', 'candidate'):
                for row in pair[arm]:
                    row['id'] = 'local-' + row['id']
                    for k in ('input', 'output'):
                        row[k] = row[k].upper()
        for d in self.right['documents']:
            d['service'].update(baseline='engine-old', candidate='engine-new')
            for r in d.get('image_cache', []):
                r['revision'] = 'engine-old' if r['revision'] == 'original' else 'engine-new'
                if d is doc:
                    r['id'] = 'local-' + r['id']
        self.right['documents'].reverse()
        self.right['required_scenarios'].reverse()
        before = deepcopy(self.right)
        args = self.inputs()
        report = parity.compare(*args)
        self.assertEqual(self.right, before)
        self.assertEqual(report['state'], 'matched')
        self.assertFalse(report['auto_promote'])
        self.assertIsNone(report['suggestion'])
        self.assertEqual(sum(s['compared_requests'] for s in report['scenarios'].values()), 72)
        self.assertEqual(report['scenarios']['mixed']['compared_by_role'], dict(image=8, long=8, short=8))
        self.assertEqual(parity.verify(*args, json.loads(json.dumps(report))), report)

    def test_receipts_policy_and_report_cannot_drift(self):
        args = self.inputs()
        report = parity.compare(*args)
        report['auto_promote'] = 0
        with self.assertRaisesRegex(ValueError, 'engine parity drift'):
            parity.verify(*args, report)
        for i in (1, 3):
            corrupted = deepcopy(args)
            corrupted[i]['review']['scenarios']['mixed']['cache']['prefix_pairs'] += 1
            with self.assertRaisesRegex(ValueError, 'service review drift'):
                parity.compare(*corrupted)
        with self.assertRaisesRegex(ValueError, 'service review drift'):
            parity.compare(*args[:-1], dict(self.policy, arrival_tolerance_ns=1))
        self.right['documents'][0]['service']['engine'] = 'other'
        with self.assertRaisesRegex(ValueError, 'service review drift'):
            parity.compare(*args)

    def test_source_engine_service_and_coverage_gates(self):
        self.right['source'] = 'recorded'
        self.assertEqual(self.compare()['reasons'], ['source_mismatch'])
        for key, value in (('engine', ' VLLM '), ('model', 'another'), ('environment', 'other'),
                           ('cores', 4)):
            self.right = scenarios.fixture('sglang')
            for doc in self.right['documents']:
                doc['service'][key] = value
            result = self.compare()
            self.assertEqual(result['reasons'], ['same_engine' if key == 'engine' else 'service_mismatch:'+key])
            self.assertFalse(result['scenarios'])
        self.right = scenarios.fixture('sglang')
        self.right['required_scenarios'].pop()
        self.assertEqual(self.compare()['reasons'], ['scenario_mismatch'])
        self.right['documents'].pop()
        self.assertEqual(self.compare()['reasons'], ['scenario_mismatch'])

    def test_independent_capacity_or_service_failure_blocks_comparison(self):
        self.policy['target_replicas'] = 2
        result = self.compare()
        self.assertEqual(result['reasons'], ['left_blocked', 'right_blocked'])
        self.assertEqual(result['suggestion']['topic'], 'capacity')
        self.policy.pop('target_replicas')
        for event in self.right['documents'][2]['pairs'][0]['candidate'][2]['events']:
            event[0] += 170_000_000
        result = self.compare()
        self.assertEqual(result['reasons'], ['right_blocked'])
        self.assertEqual(result['suggestion']['topic'], 'slo')
        self.assertFalse(result['scenarios'])

    def test_ba_output_token_and_finish_mismatch_without_leaking_rows(self):
        doc = self.waves(2)
        pair = doc['pairs'][1]
        for arm in ('baseline', 'candidate'):
            row = pair[arm][2]
            row.update(output='b'*64, tokens=3, finish='length', id='private-'+arm)
        report = self.compare()
        mixed = report['scenarios']['mixed']
        self.assertEqual(mixed['mismatches'], dict(output=2, finish=2, tokens=2))
        self.assertEqual(mixed['first_mismatch'], dict(code='output', round=1, arm='candidate', slot=2))
        self.assertEqual(report['suggestion']['topic'], 'engine_output')
        self.assertEqual(report['state'], 'hold')
        for text in (row['id'], row['input'], row['output'], 'node-a', '910B2', 'data:',
                     doc['image_cache'][0]['image_sha256'], 'start_ns', 'ttft', 'requests_s'):
            self.assertNotIn(text, json.dumps(report))

    def test_input_permutation_suppresses_output_attribution(self):
        pair = self.waves(3)['pairs'][0]
        for arm in ('baseline', 'candidate'):
            x, y = pair[arm]
            x['input'], y['input'] = y['input'], x['input']
            x['output'] = 'd'*64
        result = self.compare()
        self.assertEqual(result['reasons'], ['text:input'])
        self.assertEqual(result['scenarios']['text']['mismatches'], dict(input=4))
        self.assertEqual(result['scenarios']['text']['compared_requests'], 0)
        self.assertEqual(result['suggestion']['topic'], 'engine_conditions')

    def test_prompt_and_image_bindings_even_when_summaries_match(self):
        doc = self.waves(0)
        for arm in ('baseline', 'candidate'):
            row = doc['pairs'][0][arm][0]
            row['prefix_cache']['prompt_tokens'] += 1
            next(r for r in doc['image_cache'] if r['id'] == row['id'])['image_sha256'] = 'f'*64
        args = self.inputs()
        self.assertEqual(args[1]['review']['scenarios'], args[3]['review']['scenarios'])
        report = parity.compare(*args)
        self.assertEqual(report['scenarios']['new']['mismatches'], dict(image=2, prompt_tokens=2))
        self.assertEqual(report['scenarios']['new']['compared_requests'], 0)

    def test_replay_hit_counts_and_prefix_counters_are_independent(self):
        doc = self.waves(1)
        for r in doc['image_cache']:
            r.update(hits=1, lookups=1)
        for arm in ('baseline', 'candidate'):
            doc['pairs'][0][arm][1]['prefix_cache']['cached_tokens'] = 2
        result = self.compare()
        self.assertEqual(result['scenarios']['replay']['mismatches'], dict(cached_tokens=2, image_cache=16))

    def test_missing_prefix_on_both_engines_is_unknown(self):
        for suite in (self.left, self.right):
            doc = suite['documents'][3] = pipeline.normalize(suite['documents'][3])
            for pair in doc['pairs']:
                for arm in ('baseline', 'candidate'):
                    for row in pair[arm]:
                        row.pop('prefix_cache')
        self.assertEqual(self.compare()['reasons'], ['text:missing_prefix'])

    def test_clock_origin_and_spread_across_four_arms(self):
        self.policy['arrival_tolerance_ns'] = 100
        for suite, offset in ((self.left, 50), (self.right, -50)):
            doc = suite['documents'][2] = pipeline.normalize(suite['documents'][2])
            for row in doc['pairs'][1]['candidate']:
                for key in ('start_ns', 'first_ns', 'end_ns'):
                    row[key] += 20000 + (offset if row['role'] == 'image' else 0)
        self.assertEqual(self.compare()['state'], 'matched')
        for key in ('start_ns', 'first_ns', 'end_ns'):
            doc['pairs'][1]['candidate'][1][key] -= 1
        report = self.compare()
        self.assertEqual(report['reasons'], ['mixed:arrival'])
        self.assertEqual(report['scenarios']['mixed']['arrival']['max_spread_ns'], 101)
        self.assertEqual(report['scenarios']['mixed']['compared_requests'], 0)

    def test_order_and_round_count_must_match_before_join(self):
        doc = self.waves(3)
        for pair in doc['pairs']:
            pair['order'] = pair['order'][::-1]
            for arm in ('baseline', 'candidate'):
                shift = 1_000_000_000 if (pair['order'] == 'BA') == (arm == 'baseline') else -1_000_000_000
                for row in pair[arm]:
                    for key in ('start_ns', 'first_ns', 'end_ns'):
                        row[key] += shift
        self.assertEqual(self.compare()['reasons'], ['text:layout'])
        self.right = scenarios.fixture('sglang')
        doc = self.waves(3)
        doc['pairs'] = doc['pairs'][:2]
        self.assertEqual(self.compare()['reasons'], ['text:layout'])

    def test_role_and_workload_are_not_interchangeable(self):
        doc = self.waves(3)
        for pair in doc['pairs']:
            for arm in ('baseline', 'candidate'):
                pair[arm][0]['role'] = 'long'
        report = self.compare()
        self.assertEqual(report['reasons'], ['text:role'])
        self.assertEqual(report['scenarios']['text']['mismatches'], dict(role=8))
        doc['service']['workload'] = 'different'
        self.assertEqual(self.compare()['reasons'], ['text:workload'])

    def test_latency_differences_do_not_rank_or_disqualify_equivalent_outputs(self):
        for doc in self.right['documents']:
            for pair in doc['pairs']:
                for arm in ('baseline', 'candidate'):
                    for row in pair[arm]:
                        for event in row['events']:
                            event[0] += 1_000_000
        args = self.inputs()
        self.assertNotEqual(args[1]['review']['scenarios'], args[3]['review']['scenarios'])
        report = parity.compare(*args)
        self.assertEqual(report['state'], 'matched')
        self.assertNotIn('ttft', json.dumps(report))

    def test_ambiguous_waves_and_legacy_digests_fail_closed(self):
        doc = self.waves(3)
        timing = doc.pop('timing')
        self.assertEqual(self.compare()['reasons'], ['text:timing'])
        doc['timing'] = 'last_token'
        self.assertEqual(self.compare()['reasons'], ['text:timing'])
        doc['timing'] = timing
        for arm in ('baseline', 'candidate'):
            doc['pairs'][0][arm][0]['output'] = 'private-value'
        report = self.compare()
        self.assertEqual(report['reasons'], ['text:invalid_digest'])
        self.assertNotIn('private-value', json.dumps(report))
        self.right['documents'][1]['timing'] = 'last_token'
        with self.assertRaisesRegex(ValueError, 'contradictory SSE timing'):
            self.compare()
