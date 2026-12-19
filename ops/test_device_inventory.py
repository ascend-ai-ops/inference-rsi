"""Pseudonymous synthetic devices, independent of hardware and network."""
from copy import deepcopy
import itertools
import json
import unittest

from . import pipeline, placement, rollout, scenarios, summary
from .next_review import propose


def flat(ids, name='node-a'):
    return dict(node=name, platform='kp', device='910B2', free_cores=32,
                free_devices=len(ids), free_device_ids=list(ids))


class DeviceInventoryTests(unittest.TestCase):
    def setUp(self):
        self.policy = pipeline.read(summary.POLICY)
        self.strict = dict(self.policy, require_numa=True, require_device_ids=True)
        self.bundle = scenarios.with_devices(scenarios.fixture())
        self.later = scenarios.with_devices(scenarios.fixture(holdout=True))
        self.service = self.bundle['documents'][0]['service']
        self.node = self.bundle['documents'][0]['nodes'][0]
        self.first, self.second = [d['free_device_ids'][0] for d in self.node['numa_domains']]

    def plan(self, policy=None):
        policy = policy or self.strict
        receipt = pipeline.run(self.bundle, policy)
        return rollout.plan(self.bundle, receipt, policy, self.later)

    def test_same_card_in_two_domains_or_nodes(self):
        self.node['numa_domains'][1]['free_device_ids'] = [self.first.upper()]
        receipt = pipeline.run(self.bundle, self.strict)
        self.assertIn('invalid_inventory:new', receipt['review']['reasons'])
        self.assertEqual(propose(receipt)['topic'], 'capacity')
        self.assertFalse(receipt['review']['eligible_nodes'])
        for other in (flat([self.first.upper()], 'node-b'),
                      dict(flat([self.first], 'node-b'), device='different')):
            with self.assertRaisesRegex(ValueError, 'duplicate device'):
                placement.fit(self.service, [flat([self.first]), other])

    def test_membership_must_agree_with_counts_and_parent(self):
        for value in ([self.first, self.first], [self.first], [self.first, 'a'*64], []):
            with self.subTest(ids=value), self.assertRaises(ValueError):
                placement.fit(self.service, [dict(self.node, free_device_ids=value)])
        valid = dict(self.node, free_device_ids=[self.second.upper(), self.first])
        self.assertEqual(placement.fit(self.service, [valid])[0]['resource_upper_bound'], 2)
        self.node['numa_domains'][1].pop('free_device_ids')
        with self.assertRaisesRegex(ValueError, 'partial'):
            placement.fit(self.service, [self.node])

    def test_invalid_id_is_not_echoed(self):
        for value in (['private-serial'], [True], [0], [None], '0'*64, {'secret':'raw'}):
            self.node['numa_domains'][0]['free_device_ids'] = value
            with self.assertRaises(ValueError) as error:
                pipeline.run(self.bundle, self.strict)
            self.assertNotIn('private-serial', str(error.exception))

    def test_input_binding_and_no_identifiers_in_outputs(self):
        original = pipeline.run(self.bundle, self.strict)
        doc = self.bundle['documents'][0]
        canonical = pipeline.normalize(doc)
        self.assertEqual(canonical['nodes'], doc['nodes'])
        self.bundle['documents'][0] = canonical
        self.assertEqual(pipeline.run(self.bundle, self.strict)['review'], original['review'])
        inv = placement.inventory(self.service, [self.node], self.strict)
        for out in (repr(inv), json.dumps(inv.plans), json.dumps(original), json.dumps(self.plan())):
            self.assertNotIn(self.first, out)
            self.assertNotIn(self.second, out)
        with self.assertRaisesRegex(ValueError, 'source inventories'):
            placement.intersect([inv.plans, inv.plans])
        canonical['nodes'][0]['numa_domains'][0]['free_device_ids'] = ['b'*64]
        with self.assertRaisesRegex(ValueError, 'review drift'):
            pipeline.verify(self.bundle, self.strict, original)

    def test_partial_pool_and_domain_order(self):
        self.later = scenarios.with_devices(self.later, 'a', 'c')
        for doc in self.later['documents']:
            doc['nodes'][0]['numa_domains'].reverse()
        result = self.plan()
        self.assertEqual(result['state'], 'manual_review')
        self.assertEqual(result['eligible_nodes'], [dict(node='node-a', resource_upper_bound=1,
                         device_evidence='identified', numa_domains=[dict(id=0,resource_upper_bound=1)])])

    def test_partial_overlap_across_scenes_for_two_card_replicas(self):
        for i, doc in enumerate(self.bundle['documents']):
            doc['service']['devices'] = 2
            doc['nodes'] = [flat([self.first, self.second if i else 'f'*64])]
        result = pipeline.run(self.bundle, dict(self.policy, require_device_ids=True))['review']
        self.assertEqual(result['state'], 'hold')
        self.assertEqual(result['reasons'], ['no_common_devices'])

    def test_same_cards_cannot_move_between_domains(self):
        self.later = scenarios.with_devices(self.later, 'b', 'a')
        result = self.plan()
        self.assertEqual(result['state'], 'hold')
        self.assertEqual(result['reasons'], ['no_common_devices'])
        self.assertEqual(result['suggestion']['topic'], 'capacity')

    def test_regression_on_different_devices_not_attributed(self):
        for ev in self.later['documents'][2]['pairs'][0]['candidate'][2]['events'][1:]:
            ev[0] += 170_000_000
        self.assertEqual(self.plan()['state'], 'rollback_review')
        self.later = scenarios.with_devices(self.later, 'c', 'd')
        result = self.plan()
        self.assertIn('no_common_devices', result['reasons'])
        self.assertIsNone(result['rollback'])
        self.assertFalse(result['eligible_nodes'])
        self.assertFalse(result['auto_promote'])

    def test_policy_downgrade_and_legacy_counts(self):
        self.later = scenarios.with_numa(scenarios.fixture(holdout=True))
        self.assertIn('missing_device_ids:new', self.plan()['reasons'])
        self.assertEqual(self.plan(self.policy)['reasons'], ['no_common_devices'])
        self.bundle = scenarios.with_numa(scenarios.fixture())
        self.assertEqual(self.plan(self.policy)['state'], 'manual_review')
        frozen = pipeline.run(self.bundle, self.policy)
        with self.assertRaisesRegex(ValueError, 'review drift'):
            pipeline.verify(self.bundle, self.strict, frozen)
        for value in (0, 1, 'true', None):
            bad = dict(self.policy, require_device_ids=value)
            self.assertEqual(pipeline.run(self.bundle, bad)['review']['reasons'], ['invalid_policy'])

    def test_common_alternative_node_remains_available(self):
        for doc in self.bundle['documents']:
            doc['nodes'].append(flat(['f'*64], 'other'))
        self.bundle['documents'][0]['nodes'][0] = deepcopy(self.later['documents'][0]['nodes'][0])
        for domain in self.bundle['documents'][0]['nodes'][0]['numa_domains']:
            domain.pop('free_device_ids')
        review = pipeline.run(self.bundle, self.policy)['review']
        self.assertEqual(review['eligible_nodes'], [dict(node='other', resource_upper_bound=1,
                                                        device_evidence='identified')])

    def test_three_snapshot_intersection_matches_enumeration(self):
        pool = ('1'*64, '2'*64, '3'*64)
        subsets = [set(k for k, bit in zip(pool, mask) if bit)
                   for mask in itertools.product((0,1), repeat=3)]
        for cards in (1,2):
            service = dict(self.service, devices=cards)
            snapshots = [placement.inventory(service, [flat(ids)], self.policy) for ids in subsets]
            for indices in itertools.product(range(8), repeat=3):
                eligible, _ = placement.intersect(snapshots[i] for i in indices)
                available = sum(all(k in subsets[i] for i in indices) for k in pool)
                actual = sum(x['resource_upper_bound'] for x in eligible)
                self.assertEqual(actual, available // cards)
