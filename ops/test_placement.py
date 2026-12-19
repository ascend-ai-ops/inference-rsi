"""Synthetic NUMA inventories. No host discovery or cluster access."""
import itertools
import json
import unittest
from copy import deepcopy

from . import contract, pipeline, placement, rollout, scenarios, summary
from .next_review import propose


def node(*domains, name='node-a'):
    return dict(node=name, platform='kp', device='910B2',
                free_cores=sum(c for c, _ in domains), free_devices=sum(d for _, d in domains),
                numa_domains=[dict(id=i, free_cores=c, free_devices=d)
                              for i, (c, d) in enumerate(domains)])


class PlacementTests(unittest.TestCase):
    def setUp(self):
        self.policy = pipeline.read(summary.POLICY)
        self.strict = dict(self.policy, require_numa=True)
        self.data = scenarios.with_numa(scenarios.fixture())
        self.service = self.data['documents'][0]['service']
        self.later = scenarios.with_numa(scenarios.fixture(holdout=True))

    def bound(self, inventory, cards=1):
        return contract.fit(dict(self.service, devices=cards), [inventory])[0]['resource_upper_bound']

    def plan(self, policy=None):
        policy = policy or self.strict
        return rollout.plan(self.data, pipeline.run(self.data, policy), policy, self.later)

    def test_fragmentation(self):
        self.assertEqual(self.bound(node((16,0),(0,1))), 0)
        self.assertEqual(self.bound(node((12,1),(4,1))), 1)
        self.assertEqual(self.bound(node((8,1),(8,1)), cards=2), 0)
        self.assertEqual(self.bound(node((16,2),(8,1))), 3)
        mismatched = dict(node((16,2)), device='different')
        self.assertEqual(self.bound(mismatched), 0)

    def test_agrees_with_exhaustive_two_domain_assignments(self):
        for cores in itertools.product((0, 4, 8, 12, 16), repeat=2):
            for cards in itertools.product(range(3), repeat=2):
                feasible = [sum(assignment) for assignment in itertools.product(range(3), repeat=2)
                            if all(8*n <= c and n <= d for n, c, d in zip(assignment, cores, cards))]
                self.assertEqual(self.bound(node(*zip(cores, cards))), max(feasible))

    def test_reject_bad_totals_identifiers_and_counts(self):
        for key, value in [('id', 0), ('id', True), ('id', -1), ('free_cores', 9),
                           ('free_cores', 8.0), ('free_devices', False), ('free_devices', -1)]:
            n = node((8,1),(8,0))
            n['numa_domains'][1][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.bound(n)
        for invalid in ([], None, {}, [None]):
            with self.assertRaises(ValueError):
                self.bound(dict(node((8,1)), numa_domains=invalid))

    def test_sse_and_normalized_inventory_share_contract(self):
        raw = self.data['documents'][0]
        raw['nodes'][0]['numa_domains'][0]['private'] = 'private-topology'
        before = pipeline.run(self.data, self.strict)
        doc = pipeline.normalize(raw)
        self.assertNotIn('private-topology', json.dumps(doc))
        self.data['documents'][0] = doc
        self.assertEqual(pipeline.run(self.data, self.strict)['review'], before['review'])
        self.assertEqual(before['review']['state'], 'manual_review')
        doc['nodes'][0]['numa_domains'][0]['free_devices'] = 0
        rejected = pipeline.run(self.data, self.strict)
        self.assertIn('invalid_inventory:new', rejected['review']['reasons'])
        self.assertEqual(propose(rejected)['topic'], 'capacity')

    def test_require_topology_is_frozen_and_legacy_bounds_stay_explicit(self):
        flat = scenarios.fixture()
        original = pipeline.run(flat, self.policy)
        self.assertEqual(original['review']['state'], 'manual_review')
        self.assertEqual(contract.fit(self.service, flat['documents'][0]['nodes'])[0]['scope'], 'node')
        strict = pipeline.run(flat, self.strict)
        self.assertEqual(strict['review']['state'], 'hold')
        self.assertIn('missing_numa:new', strict['review']['reasons'])
        self.assertEqual(propose(strict)['topic'], 'capacity')
        with self.assertRaises(ValueError):
            pipeline.verify(flat, self.strict, original)
        for value in (1, 'false', None):
            invalid = pipeline.run(flat, dict(self.policy, require_numa=value))
            self.assertIn('invalid_policy', invalid['review']['reasons'])

    def test_cross_scene_id_alignment_and_downgrade(self):
        mixed = self.data['documents'][2]
        mixed['nodes'] = [node((8,0),(8,1))]
        for _ in range(2):
            report = pipeline.run(self.data, self.policy)
            self.assertEqual(report['review']['state'], 'hold')
            self.assertIn('no_common_numa', report['review']['reasons'])
            self.assertEqual(propose(report)['topic'], 'capacity')
            mixed['nodes'][0].pop('numa_domains', None)

    def test_sum_of_minima_not_minimum_of_sums(self):
        for d in self.data['documents']:
            d['nodes'] = [node((16,2), (8,1))]
        for d in self.later['documents']:
            d['nodes'] = [node((8,1), (16,2))]
            d['nodes'][0]['numa_domains'].reverse()
        expected = dict(node='node-a', resource_upper_bound=2, numa_domains=[
            dict(id=0, resource_upper_bound=1), dict(id=1, resource_upper_bound=1)])
        self.assertEqual(self.plan()['eligible_nodes'], [expected])
        self.data['documents'][0]['nodes'] = [node((8,1), (16,2))]
        self.assertEqual(pipeline.run(self.data, self.strict)['review']['eligible_nodes'], [expected])

    def test_common_alternative_node_survives(self):
        inventories = [placement.fit(self.service, [node((8,1),(8,0)), node((8,1),name='other')]),
                       placement.fit(self.service, [node((8,0),(8,1)), node((16,2),name='other')])]
        before = deepcopy(inventories)
        common, error = placement.intersect(inventories)
        self.assertIsNone(error)
        self.assertEqual(common, [dict(node='other', resource_upper_bound=1,
                                      numa_domains=[dict(id=0,resource_upper_bound=1)])])
        self.assertEqual(before, inventories)

    def test_changed_domain_blocks_rollback_inference(self):
        for event in self.later['documents'][2]['pairs'][0]['candidate'][2]['events'][1:]:
            event[0] += 170_000_000
        self.assertEqual(self.plan()['state'], 'rollback_review')
        self.later = scenarios.with_numa(self.later, device_domain=1)
        result = self.plan()
        self.assertIn('no_common_numa', result['reasons'])
        self.assertEqual(result['state'], 'hold')
        self.assertEqual(result['suggestion']['topic'], 'capacity')
        self.assertIsNone(result['rollback'])
        self.assertFalse(result['eligible_nodes'])
        self.assertFalse(result['auto_promote'])

    def test_holdout_cannot_silently_drop_domain_details(self):
        for doc in self.later['documents']:
            doc['nodes'][0].pop('numa_domains')
        result = self.plan(self.policy)
        self.assertEqual(result['reasons'], ['no_common_numa'])
        self.assertEqual(result['suggestion']['topic'], 'capacity')
