"""Synthetic single-card memory constraints and independent-window checks."""
from copy import deepcopy
import itertools
import json
import unittest

from . import pipeline, placement, rollout, scenarios, summary
from .next_review import propose


class DeviceMemoryTests(unittest.TestCase):
    def setUp(self):
        self.policy = dict(pipeline.read(summary.POLICY), min_device_memory_mib=40960)
        self.data = scenarios.with_memory(scenarios.fixture())
        self.held = scenarios.with_memory(scenarios.fixture(holdout=True))
        self.doc = self.data['documents'][0]
        self.node = self.doc['nodes'][0]
        self.service = self.doc['service']
        self.first, self.second = self.node['free_device_ids']

    def bound(self, node, cards=1):
        return placement.fit(dict(self.service, devices=cards), [node],
                             min_device_memory_mib=self.policy['min_device_memory_mib'])[0]

    def plan(self):
        return rollout.plan(self.data, pipeline.run(self.data, self.policy), self.policy, self.held)

    def test_memory_is_per_device_with_inclusive_threshold(self):
        self.assertEqual(self.bound(self.node, 2)['resource_upper_bound'], 0)
        self.assertEqual(self.bound(self.node, 2)['memory_check'], 'insufficient')
        self.assertEqual(self.bound(self.node)['resource_upper_bound'], 1)
        self.node['free_device_memory_mib'][self.second] = 40959
        self.assertEqual(self.bound(self.node, 2)['resource_upper_bound'], 0)
        self.node['free_device_memory_mib'][self.second] = 40960
        self.assertEqual(self.bound(self.node, 2)['resource_upper_bound'], 1)
        self.node['free_cores'] = 7
        self.assertEqual(self.bound(self.node)['resource_upper_bound'], 0)

    def test_missing_measurements_do_not_silently_fall_back(self):
        self.node.pop('free_device_memory_mib')
        self.assertEqual(self.bound(self.node)['memory_check'], 'missing')
        result = pipeline.run(self.data, self.policy)
        self.assertIn('missing_device_memory:new', result['review']['reasons'])
        self.assertEqual(propose(result)['topic'], 'capacity')
        self.node.pop('free_device_ids')
        result = pipeline.run(self.data, self.policy)
        self.assertIn('missing_device_ids:new', result['review']['reasons'])
        legacy = pipeline.run(scenarios.fixture(), dict(self.policy, min_device_memory_mib=0))
        self.assertEqual(legacy['review']['state'], 'manual_review')

    def test_unknown_memory_values_and_ids_never_echoed(self):
        for bad in (-1, 40960.5, True, None, 'private-value'):
            with self.subTest(value=bad):
                self.node['free_device_memory_mib'][self.first] = bad
                with self.assertRaises(ValueError) as error:
                    pipeline.normalize(self.doc)
                self.assertNotIn('private-value', str(error.exception))
                self.assertNotIn(self.first, str(error.exception))
        for mapping in ({self.first:1}, {self.first:1, 'e'*64:2},
                        {self.first:1, self.second:2, self.first.upper():1},
                        {'private-serial':0}, None, [], 81920):
            with self.subTest(mapping=mapping), self.assertRaises(ValueError):
                self.bound(dict(self.node, free_device_memory_mib=mapping))

    def test_complete_membership_validation_precedes_filtering(self):
        other = deepcopy(self.node)
        other['node'] = 'other'
        other['free_device_memory_mib'] = {self.first:0, self.second:0}
        with self.assertRaisesRegex(ValueError, 'duplicate device'):
            placement.inventory(self.service, [self.node, other], self.policy)
        other.pop('free_device_ids')
        with self.assertRaisesRegex(ValueError, 'identified devices'):
            self.bound(other)

    def test_node_and_domain_readings_must_agree(self):
        node = scenarios.with_devices(self.data)['documents'][0]['nodes'][0]
        for d in node['numa_domains']:
            key, = d['free_device_ids']
            d['free_device_memory_mib'] = {key:node['free_device_memory_mib'][key]}
        self.assertEqual(self.bound(node)['resource_upper_bound'], 1)
        node['free_device_memory_mib'][self.first] = 0
        with self.assertRaisesRegex(ValueError, 'disagree'):
            self.bound(node)
        node.pop('free_device_memory_mib')
        self.assertEqual(self.bound(node)['resource_upper_bound'], 1)
        node['numa_domains'][0]['free_device_memory_mib'] = {self.second:61440}
        with self.assertRaisesRegex(ValueError, 'membership'):
            self.bound(node)
        node['numa_domains'][0].pop('free_device_memory_mib')
        with self.assertRaisesRegex(ValueError, 'partial'):
            self.bound(node)

    def test_aggregate_map_binds_by_id_not_position(self):
        node = scenarios.with_devices(self.data)['documents'][0]['nodes'][0]
        node.pop('free_device_ids')
        node['numa_domains'].reverse()
        node['free_device_memory_mib'] = {self.second:20480, self.first.upper():61440}
        self.assertEqual(self.bound(node)['numa_domains'],
                         [dict(id=0, resource_upper_bound=1), dict(id=1, resource_upper_bound=0)])
        node['numa_domains'][1]['free_cores'] = 0
        node['numa_domains'][0]['free_cores'] = 16
        self.assertEqual(self.bound(node)['resource_upper_bound'], 0)

    def test_different_eligible_devices_across_scenes(self):
        self.node['free_device_memory_mib'] = {self.first:20480, self.second:61440}
        receipt = pipeline.run(self.data, self.policy)
        self.assertIn('no_common_devices', receipt['review']['reasons'])
        self.assertEqual(propose(receipt)['topic'], 'capacity')

    def test_different_eligible_devices_cannot_trigger_rollback(self):
        for event in self.held['documents'][2]['pairs'][0]['candidate'][2]['events'][1:]:
            event[0] += 170_000_000
        self.assertEqual(self.plan()['state'], 'rollback_review')
        for doc in self.held['documents']:
            doc['nodes'][0]['free_device_memory_mib'] = {self.first:20480, self.second:61440}
        result = self.plan()
        self.assertEqual(result['state'], 'hold')
        self.assertIn('no_common_devices', result['reasons'])
        self.assertEqual(result['suggestion']['topic'], 'capacity')
        self.assertIsNone(result['rollback'])
        self.assertFalse(result['eligible_nodes'])

    def test_canonical_and_sse_match_with_no_device_data_in_outputs(self):
        old = pipeline.run(self.data, self.policy)
        self.data['documents'][0] = pipeline.normalize(self.doc)
        self.assertEqual(old['review'], pipeline.run(self.data, self.policy)['review'])
        result = self.plan()
        self.assertEqual(result['state'], 'manual_review')
        self.assertEqual(result['eligible_nodes'][0]['resource_upper_bound'], 1)
        for report in (self.bound(self.node), old, result):
            for token in (self.first, self.second, '61440', '20480'):
                self.assertNotIn(token, json.dumps(report))
        self.data['documents'][0]['nodes'][0]['free_device_memory_mib'][self.first] = 1
        report = pipeline.run(self.data, self.policy)
        self.assertIn('insufficient_device_memory:new', report['review']['reasons'])

    def test_invalid_or_changed_policy(self):
        receipt = pipeline.run(self.data, self.policy)
        for value in (None, -1, False, 1.25, '40960'):
            bad = dict(self.policy, min_device_memory_mib=value)
            self.assertEqual(pipeline.run(self.data, bad)['review']['reasons'], ['invalid_policy'])
        disabled = dict(self.policy, min_device_memory_mib=0)
        with self.assertRaisesRegex(ValueError, 'review drift'):
            pipeline.verify(self.data, disabled, receipt)
        with self.assertRaisesRegex(ValueError, 'requirement changed'):
            placement.intersect(placement.inventory(self.service, [self.node], p)
                                for p in (self.policy, disabled))

    def test_exhaustive_boundary_and_three_window_intersection(self):
        cases = list(itertools.product((40959, 40960, 40961), repeat=2))
        for cards in (1, 2):
            pool = []
            for values in cases:
                memory = dict(zip((self.first, self.second), values))
                node = dict(self.node, free_device_memory_mib=memory)
                pool.append(placement.inventory(dict(self.service, devices=cards), [node], self.policy))
            for indices in itertools.product(range(len(cases)), repeat=3):
                common, _ = placement.intersect(pool[i] for i in indices)
                eligible = sum(min(cases[i][k] for i in indices) >= 40960 for k in range(2))
                self.assertEqual(sum(n['resource_upper_bound'] for n in common), eligible // cards)
