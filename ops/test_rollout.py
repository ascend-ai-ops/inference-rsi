from pathlib import Path
import unittest

from . import pipeline, rollout, scenarios


class RehearsalTests(unittest.TestCase):
    def setUp(self):
        self.policy = pipeline.read(Path(__file__).with_name('example_slo.json'))
        self.bundle = scenarios.fixture()
        self.frozen = pipeline.run(self.bundle, self.policy)
        self.later = scenarios.fixture(holdout=True)

    def rehearse(self):
        result = rollout.plan(self.bundle, self.frozen, self.policy, self.later)
        self.assertFalse(result['auto_promote'])
        return result

    def test_verified_proposal_and_independent_window(self):
        intent = rollout.plan(self.bundle, self.frozen, self.policy)
        self.assertEqual(intent['state'], 'await_holdout')
        self.assertEqual(intent['suggestion']['topic'], 'holdout')
        result = self.rehearse()
        self.assertEqual(result['state'], 'manual_review')
        self.assertEqual(result['eligible_nodes'], [dict(node='node-a', resource_upper_bound=1)])
        self.assertIsNone(result['suggestion'])

    def test_no_relabeling_or_policy_drift(self):
        self.later['source'] = 'recorded'
        with self.assertRaises(ValueError):
            self.rehearse()
        self.later['source'] = 'synthetic'
        self.policy['limits_ms']['short']['ttft'] += 5
        with self.assertRaises(ValueError):
            self.rehearse()

    def test_disjoint_inputs_including_cross_scene_and_case(self):
        # Changing IDs, scenario labels or digest casing cannot make an input independent.
        repeated = self.bundle['documents'][0]['pairs'][0]['baseline'][0]['input']
        for arm in ('baseline', 'candidate'):
            self.later['documents'][1]['pairs'][2][arm][1]['input'] = repeated.upper()
        self.assertEqual(self.rehearse()['reasons'], ['reused_input'])

    def test_role_mix_and_scope(self):
        for pair in self.later['documents'][2]['pairs']:
            for arm in ('baseline', 'candidate'):
                pair[arm][2]['role'] = 'long'
        self.assertIn('wave_profile_changed', self.rehearse()['reasons'])
        self.later['documents'].pop(2)
        result = self.rehearse()
        self.assertIn('scope_mismatch', result['reasons'])
        self.assertIsNone(result['rollback'])

    def test_node_change_and_revision_change(self):
        for doc in self.later['documents']:
            doc['nodes'][0]['node'] = 'other'
        self.assertEqual(self.rehearse()['reasons'], ['node_changed'])
        for doc in self.later['documents']:
            doc['service']['candidate'] = 'different'
        self.assertEqual(self.rehearse()['reasons'], ['scope_mismatch'])

    def test_freeze_failed_or_output_diverged(self):
        row = self.later['documents'][1]['pairs'][1]['candidate'][0]
        row['events'][1][1] = row['events'][1][1].replace('"ok"', '"different"')
        result = self.rehearse()
        self.assertEqual(result['state'], 'rollback_review')
        self.assertEqual(result['rollback'], 'original')
        self.assertEqual(result['suggestion']['topic'], 'output')
        failed = pipeline.run(self.later, self.policy)
        result = rollout.plan(self.later, failed, self.policy, self.bundle)
        self.assertEqual(result['state'], 'hold')
        self.assertIsNone(result['rollback'])
