"""A/B and holdout scheduling controls. All timestamps are synthetic."""
from pathlib import Path
import unittest

from . import pipeline, rollout, scenarios
from .next_review import propose


def shift(window, arm, ns, index=2, round_id=1):
    wave = window['documents'][2]['pairs'][round_id][arm]
    for row in wave if index is None else [wave[index]]:
        row['start_ns'] += ns
        if 'events' in row:
            for event in row['events']:
                event[0] += ns
        else:
            row['first_ns'] += ns
            row['end_ns'] += ns


class ArrivalScheduleTest(unittest.TestCase):
    def setUp(self):
        self.policy = pipeline.read(Path(__file__).with_name('example_slo.json'))
        self.original = scenarios.fixture()
        self.held = scenarios.fixture(holdout=True)

    def plan(self):
        frozen = pipeline.run(self.original, self.policy)
        return rollout.plan(self.original, frozen, self.policy, self.held)

    def test_ba_short_delay_across_formats(self):
        for fmt in ('vllm', 'sglang', 'waves'):
            with self.subTest(fmt=fmt):
                data = scenarios.fixture(fmt)
                if fmt == 'waves':
                    data['documents'][2] = pipeline.normalize(data['documents'][2])
                shift(data, 'candidate', 1_000_000)
                receipt = pipeline.run(data, self.policy)
                review = receipt['review']
                self.assertEqual(review['state'], 'hold')
                self.assertIn('mixed:warning:arrival_mismatch', review['reasons'])
                score = review['scenarios']['mixed']
                self.assertEqual(score['state'], 'unmatched')
                self.assertEqual(score['input_unmatched'], 0)
                self.assertEqual(score['arrival'], dict(slots=12, max_spread_ns=1_000_000,
                                                       over_limit=1, tolerance_ns=0))
                self.assertEqual(propose(receipt)['topic'], 'arrival_schedule')

    def test_invariant_to_wall_clock_and_first_listed_slot(self):
        for window in (self.original, self.held):
            for arm in ('candidate', 'baseline'):
                # The wave's earliest request need not be the first listed.
                shift(window, arm, 3_000_000, index=0)
        shift(self.held, 'candidate', 100_000_000, index=None)
        self.assertEqual(self.plan()['state'], 'manual_review')
        shift(self.held, 'candidate', 1, index=1)
        self.assertEqual(self.plan()['arrival']['mixed']['over_limit'], 2)

    def test_frozen_tolerance_and_spread_across_windows(self):
        self.policy['arrival_tolerance_ns'] = 100
        shift(self.original, 'candidate', 50)
        shift(self.held, 'candidate', -50)
        self.assertEqual(self.plan()['state'], 'manual_review')
        shift(self.held, 'candidate', -1)
        result = self.plan()
        self.assertEqual(result['state'], 'hold')
        self.assertEqual(result['arrival']['mixed']['max_spread_ns'], 101)
        self.assertEqual(result['reasons'], ['arrival_mismatch:mixed'])
        self.assertEqual(result['suggestion']['topic'], 'arrival_schedule')
        self.assertFalse(result['eligible_nodes'])
        self.assertIsNone(result['rollback'])

    def test_schedule_change_is_not_service_regression(self):
        for arm in ('candidate','baseline'):
            shift(self.held, arm, 1_000_000, round_id=0)
        for event in self.held['documents'][2]['pairs'][0]['candidate'][2]['events'][1:]:
            event[0] += 170_000_000
        self.assertEqual(self.plan()['state'], 'hold')
        for arm in ('candidate','baseline'):
            shift(self.held, arm, -1_000_000, round_id=0)
        self.assertEqual(self.plan()['state'], 'rollback_review')

    def test_tolerance_cannot_be_retrofitted(self):
        ref = pipeline.run(self.original, self.policy)
        with self.assertRaises(ValueError):
            pipeline.verify(self.original, dict(self.policy, arrival_tolerance_ns=200), ref)
        for value in (-1, True, 1.5, '10', None):
            result = pipeline.run(self.original, dict(self.policy, arrival_tolerance_ns=value))
            self.assertEqual(result['review']['reasons'], ['invalid_policy'])
