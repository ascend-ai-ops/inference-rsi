"""Synthetic client timing, including unobservable gaps and independent holdouts."""
from copy import deepcopy
from itertools import product
import json
import unittest

from . import adapters, contract, parity, pipeline, rehearsal, rollout, scenarios, stream_timing, summary
from .next_review import propose


def short(bundle, arm='candidate'):
    return bundle['documents'][2]['pairs'][1][arm][2]


def chunks(offsets, duration=10):
    row = dict(id='synthetic', role='short', input='a'*64, start_ns=0)
    events = []
    for i, offset in enumerate(offsets):
        choice = dict(text='x', finish_reason='stop' if i == len(offsets)-1 else None)
        events.append([100+offset, 'data: '+json.dumps(dict(choices=[choice]))])
    events += [[100+duration, 'data: {"choices":[],"usage":{"completion_tokens":2}}'],
               [100+duration, 'data: [DONE]']]
    return adapters.request(row, iter(events))


class StreamTimingTests(unittest.TestCase):
    def setUp(self):
        self.legacy = pipeline.read(summary.POLICY)
        self.policy = dict(self.legacy, stream_limits_ns=dict(short=dict(max_gap=5_000_000, done_tail=8_000_000)))
        self.data = scenarios.fixture(short_gap_ns=4_000_000)

    def rehearse(self, held):
        return rollout.plan(self.data, pipeline.run(self.data, self.policy), self.policy, held)

    def test_opposite_gaps_same_totals_and_output(self):
        for engine in ('vllm', 'sglang'):
            slow = scenarios.fixture(engine, short_gap_ns=7_000_000)
            late = scenarios.fixture(engine, short_gap_ns=1_000_000)
            a, b = [pipeline.normalize(d['documents'][2]) for d in (slow, late)]
            x, y = [d['pairs'][1]['candidate'][2] for d in (a, b)]
            self.assertEqual(x.pop('stream_timing'), dict(text_chunks=2, max_gap_ns=7_000_000, done_tail_ns=3_000_000))
            self.assertEqual(y.pop('stream_timing'), dict(text_chunks=2, max_gap_ns=1_000_000, done_tail_ns=9_000_000))
            self.assertEqual(a, b)
            before, after = [pipeline.run(d, self.legacy)['review'] for d in (slow, late)]
            self.assertEqual(before, after)
            self.assertEqual(after['state'], 'manual_review')
            for bundle, metric in ((slow, 'max_gap'), (late, 'done_tail')):
                receipt = pipeline.run(bundle, self.policy)
                review = receipt['review']
                self.assertEqual(review['state'], 'hold')
                self.assertIn('mixed:warning:stream_slo:short:' + metric, review['reasons'])
                self.assertIn('mixed:slo:short:3/4', review['reasons'])
                role = review['scenarios']['mixed']['candidate']['roles']['short']
                self.assertEqual(role['stream'][metric]['over_limit'], 1)
                self.assertEqual(role['mean_ms'], before['scenarios']['mixed']['candidate']['roles']['short']['mean_ms'])
                self.assertEqual(propose(receipt)['topic'], 'stream_slo')

    def test_threshold_inclusive_and_per_device_goodput(self):
        for gap, passed in ((5_000_000, 12), (5_000_001, 11), (2_000_000, 12), (1_999_999, 11)):
            data = scenarios.fixture(short_gap_ns=gap)
            score = contract.evaluate(pipeline.normalize(data['documents'][2]), self.policy)
            alt = score['candidate']
            self.assertEqual(alt['passed'], passed)
            self.assertEqual(alt['per_device_slo_requests_s'], passed / alt['seconds'])
            self.assertEqual(alt['output_tokens_s'], 24 / alt['seconds'])
            self.assertNotIn('stream', alt['roles']['long'])
            self.assertEqual(alt['roles']['short']['stream']['text_chunks'], 8)

    def test_single_chunk_is_unknown_but_tail_is_observable(self):
        single = scenarios.fixture()
        review = pipeline.run(single, self.policy)
        self.assertEqual(review['review']['reasons'], ['stream_evidence:mixed'])
        self.assertEqual(propose(review)['topic'], 'stream_evidence')
        result = self.rehearse(single)
        self.assertEqual(result['state'], 'hold')
        self.assertIsNone(result['rollback'])
        self.assertEqual(result['suggestion']['topic'], 'stream_evidence')
        policy = dict(self.legacy, stream_limits_ns=dict(short=dict(done_tail=10_000_000)))
        report = pipeline.run(single, policy)['review']
        self.assertEqual(report['state'], 'manual_review')
        details = report['scenarios']['mixed']['candidate']['roles']['short']['stream']
        self.assertEqual(details['single_chunk_requests'], 4)
        self.assertEqual(details['max_gap']['observed'], 0)
        self.assertIsNone(details['max_gap']['p95_ns'])
        self.assertEqual(details['done_tail']['max_ns'], 10_000_000)

    def test_coincident_chunks_and_final_text_do_not_count_usage_or_empty_deltas(self):
        row = chunks([0, 0])
        self.assertEqual(row['stream_timing'], dict(text_chunks=2, max_gap_ns=0, done_tail_ns=10))
        self.assertEqual(stream_timing.observation(row, {'max_gap': 0})['max_gap_ns'], 0)
        self.assertEqual(chunks([0, 3, 10])['stream_timing'],
                         dict(text_chunks=3, max_gap_ns=7, done_tail_ns=0))
        source = short(self.data)
        source['stream_timing'] = dict(text_chunks=999, max_gap_ns=0, done_tail_ns=0)
        blank = deepcopy(source['events'][1])
        blank[0] += 2_000_000
        blank[1] = blank[1].replace('"o"', '""')
        source['events'].insert(2, blank)
        normalized = pipeline.normalize(self.data['documents'][2])
        actual = normalized['pairs'][1]['candidate'][2]
        self.assertEqual(actual['stream_timing'], dict(text_chunks=2, max_gap_ns=4_000_000, done_tail_ns=6_000_000))

    def test_one_pass_matches_gap_sequences_and_excludes_impossible_summaries(self):
        for count in range(1, 6):
            feasible = set()
            for gaps in product(range(6), repeat=count-1):
                if sum(gaps) > 5:
                    continue
                offsets = [0]
                for gap in gaps:
                    offsets.append(offsets[-1]+gap)
                row = chunks(offsets, 5)
                expected = (max(gaps, default=None), 5-sum(gaps))
                feasible.add(expected)
                observation = stream_timing.observation(row, {})
                self.assertEqual((observation['max_gap_ns'], observation['done_tail_ns']), expected)
                self.assertEqual(row['tokens'], 2)
            for gap, tail in product((None, *range(6)), range(6)):
                row['stream_timing'] = dict(text_chunks=count, max_gap_ns=gap, done_tail_ns=tail)
                if (gap, tail) in feasible:
                    stream_timing.observation(row, {})
                else:
                    with self.assertRaises(ValueError):
                        stream_timing.observation(row, {})

    def test_policy_and_malformed_clock_fields(self):
        for value in (None, {}, [], dict(unknown=dict(max_gap=1)), dict(short={}),
                      dict(short=dict(tail=1)), dict(short=dict(max_gap=True)),
                      dict(short=dict(max_gap=-1)), dict(short=dict(done_tail=2.5))):
            report = pipeline.run(self.data, dict(self.legacy, stream_limits_ns=value))
            self.assertEqual(report['review']['reasons'], ['invalid_policy'])
        for change in (dict(text_chunks=0), dict(text_chunks=True), dict(max_gap_ns=False),
                       dict(done_tail_ns=2.0), dict(done_tail_ns=-1), dict(raw='private')):
            row = chunks([0, 0])
            row['stream_timing'].update(change)
            with self.assertRaises(ValueError) as raised:
                stream_timing.observation(row, {})
            self.assertNotIn('private', str(raised.exception))

    def test_missing_timing_or_metadata_never_triggers_rollback(self):
        for missing in ('timing', 'stream_timing'):
            later = scenarios.fixture(holdout=True, short_gap_ns=7_000_000)
            doc = later['documents'][2] = pipeline.normalize(later['documents'][2])
            if missing == 'timing':
                doc['timing'] = 'last_token'
            else:
                short(later, 'baseline').pop('stream_timing')
            plan = self.rehearse(later)
            self.assertEqual(plan['state'], 'hold')
            self.assertEqual(plan['suggestion']['topic'], 'stream_evidence')
            self.assertIsNone(plan['rollback'])

    def test_shared_pause_does_not_trigger_version_attribution(self):
        held = scenarios.fixture(holdout=True, short_gap_ns=7_000_000)
        self.assertEqual(self.rehearse(held)['state'], 'rollback_review')
        short(held, 'baseline')['events'][2][0] += 3_000_000
        result = self.rehearse(held)
        self.assertEqual(result['state'], 'hold')
        self.assertIsNone(result['rollback'])
        self.assertIn('mixed:warning:stream_control:short:max_gap', result['reasons'])
        self.assertEqual(result['suggestion']['topic'], 'stream_control')
        first = short(held)['events'][1]
        first[1] = first[1].replace('"o"', '"x"')
        result = self.rehearse(held)
        self.assertIn('mixed:output_mismatch', result['reasons'])
        self.assertEqual(result['state'], 'hold')
        self.assertIsNone(result['rollback'])

    def test_frozen_stream_policy_and_cross_engine_rehearsal(self):
        first = [self.data, scenarios.fixture('sglang', short_gap_ns=4_000_000)]
        later = [scenarios.fixture(holdout=True, short_gap_ns=7_000_000),
                 scenarios.fixture('sglang', True, short_gap_ns=4_000_000)]
        a, b = [pipeline.run(t, self.policy) for t in first]
        matched = parity.compare(first[0], a, first[1], b, self.policy)
        result = rehearsal.rehearse(first, later, matched, self.policy)
        self.assertEqual(result['state'], 'hold')
        self.assertEqual(result['engines']['left']['state'], 'rollback_review')
        self.assertEqual(result['engines']['right']['state'], 'manual_review')
        self.assertEqual(result['suggestion']['topic'], 'stream_slo')
        left = result['engines']['left']['holdout_stream']['mixed']['short']
        self.assertEqual(left['baseline']['max_gap']['max_ns'], 4_000_000)
        self.assertEqual(left['candidate']['max_gap']['max_ns'], 7_000_000)
        self.assertEqual(left['candidate']['done_tail']['max_ns'], 6_000_000)
        self.assertEqual(left['candidate']['max_gap']['over_limit'], 1)
        with self.assertRaisesRegex(ValueError, 'drift'):
            rehearsal.rehearse(first, later, matched, self.legacy)
        a['review']['scenarios']['mixed']['candidate']['roles']['short']['stream']['max_gap']['max_ns'] += 1
        with self.assertRaisesRegex(ValueError, 'drift'):
            pipeline.verify(self.data, self.policy, a)
        for text in ('start_ns', 'first_ns', 'data:', short(later[0])['input'], short(later[0])['id']):
            self.assertNotIn(text, json.dumps(result))
