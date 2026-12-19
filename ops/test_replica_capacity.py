"""Synthetic checks for static whole-node losses, including independent windows."""
import itertools
import json
import unittest

from . import pipeline, placement, rollout, scenarios, summary
from .next_review import propose


class ReplicaCapacityTests(unittest.TestCase):
    def setUp(self):
        self.policy = dict(pipeline.read(summary.POLICY), require_numa=True, require_device_ids=True,
                           min_device_memory_mib=40960, target_replicas=3, tolerated_node_failures=1)
        self.data = scenarios.with_cluster(scenarios.fixture())
        self.held = scenarios.with_cluster(scenarios.fixture(holdout=True))

    def rehearse(self):
        return rollout.plan(self.data, pipeline.run(self.data, self.policy), self.policy, self.held)

    def test_compare_every_lost_subset(self):
        # Independent oracle. Enumerate simultaneous losses, including all nodes.
        for sizes in itertools.product(range(4), repeat=3):
            nodes = [dict(resource_upper_bound=n) for n in sizes]
            for k in range(5):
                worst = min(sum(n for i, n in enumerate(sizes) if i not in lost)
                            for lost in itertools.combinations(range(3), min(k, 3)))
                for target in range(1, 6):
                    policy = dict(target_replicas=target, tolerated_node_failures=k)
                    result = placement.replica_capacity(nodes, policy)
                    reason = ('insufficient_replicas' if sum(sizes) < target else
                              'insufficient_failover' if worst < target else None)
                    self.assertEqual(result['surviving_upper_bound'], worst)
                    self.assertEqual(result['blocker'], reason)
                    self.assertEqual(result['eligible_node_count'], sum(n > 0 for n in sizes))

    def test_policy_validation_and_defaults(self):
        policy = pipeline.read(summary.POLICY)
        flat = scenarios.fixture()
        self.assertNotIn('replica_capacity', pipeline.run(flat, policy)['review'])
        for key in ('target_replicas', 'tolerated_node_failures'):
            invalid = [True, False, 1.5, '1', None, -1]
            if key == 'target_replicas':
                invalid.append(0)
            for value in invalid:
                with self.subTest(key=key, value=value):
                    review = pipeline.run(flat, dict(policy, **{key: value}))['review']
                    self.assertEqual(review['reasons'], ['invalid_policy'])
        result = pipeline.run(flat, dict(policy, target_replicas=2))['review']
        self.assertEqual(result['reasons'], ['insufficient_replicas'])
        self.assertEqual(result['replica_capacity']['tolerated_node_failures'], 0)
        result = pipeline.run(flat, dict(policy, tolerated_node_failures=10**20))['review']
        self.assertEqual(result['reasons'], ['insufficient_failover'])
        self.assertEqual(result['replica_capacity']['target_replicas'], 1)
        self.assertEqual(result['replica_capacity']['surviving_upper_bound'], 0)

    def test_node_and_domain_order_cannot_change_capacity(self):
        expected = self.rehearse()
        self.assertEqual(expected['state'], 'manual_review')
        self.assertEqual(expected['replica_capacity'], dict(scope='joint', target_replicas=3,
                         tolerated_node_failures=1, eligible_node_count=3, resource_upper_bound=5,
                         surviving_upper_bound=3, blocker=None))
        for doc in self.held['documents']:
            doc['nodes'].reverse()
            for node in doc['nodes']:
                node['numa_domains'].reverse()
        result = self.rehearse()
        self.assertEqual(result['replica_capacity'], expected['replica_capacity'])
        self.assertEqual(result['eligible_nodes'], expected['eligible_nodes'])
        self.assertFalse(result['auto_promote'])
        for node in self.held['documents'][0]['nodes']:
            for domain in node['numa_domains']:
                self.assertNotIn(domain['free_device_ids'][0], json.dumps(result))

    def test_never_count_numa_domains_as_independent_nodes(self):
        single = scenarios.with_cluster(scenarios.fixture(), (2,))
        policy = dict(self.policy, target_replicas=1)
        frozen = pipeline.run(single, policy)
        capacity = frozen['review']['replica_capacity']
        self.assertEqual((capacity['resource_upper_bound'], capacity['surviving_upper_bound']), (2, 0))
        self.assertEqual(frozen['review']['reasons'], ['insufficient_failover'])
        self.assertEqual(propose(frozen)['topic'], 'capacity')
        result = rollout.plan(single, frozen, policy)
        self.assertEqual(result['state'], 'hold')
        self.assertEqual(result['replica_capacity']['scope'], 'initial')
        self.assertIsNone(result['rollback'])

    def test_intersect_scenarios_before_estimating_node_loss(self):
        changed = scenarios.with_cluster(scenarios.fixture(), (1, 2, 2))
        self.data['documents'][2]['nodes'] = changed['documents'][2]['nodes']
        frozen = pipeline.run(self.data, self.policy)
        result = frozen['review']
        self.assertEqual(result['state'], 'hold')
        self.assertEqual(result['reasons'], ['insufficient_failover'])
        self.assertEqual(result['replica_capacity']['resource_upper_bound'], 4)
        self.assertEqual(result['replica_capacity']['surviving_upper_bound'], 2)
        self.assertFalse(result['eligible_nodes'])
        self.assertEqual(propose(frozen)['topic'], 'capacity')

    def test_holdout_and_joint_shortfalls_are_distinguishable(self):
        self.held = scenarios.with_cluster(self.held, (2, 0, 0))
        result = self.rehearse()
        self.assertEqual(result['reasons'], ['insufficient_replicas'])
        self.assertEqual(result['replica_capacity']['scope'], 'holdout')
        self.assertEqual(result['suggestion']['topic'], 'capacity')
        self.held = scenarios.with_cluster(self.held, (1, 2, 2))
        self.assertEqual(pipeline.run(self.held, self.policy)['review']['state'], 'manual_review')
        result = self.rehearse()
        self.assertEqual(result['state'], 'hold')
        self.assertEqual(result['reasons'], ['insufficient_failover'])
        self.assertEqual(result['replica_capacity']['scope'], 'joint')
        self.assertEqual(result['replica_capacity']['surviving_upper_bound'], 2)
        self.assertFalse(result['eligible_nodes'])
        self.assertIsNone(result['rollback'])

    def test_capacity_drift_blocks_attribution_even_when_latency_increases(self):
        for event in self.held['documents'][2]['pairs'][0]['candidate'][2]['events'][1:]:
            event[0] += 170_000_000
        self.assertEqual(self.rehearse()['state'], 'rollback_review')
        self.held = scenarios.with_cluster(self.held, (1, 2, 2))
        result = self.rehearse()
        self.assertIn('mixed:slo:short:3/4', result['reasons'])
        self.assertIn('insufficient_failover', result['reasons'])
        self.assertEqual(result['state'], 'hold')
        self.assertEqual(result['suggestion']['topic'], 'capacity')
        self.assertIsNone(result['rollback'])
        self.assertFalse(result['auto_promote'])

    def test_missing_or_invalid_evidence_cannot_yield_partial_summary(self):
        self.data['documents'][0]['nodes'][0]['free_cores'] += 1
        result = pipeline.run(self.data, self.policy)['review']
        self.assertIn('invalid_inventory:new', result['reasons'])
        self.assertNotIn('replica_capacity', result)
        self.data['documents'].pop(0)
        result = pipeline.run(self.data, self.policy)['review']
        self.assertIn('missing_scenario:new', result['reasons'])
        self.assertNotIn('replica_capacity', result)

    def test_recompute_target_and_derived_evidence(self):
        frozen = pipeline.run(self.data, self.policy)
        for change in (dict(target_replicas=2), dict(tolerated_node_failures=0)):
            with self.assertRaisesRegex(ValueError, 'review drift'):
                rollout.plan(self.data, frozen, dict(self.policy, **change), self.held)
        frozen['review']['replica_capacity']['surviving_upper_bound'] += 1
        with self.assertRaisesRegex(ValueError, 'review drift'):
            rollout.plan(self.data, frozen, self.policy, self.held)
