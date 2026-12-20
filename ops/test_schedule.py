"""Pre-registered, input-only holdout schedules on both streaming formats."""
from copy import deepcopy
from itertools import product
import json
import unittest
from unittest.mock import patch

from . import pipeline, scenarios, schedule, series, summary
from .test_series import change_ids, freeze, pair


def policy():
    return dict(pipeline.read(summary.POLICY), stream_limits_ns=dict(short=dict(max_gap=5_000_000)))


def capture(index, gap_ms=4):
    return pair(index, short_gap_ns=gap_ms * 1_000_000)


class RegistrationTests(unittest.TestCase):
    def test_collect_no_responses_and_keep_only_fingerprints(self):
        base = policy()
        with patch.object(scenarios, 'stream', side_effect=AssertionError):
            plans = [scenarios.requests(i) for i in (1, 2)]
            original = deepcopy(plans)
            registered = schedule.register(base, iter(plans))
        self.assertEqual(plans, original)
        self.assertEqual(base, policy())
        self.assertEqual(registered, dict(base, holdout_schedule=list(map(pipeline.fingerprint, plans))))
        self.assertNotIn('image_sha256', json.dumps(registered))
        with self.assertRaisesRegex(ValueError, 'already registered'):
            schedule.register(registered, plans)

    def test_no_outputs_unknown_fields_or_ambiguous_input_plans(self):
        for change in ('output', 'raw', 'missing_image', 'image_on_text', 'bad_input', 'wrong_role',
                       'wrong_order', 'extra_wave', 'bad_scene', 'workload', 'empty', 'schema'):
            with self.subTest(change=change):
                item = scenarios.requests()
                scene = item['scenarios']['new']
                wave = scene['waves'][0]
                row = wave['requests'][0]
                if change == 'output':
                    row['output'] = 'a'*64
                elif change == 'raw':
                    item['events'] = []
                elif change == 'missing_image':
                    row.pop('image_sha256')
                elif change == 'image_on_text':
                    item['scenarios']['text']['waves'][0]['requests'][0]['image_sha256'] = 'f'*64
                elif change == 'bad_input':
                    row['input'] = 'G'*64
                elif change == 'wrong_role':
                    row.update(role='long')
                    row.pop('image_sha256')
                elif change == 'wrong_order':
                    wave['order'] = 'BA'
                elif change == 'extra_wave':
                    scene['waves'].append(wave)
                elif change == 'bad_scene':
                    item['scenarios']['other'] = scene
                elif change == 'workload':
                    del scene['workload']
                elif change == 'empty':
                    wave['requests'] = []
                else:
                    item['schema'] = 'ops-suite-v1'
                with self.assertRaises(ValueError):
                    schedule.register(policy(), [item, scenarios.requests(2)])

    def test_overlap_detected_before_capture(self):
        for field in ('input', 'image_sha256'):
            plans = [scenarios.requests(i) for i in (1, 2)]
            a, b = (p['scenarios']['new']['waves'][1]['requests'][0] for p in plans)
            b[field] = a[field].upper()
            with self.assertRaisesRegex(ValueError, 'reuse'):
                schedule.register(policy(), plans)
        with self.assertRaisesRegex(ValueError, 'invalid holdout schedule'):
            schedule.register(dict(policy(), min_holdout_windows=3), [scenarios.requests(i) for i in (1, 2)])

    def test_new_images_must_be_unique_but_replay_can_repeat(self):
        for scene in ('new', 'replay'):
            item = scenarios.requests(2)
            waves = item['scenarios'][scene]['waves']
            first, later = waves[0]['requests'][0], waves[-1]['requests'][1]
            self.assertNotEqual(first['input'], later['input'])
            later['image_sha256'] = first['image_sha256'].upper()
            plans = [scenarios.requests(1), item]
            if scene == 'new':
                with self.assertRaisesRegex(ValueError, 'repeated image'):
                    schedule.register(policy(), plans)
            else:
                registered = schedule.register(policy(), plans)
                later['image_sha256'] = later['image_sha256'].lower()
                self.assertEqual(registered['holdout_schedule'][1], pipeline.fingerprint(item))

    def test_invalid_policy_does_not_downgrade_to_unregistered(self):
        for value in (None, False, {}, [], 'a'*64, ['b'*64], ['a'*64]*2,
                      ['a'*64, 'b'*63], ['a'*64, 0], ['a'*64, 'B'*64]):
            config = dict(policy(), holdout_schedule=value)
            receipt = pipeline.run(capture(None)[0], config)
            self.assertEqual(receipt['review']['reasons'], ['invalid_policy'])
            with self.assertRaisesRegex(ValueError, 'invalid holdout schedule'):
                initial = capture(None)
                series.assess(initial, [], freeze(initial, config), config)

    def test_all_short_sequences_including_duplicates_extras_and_unknowns(self):
        expected = ['a', 'b', 'c']
        for length in range(5):
            for keys in product(['a', 'b', 'c', 'd', None], repeat=length):
                entries = [dict(index=i, requests_sha256=k) for i, k in enumerate(keys, 1)]
                audit = schedule.reconcile(expected, entries)
                self.assertEqual(audit['missing'], [i for i, k in enumerate(expected, 1) if k not in keys])
                self.assertEqual(not (audit['missing'] or audit['mismatched']), list(keys) == expected)


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.initial = capture(None)
        self.policy = schedule.register(policy(), (scenarios.requests(i) for i in range(1, 4)))
        self.frozen = freeze(self.initial, self.policy)
        self.held = [capture(i) for i in range(1, 4)]

    def assess(self, windows):
        result = series.assess(self.initial, iter(windows), self.frozen, self.policy)
        self.assertFalse(result['auto_promote'])
        return result

    def test_cannot_omit_failure_even_before_first_series_receipt(self):
        a, _, c = self.held
        hidden = self.assess([a, c])
        self.assertEqual(hidden['state'], 'hold')
        self.assertEqual(hidden['manual_reviews'], 2)
        self.assertEqual(hidden['suggestion']['topic'], 'series_schedule')
        self.assertEqual(hidden['schedule'], dict(planned=3, missing=[2], mismatched=[2]))
        self.assertEqual([w['planned_index'] for w in hidden['windows']], [1, 3])
        full = self.assess([a, capture(2, 7), c])
        self.assertEqual(full['schedule']['missing'], [])
        self.assertEqual(full['schedule']['mismatched'], [])
        self.assertEqual(full['reasons'], ['window_blocked'])
        self.assertEqual(full['windows'][1]['engines']['left']['state'], 'rollback_review')
        self.assertEqual(full['windows'][2]['state'], 'manual_review')
        self.assertEqual(full['windows'][1]['requests_sha256'], self.policy['holdout_schedule'][1])

    def test_empty_trailing_extra_reordered_and_replaced_windows(self):
        a, b, c = self.held
        extra = capture(4)
        for windows, missing, mismatched in (
                ([], [1, 2, 3], []), ([a, b], [3], []), ([a, b, c, extra], [], [4]),
                ([a, b, c, a], [], [4]), ([b, a, c], [], [1, 2]), ([a, extra, c], [2], [2])):
            result = self.assess(windows)
            self.assertEqual(result['state'], 'hold')
            self.assertEqual(result['schedule'], dict(planned=3, missing=missing, mismatched=mismatched))
            self.assertIn('schedule_mismatch', result['reasons'])
            self.assertEqual(result['arrival'], {})
            self.assertEqual(result['capacity'], {})

    def test_image_binding_and_slot_order_cannot_hide_behind_unchanged_sets(self):
        for change in ('images', 'slots', 'workload'):
            altered = deepcopy(self.held)
            for engine in altered[0]:
                if change == 'images':
                    rows = engine['documents'][0]['image_cache']
                    for a, b in (rows[:2], rows[2:4]):
                        a['image_sha256'], b['image_sha256'] = b['image_sha256'], a['image_sha256']
                elif change == 'slots':
                    for arm in ('baseline', 'candidate'):
                        a, b = engine['documents'][3]['pairs'][0][arm]
                        a['input'], b['input'] = b['input'], a['input']
                else:
                    engine['documents'][0]['service']['workload'] = 'altered'
            self.assertEqual(schedule.observe(altered[0])[0], schedule.observe(self.held[0])[0])
            report = self.assess(altered)
            self.assertEqual(report['manual_reviews'], 3)
            self.assertEqual(report['reasons'], ['schedule_mismatch'])
            self.assertEqual(report['schedule']['missing'], [1])

    def test_both_engines_and_arms_required_even_if_capture_is_invalid(self):
        for side, arm in product((0, 1), ('baseline', 'candidate')):
            altered = deepcopy(self.held)
            altered[1][side]['documents'][3]['pairs'][0][arm][1]['input'] = 'e'*64
            report = self.assess(altered)
            self.assertIsNone(report['windows'][1]['requests_sha256'])
            self.assertIn('schedule_mismatch', report['reasons'])
        self.held[1][1]['documents'][0]['pairs'][0]['candidate'][0]['events'].pop()
        report = self.assess(self.held)
        self.assertEqual(report['windows'][1]['state'], 'invalid')
        self.assertEqual(report['windows'][1]['planned_index'], 2)
        self.assertEqual(report['reasons'], ['invalid_window'])
        self.held[1][1]['documents'][0].pop('image_cache')
        report = self.assess(self.held)
        self.assertIn('schedule_mismatch', report['reasons'])
        self.assertIsNone(report['disjoint_reviews'])

    def test_missing_round_keeps_known_overlap_with_other_windows(self):
        bad = self.held[1][0]['documents'][3]['pairs'][0]
        del bad['round']
        bad['candidate'][0]['input'] = self.held[2][0]['documents'][3]['pairs'][0]['candidate'][0]['input']
        report = self.assess(self.held)
        self.assertEqual(report['windows'][2]['overlap']['inputs'], 1)
        self.assertIn('reused_inputs', report['reasons'])
        self.assertIn('schedule_mismatch', report['reasons'])
        self.assertEqual(report['schedule']['missing'], [2])

    def test_normalized_and_raw_inputs_case_ids_and_order(self):
        change_ids(self.held[1])
        for engine in self.held[1]:
            engine['documents'].reverse()
            for doc in engine['documents']:
                doc.get('image_cache', []).reverse()
                for record in doc.get('image_cache', []):
                    record['image_sha256'] = record['image_sha256'].upper()
                for wave in doc['pairs']:
                    for arm in ('baseline', 'candidate'):
                        for row in wave[arm]:
                            row['input'] = row['input'].upper()
            engine['documents'] = [pipeline.normalize(d) for d in engine['documents']]
        with patch.object(pipeline, 'normalize', wraps=pipeline.normalize) as normalize:
            result = self.assess(self.held)
            self.assertEqual(normalize.call_count, 32)
        self.assertEqual(result['state'], 'manual_review')
        self.assertEqual(result['schedule'], dict(planned=3, missing=[], mismatched=[]))
        self.assertNotIn(self.held[0][0]['documents'][0]['image_cache'][0]['image_sha256'], json.dumps(result))
        self.assertNotIn('renamed-', json.dumps(result))

    def test_verify_and_anchor_bind_the_schedule(self):
        receipt = self.assess(self.held)
        args = (self.initial, self.held, self.frozen, self.policy)
        self.assertEqual(receipt, series.verify(*args, json.loads(json.dumps(receipt))))
        receipt['windows'][0]['planned_index'] = 3
        with self.assertRaisesRegex(ValueError, 'series drift'):
            series.verify(*args, receipt)
        for config in (policy(), dict(self.policy, holdout_schedule=self.policy['holdout_schedule'][::-1])):
            with self.assertRaisesRegex(ValueError, 'initial parity drift'):
                series.assess(*args[:3], config)
        legacy = policy()
        result = series.assess(self.initial, self.held[:2], freeze(self.initial, legacy), legacy)
        self.assertEqual(result['state'], 'manual_review')
        self.assertNotIn('schedule', result)
        self.assertNotIn('requests_sha256', result['windows'][0])
