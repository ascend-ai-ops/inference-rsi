"""Multi-window evidence checks using deterministic synthetic service requests."""
from copy import deepcopy
from itertools import product
import json
import unittest
from unittest.mock import patch

from . import parity, pipeline, rehearsal, scenarios, series, summary


def pair(index=None, **options):
    return [scenarios.fixture(engine, index is not None, window=index, **options)
            for engine in ('vllm', 'sglang')]


def freeze(initial, policy):
    a, b = initial
    return parity.compare(a, pipeline.run(a, policy), b, pipeline.run(b, policy), policy)


def change_ids(window):
    for bundle in window:
        for doc in bundle['documents']:
            for wave in doc['pairs']:
                for arm in ('baseline', 'candidate'):
                    for row in wave[arm]:
                        row['id'] = 'renamed-' + row['id']
            for item in doc.get('image_cache', []):
                item['id'] = 'renamed-' + item['id']


def shift(window, delta):
    for bundle in window:
        for arm in ('baseline', 'candidate'):
            row = bundle['documents'][2]['pairs'][1][arm][2]
            row['start_ns'] += delta
            for event in row['events']:
                event[0] += delta


class SeriesTests(unittest.TestCase):
    def setUp(self):
        self.policy = pipeline.read(summary.POLICY)
        self.initial = pair()
        self.held = [pair(1), pair(2)]

    def run_series(self):
        result = series.assess(self.initial, self.held, freeze(self.initial, self.policy), self.policy)
        self.assertFalse(result['auto_promote'])
        self.assertNotIn('rollback', result)
        return result

    def test_each_document_once_and_each_report_reproducible(self):
        frozen = freeze(self.initial, self.policy)
        before = deepcopy(self.held)
        with patch.object(pipeline, 'normalize', wraps=pipeline.normalize) as normalize:
            result = series.assess(self.initial, iter(self.held), frozen, self.policy)
            self.assertEqual(normalize.call_count, 24)
        self.assertEqual(self.held, before)
        self.assertEqual(result['state'], 'manual_review')
        self.assertEqual(result['disjoint_reviews'], 2)
        self.assertEqual(result['shared_samples'], dict(inputs=0, images=0))
        for window, entry in zip(self.held, result['windows']):
            standalone = rehearsal.rehearse(self.initial, window, frozen, self.policy)
            self.assertEqual(entry['rehearsal_sha256'], pipeline.fingerprint(standalone))
            self.assertEqual(entry['overlap'], dict(inputs=0, images=0))
        output = json.dumps(result)
        doc = self.held[0][0]['documents'][0]
        row = doc['pairs'][0]['candidate'][0]
        for value in ('node-a', '910B2', 'data:', 'start_ns', 'eligible_nodes',
                      row['id'], row['input'], doc['image_cache'][0]['image_sha256']):
            self.assertNotIn(value, output)
        self.assertEqual(result, series.verify(self.initial, self.held, frozen, self.policy, json.loads(output)))

    def test_rename_does_not_create_independent_evidence(self):
        self.held.append(deepcopy(self.held[0]))
        change_ids(self.held[2])
        report = self.run_series()
        self.assertEqual(report['state'], 'hold')
        self.assertEqual(report['manual_reviews'], 3)
        self.assertEqual(report['disjoint_reviews'], 1)
        self.assertEqual(report['shared_samples'], dict(inputs=36, images=20))
        a, b, c = report['windows']
        self.assertNotEqual(a['pair_sha256'], c['pair_sha256'])
        self.assertEqual(a['overlap'], c['overlap'])
        self.assertEqual(b['overlap'], dict(inputs=0, images=0))
        self.assertEqual(report['suggestion']['topic'], 'series_samples')
        self.held.reverse()
        reversed_report = self.run_series()
        self.assertEqual(reversed_report['disjoint_reviews'], report['disjoint_reviews'])
        self.assertEqual(reversed_report['reasons'], report['reasons'])
        self.assertEqual(reversed_report['suggestion'], report['suggestion'])

    def test_case_and_scene_changes_cannot_hide_reuse(self):
        for bundle in self.held[1]:
            for arm in ('candidate','baseline'):
                source = self.held[0][0]['documents'][2]['pairs'][0][arm][2]
                bundle['documents'][3]['pairs'][0][arm][0]['input'] = source['input'].upper()
        result = self.run_series()
        self.assertEqual(result['manual_reviews'], 2)
        self.assertEqual(result['disjoint_reviews'], 0)
        self.assertEqual(result['shared_samples'], dict(inputs=1, images=0))
        self.assertEqual(result['reasons'], ['reused_inputs'])

    def test_failed_window_still_contributes_membership_from_both_arms_and_engines(self):
        # Contaminate just the right candidate of a failed window.
        copied = self.held[1][0]['documents'][3]['pairs'][1]['baseline'][0]['input']
        self.held[0][1]['documents'][3]['pairs'][0]['candidate'][1]['input'] = copied
        result = self.run_series()
        self.assertEqual(result['manual_reviews'], 1)
        self.assertEqual(result['disjoint_reviews'], 0)
        self.assertEqual(result['windows'][1]['overlap']['inputs'], 1)
        self.assertIn('window_blocked', result['reasons'])
        self.assertIn('reused_inputs', result['reasons'])

    def test_image_reuse_across_prompts_and_windows(self):
        source = self.held[0][0]['documents'][0]['image_cache'][0]['image_sha256']
        for bundle in self.held[1]:
            rows = bundle['documents'][1]['image_cache']
            for r in rows:
                if r['input'] == rows[0]['input']:
                    r['image_sha256'] = source.upper()
        result = self.run_series()
        self.assertEqual(result['manual_reviews'], 2)
        self.assertEqual(result['disjoint_reviews'], 0)
        self.assertEqual(result['shared_samples'], dict(inputs=0, images=1))
        self.assertNotIn(source, json.dumps(result))

    def test_counter_matches_exhaustive_window_membership(self):
        # Every subset of three sample identities in each of four windows.
        for masks in product(range(8), repeat=4):
            groups = [dict(inputs={i for i in range(3) if m & (1 << i)}, images=set()) for m in masks]
            entries = [dict(overlap={}) for _ in masks[1:]]
            actual = series._overlaps(groups, entries)
            all_shared = set()
            for i, entry in enumerate(entries, 1):
                others = set().union(*(g['inputs'] for j,g in enumerate(groups) if i != j))
                overlap = groups[i]['inputs'] & others
                self.assertEqual(entry['overlap']['inputs'], len(overlap))
                all_shared.update(overlap)
            self.assertEqual(actual['inputs'], len(all_shared))

    def test_failures_and_missing_evidence_cannot_be_dropped(self):
        self.policy['stream_limits_ns'] = dict(short=dict(max_gap=5_000_000))
        self.initial = pair(short_gap_ns=4_000_000)
        self.held = [pair(1, short_gap_ns=7_000_000), pair(2), pair(3, short_gap_ns=4_000_000),
                     pair(4, short_gap_ns=4_000_000)]
        self.held[2][0]['documents'][0]['pairs'][0]['candidate'][0]['events'].pop()
        result = self.run_series()
        self.assertEqual(result['state'], 'hold')
        self.assertEqual([w['state'] for w in result['windows']], ['hold', 'hold', 'invalid', 'manual_review'])
        self.assertEqual(result['windows'][0]['engines']['left']['state'], 'rollback_review')
        self.assertEqual(result['windows'][1]['topic'], 'stream_evidence')
        self.assertEqual(result['windows'][2]['reasons'], ['invalid_window'])
        self.assertEqual(result['manual_reviews'], 1)
        self.assertFalse(result['capacity'])
        self.assertFalse(result['arrival'])

    def test_unknown_membership_and_reused_reference(self):
        self.held[0][0]['documents'][0].pop('image_cache')
        report = self.run_series()
        self.assertIsNone(report['disjoint_reviews'])
        self.assertIsNone(report['windows'][0]['overlap'])
        self.assertIn('incomplete_sample_evidence', report['reasons'])
        self.held[0] = deepcopy(self.initial)
        report = self.run_series()
        self.assertEqual(report['shared_samples'], dict(inputs=36, images=20))
        self.assertEqual(report['windows'][0]['state'], 'hold')
        self.assertEqual(report['disjoint_reviews'], 1)

    def test_minimum_coverage_and_record_drift(self):
        frozen = freeze(self.initial, self.policy)
        report = self.run_series()
        for windows in (self.held[::-1], self.held[:1], [*self.held, pair(3)]):
            with self.assertRaisesRegex(ValueError, 'series drift'):
                series.verify(self.initial, windows, frozen, self.policy, report)
        with self.assertRaisesRegex(ValueError, 'series drift'):
            series.verify(self.initial, self.held, frozen, self.policy, dict(report, auto_promote=0))
        self.policy['min_holdout_windows'] = 3
        with self.assertRaisesRegex(ValueError, 'initial parity drift'):
            series.assess(self.initial, self.held, frozen, self.policy)
        self.assertEqual(self.run_series()['reasons'], ['insufficient_windows'])
        self.held.append(pair(3))
        self.assertEqual(self.run_series()['state'], 'manual_review')
        self.held = []
        self.assertEqual(self.run_series()['reasons'], ['insufficient_windows'])
        for value in (True, -1, 0, 1, 2.0, '2', None):
            policy = dict(self.policy, min_holdout_windows=value)
            self.assertEqual(pipeline.run(self.initial[0], policy)['review']['reasons'], ['invalid_policy'])

    def test_all_window_spread_cannot_be_replaced_by_pairwise_limits(self):
        self.policy['arrival_tolerance_ns'] = 100
        shift(self.held[0], -60)
        shift(self.held[1], 40)
        self.assertEqual(self.run_series()['state'], 'manual_review')
        shift(self.held[1], 20)
        report = self.run_series()
        self.assertEqual(report['disjoint_reviews'], 2)
        self.assertEqual(report['reasons'], ['series_arrival_mismatch:mixed'])
        self.assertEqual(report['arrival']['mixed']['max_spread_ns'], 120)
        self.assertEqual(report['suggestion']['topic'], 'arrival_schedule')

    def test_three_device_pools_with_only_pairwise_intersections(self):
        self.policy.update(require_device_ids=True, min_device_memory_mib=40960)
        for window, labels in zip([self.initial, *self.held], ('ab', 'bc', 'ac')):
            for side in (0,1):
                window[side] = scenarios.with_memory(window[side], (40960,40960))
            ids = [pipeline.fingerprint(label) for label in labels]
            for doc in window[1]['documents']:
                doc['nodes'][0].update(free_device_ids=ids, free_device_memory_mib=dict.fromkeys(ids, 40960))
        report = self.run_series()
        self.assertEqual(report['manual_reviews'], 2)
        self.assertEqual(report['reasons'], ['right:no_common_devices'])
        self.assertEqual(report['capacity']['left']['resource_upper_bound'], 2)
        self.assertEqual(report['capacity']['right']['resource_upper_bound'], 0)
        self.assertNotIn(ids[0], json.dumps(report))

    def test_fault_tolerance_uses_resources_common_to_all_windows(self):
        self.policy.update(target_replicas=3, tolerated_node_failures=1, min_device_memory_mib=40960)
        for window, sizes in zip([self.initial, *self.held], [(2,2,2), (2,1,2), (1,2,2)]):
            window[0] = scenarios.with_cluster(window[0], sizes)
            window[1] = scenarios.with_cluster(window[1], (2,2,2))
        report = self.run_series()
        self.assertEqual(report['disjoint_reviews'], 2)
        self.assertEqual(report['reasons'], ['left:insufficient_failover'])
        self.assertEqual(report['capacity']['left']['surviving_upper_bound'], 2)
        self.assertEqual(report['capacity']['right']['surviving_upper_bound'], 4)
