"""Replay one-engine evidence without completing a missing pair."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from . import attempts, pipeline, rollout, scenarios, series
from .test_attempts import tracked
from .test_schedule import capture
from .test_series import freeze


class PartialTests(unittest.TestCase):
    def setUp(self):
        self.policy = tracked()
        self.initial = capture(None)
        self.anchor = freeze(self.initial, self.policy)
        self.failed = capture(1, 7)
        self.one, self.two = capture(1), capture(2)

    def history(self, *steps):
        journal = None
        pairs, partials = [], []
        for index, (window, side, bundle) in enumerate(steps, 1):
            journal = attempts.record(self.anchor, self.policy, journal, begin=window)
            if side is None:
                journal = attempts.record(self.anchor, self.policy, journal, pair=bundle)
                pairs.append(bundle)
            else:
                journal = attempts.record(self.anchor, self.policy, journal,
                                          completed=(side, bundle), failed='timeout')
                partials.append((index, bundle))
        args = (self.initial, pairs, self.anchor, self.policy)
        options = dict(journal=journal, checkpoint=journal['checkpoint_sha256'], partials=partials)
        return args, options

    def audit(self, *steps):
        args, options = self.history(*steps)
        result = series.assess(*args, **options)
        self.assertEqual(result['state'], 'hold')
        self.assertFalse(result['auto_promote'])
        self.assertNotIn('rollback', result)
        self.assertFalse(result['arrival'])
        self.assertFalse(result['capacity'])
        return result

    def test_either_side_matches_standalone_and_preserves_stream_alarm(self):
        for side, other, index in [('left', 'right', 0), ('right', 'left', 1)]:
            source = self.failed[index]
            result = self.audit((1, side, source), (1, None, self.one), (2, None, self.two))
            self.assertIsNone(result['disjoint_reviews'])
            self.assertEqual(result['manual_reviews'], 1)
            self.assertEqual(result['suggestion']['topic'], 'partial_capture')
            self.assertEqual(result['attempts']['partial'], 1)
            self.assertEqual(result['attempts']['captured'], 2)
            first, retry = result['windows'][0]['attempts']
            self.assertEqual(retry['state'], 'manual_review')
            self.assertEqual((first['status'], first['completed'], first['missing'], first['failure']),
                             ('partial', side, other, 'timeout'))
            self.assertEqual(first['bundle_sha256'], pipeline.fingerprint(source))
            self.assertEqual(first['requests_sha256'], self.policy['holdout_schedule'][0])
            self.assertEqual(set(first['engines']), {side})
            review = first['engines'][side]
            self.assertEqual(review['state'], 'rollback_review')
            initial = self.initial[index]
            local = rollout.plan(initial, pipeline.run(initial, self.policy), self.policy, source)
            self.assertEqual(review['plan_sha256'], pipeline.fingerprint(local))
            self.assertEqual(review['reasons'], local['reasons'])
            gap = review['holdout_stream']['mixed']['short']['candidate']['max_gap']
            self.assertEqual((gap['limit_ns'], gap['max_ns'], gap['over_limit']), (5_000_000, 7_000_000, 1))

    def test_two_complementary_successes_never_make_a_pair(self):
        result = self.audit((1, 'right', self.one[1]), (2, None, self.two), (1, 'left', self.one[0]))
        first = result['windows'][0]
        self.assertEqual(first['state'], 'invalid')
        self.assertFalse(first['sample_evidence_complete'])
        self.assertEqual(first['reasons'], ['incomplete_attempt'])
        self.assertEqual(result['schedule']['missing'], [1])
        self.assertIsNone(result['disjoint_reviews'])
        self.assertEqual(result['attempts']['partial'], 2)
        self.assertEqual(result['manual_reviews'], 1)
        self.assertEqual([e['index'] for e in first['attempts']], [1, 3])
        for item in first['attempts']:
            self.assertEqual(item['state'], 'hold')
            self.assertNotIn('pair_sha256', item)
            self.assertEqual(item['engines'][item['completed']]['state'], 'manual_review')

    def test_off_plan_wrong_engine_and_wrong_source_cannot_trigger_rollback(self):
        other = capture(2, 7)
        changed = deepcopy(self.failed[0])
        changed['documents'][1]['service']['engine'] = 'different'
        slots = deepcopy(self.failed[0])
        for arm in ('candidate', 'baseline'):
            a, b = slots['documents'][3]['pairs'][0][arm]
            a['input'], b['input'] = b['input'], a['input']
        images = deepcopy(self.failed[0])
        images['documents'][0].pop('image_cache')
        for data, reason in ((other[0], 'partial_schedule_mismatch'), (slots, 'partial_schedule_mismatch'),
                             (changed, 'partial_engine_mismatch'), (self.failed[1], 'partial_engine_mismatch'),
                             (images, 'partial_missing_inputs'),
                             (dict(self.failed[0], source='recorded'), 'source_mismatch')):
            report = self.audit((1, 'left', data), (2, None, self.two))
            item = report['windows'][0]['attempts'][0]
            self.assertEqual(item['reasons'], [reason])
            self.assertEqual(item['engines'], {})
            self.assertNotIn('rollback_review', json.dumps(report))
            if data is other[0]:
                self.assertEqual(report['shared_samples'], dict(inputs=36, images=20))
                self.assertEqual(report['windows'][1]['overlap'], report['shared_samples'])

    def test_missing_changed_reordered_extra_and_fabricated_evidence(self):
        a, b = self.failed
        args, opts = self.history((1, 'left', a), (2, None, self.two), (1, 'right', b))
        for partials in ([], [(1, a)], [(True, a), (3, b)], [(1, a), (2, b)],
                         [(1, b), (3, a)], [(3, b), (1, a)], [(1, a), (3, b), (4, a)],
                         [(1, self.one[0]), (3, b)], [(1, a), (3, b), None]):
            with self.assertRaisesRegex(ValueError, 'partial capture'):
                series.assess(*args, **dict(opts, partials=iter(partials)))
        with self.assertRaisesRegex(ValueError, 'capture'):
            series.assess(self.initial, [self.failed, self.two], self.anchor, self.policy, **opts)
        with self.assertRaisesRegex(ValueError, 'not registered'):
            base = dict(self.policy, track_attempts=False)
            series.assess(self.initial, [self.one, self.two], freeze(self.initial, base), base, partials=[(1, a)])

    def test_checkpoint_and_verification_bind_content_side_failure_and_receipt(self):
        args, opts = self.history((1, 'left', self.failed[0]))
        original = deepcopy(opts['journal'])
        updated = attempts.record(self.anchor, self.policy, opts['journal'], begin=2)
        updated['events'][1]['partial']['failure'] = 'transport'
        self.assertEqual(original, opts['journal'])
        for key, value in [('completed', 'right'), ('failure', 'cancelled'), ('bundle_sha256', 'a'*64)]:
            forged = deepcopy(original)
            forged['events'][1]['partial'][key] = value
            with self.assertRaisesRegex(ValueError, 'checkpoint drift'):
                series.assess(*args, **dict(opts, journal=forged))
        receipt = series.assess(*args, **opts)
        self.assertEqual(series.verify(*args, json.loads(json.dumps(receipt)), **opts), receipt)
        receipt['windows'][0]['attempts'][0]['engines'].clear()
        with self.assertRaisesRegex(ValueError, 'series drift'):
            series.verify(*args, receipt, **opts)

    def test_invalid_events_and_no_private_data(self):
        opened = attempts.record(self.anchor, self.policy, begin=1)
        for kwargs in [dict(completed=('left', self.one[0])), dict(begin=1, completed=('left', {})),
                       dict(pair=self.one, completed=('left', {})), dict(failed='timeout', completed=[]),
                       dict(failed='timeout', completed=('left', None)), dict(failed='oops', completed=('left', {})),
                       dict(failed='timeout', completed=('unknown-engine', self.one[0]))]:
            with self.assertRaises(ValueError):
                attempts.record(self.anchor, self.policy, opened, **kwargs)
        args, opts = self.history((1, 'right', self.failed[1]))
        report = series.assess(*args, **opts)
        output = json.dumps([opts['journal'], report])
        doc = self.failed[1]['documents'][0]
        for name in ('node-a', 'eligible_nodes', 'data:', 'start_ns', 'original', 'proposal', '910B2',
                     doc['image_cache'][0]['image_sha256'], doc['pairs'][0]['candidate'][0]['id'],
                     doc['pairs'][0]['candidate'][0]['input']):
            self.assertNotIn(name, output)
        for change in ({'raw': 'secret'}, {'bundle_sha256': 'bad'}, {'missing': 'left'}):
            events = deepcopy(opts['journal']['events'])
            events[1]['partial'].update(change)
            with self.assertRaises(ValueError):
                attempts._parse(events, 2)

    def test_case_only_changes_do_not_create_local_rollback(self):
        bundle = self.one[0]
        bundle['documents'] = list(map(pipeline.normalize, bundle['documents']))
        row = bundle['documents'][3]['pairs'][0]['candidate'][0]
        row['input'], row['output'] = row['input'].upper(), row['output'].upper()
        result = self.audit((1, 'left', bundle))
        item = result['windows'][0]['attempts'][0]
        self.assertEqual(item['engines']['left']['state'], 'manual_review')
        digit = '0' if row['output'][0] != '0' else '1'
        row['output'] = digit + row['output'][1:]
        result = self.audit((1, 'left', bundle))
        plan = result['windows'][0]['attempts'][0]['engines']['left']
        self.assertEqual(plan['state'], 'rollback_review')
        self.assertIn('text:output_mismatch', plan['reasons'])

    def test_normalized_malformed_or_nonmatching_version(self):
        bundle = deepcopy(self.failed[1])
        bundle['documents'] = list(map(pipeline.normalize, bundle['documents']))
        report = self.audit((1, 'right', bundle))
        self.assertEqual(report['windows'][0]['attempts'][0]['engines']['right']['state'], 'rollback_review')
        for doc in bundle['documents']:
            doc['service']['environment'] = 'other'
        report = self.audit((1, 'right', bundle))
        self.assertEqual(report['windows'][0]['attempts'][0]['engines']['right']['state'], 'hold')
        bundle['documents'][3]['pairs'][0]['candidate'][0]['output'] = 'not a digest'
        report = self.audit((1, 'right', bundle))
        self.assertEqual(report['windows'][0]['attempts'][0]['reasons'], ['partial_invalid_digest'])

    def test_truncation_in_partial_preserves_membership_but_not_alarm(self):
        broken = self.failed[1]
        broken['documents'][0]['pairs'][0]['baseline'][0]['events'].pop()
        report = self.audit((1, 'right', broken), (1, None, self.one))
        event = report['windows'][0]['attempts'][0]
        self.assertEqual(event['state'], 'invalid')
        self.assertEqual(event['engines'], {})
        self.assertEqual(event['reasons'], ['invalid_partial_capture'])
        self.assertIsNone(report['disjoint_reviews'])

    def test_truncated_peer_in_full_capture_does_not_erase_valid_alarm(self):
        for side, broken in (('left', 1), ('right', 0)):
            pair = deepcopy(self.failed)
            pair[broken]['documents'][-1]['pairs'][0]['candidate'][0]['events'].pop()
            args, options = self.history((1, None, pair), (2, None, self.two))
            with patch.object(pipeline, 'normalize', wraps=pipeline.normalize) as normalize:
                report = series.assess(*args, **options)
                self.assertEqual(normalize.call_count, 24)
            item = report['windows'][0]['attempts'][0]
            self.assertEqual(item['state'], 'invalid')
            self.assertEqual(set(item['engines']), {side})
            self.assertEqual(item['engines'][side]['state'], 'rollback_review')
            self.assertEqual(report['state'], 'hold')

    def test_unusable_peer_never_masks_valid_side_or_fabricates_alarm(self):
        malformed = deepcopy(self.one[1])
        malformed['documents'] = list(map(pipeline.normalize, malformed['documents']))
        malformed['documents'][3]['pairs'][0]['candidate'][0]['output'] = 'bad'
        for peer in (None, {}, malformed, dict(self.failed[1], source='recorded')):
            result = self.audit((1, None, [self.failed[0], peer]), (2, None, self.two))
            event = result['windows'][0]['attempts'][0]
            self.assertEqual(set(event['engines']), {'left'})
            self.assertEqual(event['engines']['left']['state'], 'rollback_review')
            self.assertNotIn('right:rollback_review', event['reasons'])

    def test_full_pair_in_wrong_window_does_not_recommend_rollback(self):
        other = capture(2, 7)
        for steps in [((1, None, other),), ((1, None, self.one), (2, None, self.failed))]:
            report = self.audit(*steps)
            self.assertIn('schedule_mismatch', report['reasons'])
            self.assertNotIn('rollback_review', json.dumps(report))
        report = self.audit((1, None, [self.failed[0], other[1]]))
        engines = report['windows'][0]['attempts'][0]['engines']
        self.assertEqual(engines['left']['state'], 'rollback_review')
        self.assertEqual(engines['right']['reasons'], ['schedule_mismatch'])
