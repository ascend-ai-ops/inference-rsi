"""Keep complete attempt histories separate from independent sample counts."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from . import attempts, pipeline, scenarios, schedule, series
from .test_schedule import capture, policy
from .test_series import change_ids, freeze, shift


def tracked():
    return schedule.register(policy(), [scenarios.requests(i) for i in (1, 2)], track_attempts=True)


class AttemptTests(unittest.TestCase):
    def setUp(self):
        self.policy = tracked()
        self.initial = capture(None)
        self.one, self.two = capture(1), capture(2)

    def journal(self, *captures):
        anchor = freeze(self.initial, self.policy)
        snapshot, pairs = None, []
        for index, evidence in captures:
            snapshot = attempts.record(anchor, self.policy, snapshot, begin=index)
            if isinstance(evidence, str):
                snapshot = attempts.record(anchor, self.policy, snapshot, failed=evidence)
            elif evidence is not None:
                snapshot = attempts.record(anchor, self.policy, snapshot, pair=evidence)
                pairs.append(evidence)
        return anchor, snapshot, pairs

    def audit(self, *captures):
        anchor, log, pairs = self.journal(*captures)
        receipt = series.assess(self.initial, iter(pairs), anchor, self.policy,
                                journal=log, checkpoint=log['checkpoint_sha256'])
        self.assertFalse(receipt['auto_promote'])
        self.assertNotIn('rollback', receipt)
        return receipt

    def test_registration_and_checkpoint_are_mandatory(self):
        anchor, log, pairs = self.journal((1, self.one), (2, self.two))
        for opts in ({}, dict(checkpoint=log['checkpoint_sha256']), dict(journal=log),
                     dict(journal=log, checkpoint='a'*64)):
            with self.assertRaises(ValueError):
                series.assess(self.initial, pairs, anchor, self.policy, **opts)
        base = dict(self.policy, track_attempts=False)
        with self.assertRaisesRegex(ValueError, 'initial parity drift'):
            series.assess(self.initial, pairs, anchor, base)
        with self.assertRaisesRegex(ValueError, 'not registered'):
            series.assess(self.initial, pairs, freeze(self.initial, base), base, journal=log)
        for bad in [dict(policy(), track_attempts=True), dict(self.policy, track_attempts=1)]:
            self.assertEqual(pipeline.run(self.initial[0], bad)['review']['reasons'], ['invalid_policy'])
        with self.assertRaisesRegex(ValueError, 'invalid attempt anchor'):
            attempts.record(anchor, dict(self.policy, name='changed'), begin=1)

    def test_only_a_pending_attempt_can_finish_and_previous_stays_frozen(self):
        anchor = freeze(self.initial, self.policy)
        opened = attempts.record(anchor, self.policy, begin=1)
        before = deepcopy(opened)
        closed = attempts.record(anchor, self.policy, opened, pair=self.one)
        self.assertEqual(opened, before)
        self.assertEqual(closed['events'][:1], opened['events'])
        self.assertNotEqual(closed['checkpoint_sha256'], opened['checkpoint_sha256'])
        for prev, change in ((None, dict(begin=2)), (None, dict(begin=True)), (None, dict(begin=0)),
                             (None, dict(pair=self.one)), (None, dict(failed='timeout')),
                             (opened, dict(begin=2)), (opened, dict(failed='unfiltered message')),
                             (opened, dict(pair=self.two, failed='timeout')), (opened, dict(pair=[])),
                             (closed, dict(begin=3)), (closed, dict(pair=self.one)), (closed, {})):
            with self.assertRaises(ValueError):
                attempts.record(anchor, self.policy, prev, **change)

    def test_terminal_checkpoint_detects_truncation_rewrite_and_other_anchor(self):
        anchor, log, pairs = self.journal((1, self.one), (2, self.two))
        later = attempts.record(anchor, self.policy, log, begin=1)
        later = attempts.record(anchor, self.policy, later, failed='timeout')
        with self.assertRaisesRegex(ValueError, 'checkpoint drift'):
            series.assess(self.initial, pairs, anchor, self.policy,
                          journal=log, checkpoint=later['checkpoint_sha256'])
        other = deepcopy(self.initial)
        change_ids(other)
        with self.assertRaisesRegex(ValueError, 'checkpoint drift'):
            series.assess(other, pairs, freeze(other, self.policy), self.policy,
                          journal=log, checkpoint=log['checkpoint_sha256'])
        for event in ({'begin': 2}, {'capture': 'arbitrary'}, {'begin': 1, 'raw': 'secret'}):
            corrupted = deepcopy(log)
            corrupted['events'][2] = event
            if event == {'begin': 2}:
                corrupted['events'][1]['pair_sha256'] = 'a'*64
            with self.assertRaises(ValueError):
                attempts.record(anchor, self.policy, corrupted, begin=1)

    def test_late_healthy_retry_is_not_an_independent_window(self):
        later = capture(1, 5)
        anchor, log, pairs = self.journal((1, self.one), (2, self.two), (1, later))
        args = (self.initial, pairs, anchor, self.policy)
        options = dict(journal=log, checkpoint=log['checkpoint_sha256'])
        with patch.object(pipeline, 'normalize', wraps=pipeline.normalize) as normalize:
            result = series.assess(*args, **options)
            self.assertEqual(normalize.call_count, 32)
        self.assertEqual(result['state'], 'manual_review')
        self.assertEqual((result['manual_reviews'], result['disjoint_reviews']), (2, 2))
        self.assertEqual(result['shared_samples'], {'inputs': 0, 'images': 0})
        self.assertEqual(result['attempts'], dict(total=3, retries=1, captured=3, failed=0, pending=0,
                                                 checkpoint_sha256=log['checkpoint_sha256']))
        first, last = result['windows'][0]['attempts']
        self.assertEqual([first['index'], last['index'], last['attempt']], [1, 3, 2])
        self.assertEqual(first['outputs_sha256'], last['outputs_sha256'])
        serialized = json.dumps([log, result])
        row = self.one[0]['documents'][0]['pairs'][0]['candidate'][0]
        for forbidden in ('start_ns', 'node-a', 'data:', row['input'], row['id'], '910B2'):
            self.assertNotIn(forbidden, serialized)
        self.assertEqual(result, series.verify(*args, json.loads(json.dumps(result)), **options))
        result['windows'][0]['attempts'].pop(0)
        with self.assertRaisesRegex(ValueError, 'series drift'):
            series.verify(*args, result, **options)
        missing = self.audit((1, self.one), (1, later))
        self.assertEqual(missing['disjoint_reviews'], 1)
        self.assertIn('insufficient_windows', missing['reasons'])

    def test_cannot_select_or_recombine_successful_sides(self):
        failed = capture(1, 7)
        a, b = [failed[0], self.one[1]], [self.one[0], failed[1]]
        anchor, log, pairs = self.journal((1, a), (1, b), (2, self.two))
        options = dict(journal=log, checkpoint=log['checkpoint_sha256'])
        for case in (pairs[1:], pairs[:-1], [b, a, self.two], [self.one, failed, self.two],
                     [*pairs, self.two], [a[::-1], b, self.two]):
            with self.assertRaisesRegex(ValueError, 'capture'):
                series.assess(self.initial, case, anchor, self.policy, **options)
        result = series.assess(self.initial, pairs, anchor, self.policy, **options)
        self.assertEqual(result['state'], 'hold')
        first, second = result['windows'][0]['attempts']
        self.assertEqual(first['engines']['left']['state'], 'rollback_review')
        self.assertEqual(second['engines']['right']['state'], 'rollback_review')

    def test_failure_remains_before_or_after_success(self):
        failed = capture(1, 7)
        for a, b in ((failed, self.one), (self.one, failed)):
            result = self.audit((1, a), (1, b), (2, self.two))
            self.assertEqual(result['state'], 'hold')
            self.assertEqual(result['windows'][0]['reasons'], ['attempt_blocked'])
            self.assertEqual(result['suggestion']['topic'], 'attempt_history')
            self.assertEqual(result['disjoint_reviews'], 1)
            self.assertEqual(result['capacity'], {})

    def test_timeout_open_or_malformed_is_preserved(self):
        result = self.audit((1, 'timeout'), (1, self.one), (2, self.two), (2, None))
        self.assertEqual(result['attempts']['failed'], 1)
        self.assertEqual(result['attempts']['pending'], 1)
        self.assertEqual(result['windows'][0]['attempts'][0]['failure'], 'timeout')
        self.assertIn('invalid_window', result['reasons'])
        self.assertIsNone(result['disjoint_reviews'])
        empty = self.audit((1, 'transport'), (2, None))
        self.assertEqual(empty['state'], 'hold')
        self.assertEqual(empty['schedule']['missing'], [1, 2])
        bad = deepcopy(self.one)
        bad[0]['documents'][0]['pairs'][0]['candidate'][0]['events'].pop()
        report = self.audit((1, bad), (1, self.one), (2, self.two))
        self.assertEqual(report['windows'][0]['reasons'], ['invalid_attempt'])
        self.assertEqual(report['windows'][0]['attempts'][0]['state'], 'invalid')
        self.assertEqual(report['windows'][1]['state'], 'manual_review')

    def test_wrong_retry_cannot_hide_behind_first_request_identity(self):
        result = self.audit((1, self.one), (2, self.two), (1, capture(2, 5)))
        self.assertIn('schedule_mismatch', result['reasons'])
        self.assertEqual(result['windows'][0]['reasons'], ['attempt_input_drift'])
        self.assertEqual(result['shared_samples'], {'inputs': 36, 'images': 20})
        self.assertEqual(result['disjoint_reviews'], 0)

    def test_timeout_does_not_erase_known_overlap(self):
        for a, b in (('timeout', self.two), (self.two, 'timeout')):
            result = self.audit((1, self.one), (2, a), (2, b), (2, capture(1, 5)))
            self.assertEqual(result['shared_samples'], dict(inputs=36, images=20))
            self.assertFalse(result['windows'][1]['sample_evidence_complete'])
            self.assertEqual(result['windows'][0]['overlap']['images'], 20)
            self.assertIsNone(result['disjoint_reviews'])

    def test_shifted_clocks_do_not_turn_a_replayed_capture_into_a_retry(self):
        again = deepcopy(self.one)
        for engine in again:
            for i, doc in enumerate(engine['documents'], 1):
                delta = i * 1_000_000_000_000
                for wave in doc['pairs']:
                    for arm in ('baseline', 'candidate'):
                        for row in wave[arm]:
                            row['start_ns'] += delta
                            for event in row['events']:
                                event[0] += delta
        result = self.audit((1, self.one), (2, self.two), (1, again))
        self.assertEqual(result['state'], 'hold')
        window = result['windows'][0]
        self.assertEqual(window['reasons'], ['reused_capture'])
        self.assertEqual(window['attempts'][1]['reused_engines'], ['left', 'right'])

    def test_reused_engine_despite_changed_ids_or_layout(self):
        again = capture(1, 5)
        again[0] = deepcopy(self.one[0])
        change_ids(again)
        again[0]['documents'].reverse()
        result = self.audit((1, self.one), (1, again), (2, self.two))
        self.assertEqual(result['state'], 'hold')
        window = result['windows'][0]
        self.assertEqual(window['reasons'], ['reused_capture'])
        self.assertEqual(window['attempts'][1]['reused_engines'], ['left'])

    def test_same_position_output_can_drift_across_two_matched_pairs(self):
        again = capture(1, 5)
        for engine in again:
            for arm in ('baseline', 'candidate'):
                row = engine['documents'][3]['pairs'][1][arm][0]
                for event in row['events']:
                    event[1] = event[1].replace('"ok"', '"no"')
        result = self.audit((1, self.one), (1, again), (2, self.two))
        window = result['windows'][0]
        self.assertTrue(all(a['state'] == 'manual_review' for a in window['attempts']))
        self.assertEqual(window['reasons'], ['attempt_output_drift'])
        self.assertEqual(result['state'], 'hold')

    def test_global_spread_includes_both_retries(self):
        self.policy['arrival_tolerance_ns'] = 100
        left, right = capture(1), capture(1, 5)
        shift(left, -60)
        shift(right, 60)
        result = self.audit((1, left), (2, self.two), (1, right))
        self.assertEqual(result['reasons'], ['series_arrival_mismatch:mixed'])
        self.assertEqual(result['arrival']['mixed']['max_spread_ns'], 120)
        self.assertEqual(result['disjoint_reviews'], 2)

    def test_device_intersection_includes_late_retry(self):
        self.policy.update(require_device_ids=True, min_device_memory_mib=40960)
        later = capture(1, 5)
        for window, labels in zip([self.initial, self.one, self.two, later], ('ab', 'bc', 'ab', 'ac')):
            for side in (0, 1):
                window[side] = scenarios.with_memory(window[side], (40960, 40960))
            keys = [pipeline.fingerprint(label) for label in labels]
            for doc in window[1]['documents']:
                doc['nodes'][0].update(free_device_ids=keys, free_device_memory_mib=dict.fromkeys(keys, 40960))
        result = self.audit((1, self.one), (2, self.two), (1, later))
        self.assertEqual(result['reasons'], ['right:no_common_devices'])
        self.assertEqual(result['capacity']['right']['resource_upper_bound'], 0)
        self.assertNotIn(keys[0], json.dumps(result))
