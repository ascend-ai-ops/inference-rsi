"""Cache evidence must bind to the correct input, arm, layer and slot."""
import json
import unittest
from copy import deepcopy

from . import pipeline, rollout, scenarios, summary
from .next_review import propose


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.policy = pipeline.read(summary.POLICY)
        self.bundle = scenarios.fixture()
        self.frozen = pipeline.run(self.bundle, self.policy)
        self.held = scenarios.fixture(holdout=True)

    def blocked(self, bundle, reason):
        result = pipeline.run(bundle, self.policy)
        self.assertEqual(result['review']['state'], 'hold')
        self.assertIn(reason, result['review']['reasons'])
        self.assertEqual(propose(result)['topic'], 'cache')
        self.assertFalse(result['auto_promote'])
        return result

    def test_image_lookup_independent_of_prefix(self):
        doc = self.bundle['documents'][1]
        counters = doc.pop('image_cache')
        self.blocked(self.bundle, 'replay:warning:cache_missing_image')
        doc['image_cache'] = list(reversed(counters))
        self.assertEqual(pipeline.run(self.bundle, self.policy)['review'], self.frozen['review'])
        for r in counters:
            r['hits'] = 1
        self.blocked(self.bundle, 'replay:warning:cache_image_mismatch')

    def test_lookup_binding_fails_closed(self):
        for change, reason in ((dict(revision='old'), 'wrong_binding'),
                               (dict(input='f'*64), 'wrong_binding'),
                               (dict(image_sha256='e'*64), 'image_mismatch'),
                               (dict(hits=1), 'image_mismatch'),
                               (dict(id='stray'), 'missing_image')):
            with self.subTest(change=change):
                b = deepcopy(self.bundle)
                b['documents'][0]['image_cache'][0].update(change)
                self.blocked(b, 'new:warning:cache_'+reason)
        records = self.bundle['documents'][0]['image_cache']
        records.append(dict(records[0], id='unknown'))
        self.blocked(self.bundle, 'new:warning:cache_extra_image')
        records[-1] = records[0]
        self.blocked(self.bundle, 'new:warning:cache_duplicate')

    def test_distinct_prompts_do_not_prove_distinct_images(self):
        for record in self.bundle['documents'][0]['image_cache']:
            record['image_sha256'] = 'a'*64
        self.blocked(self.bundle, 'new:warning:cache_repeated_image')

    def test_swapped_hits_do_not_cancel(self):
        doc = self.bundle['documents'][1] = pipeline.normalize(self.bundle['documents'][1])
        pair = doc['pairs'][0]
        for arm, counts in [('baseline', [8,4]), ('candidate', [4,8])]:
            for row, count in zip(pair[arm], counts):
                row['prefix_cache']['cached_tokens'] = count
        self.blocked(self.bundle, 'replay:warning:cache_prefix_mismatch')

    def test_missing_and_warm_prefix_are_not_zero(self):
        doc = self.bundle['documents'][2] = pipeline.normalize(self.bundle['documents'][2])
        pair = doc['pairs'][0]
        for arm in ('baseline', 'candidate'):
            pair[arm][1].pop('prefix_cache')
        self.blocked(self.bundle, 'mixed:warning:cache_missing_prefix')
        for arm in ('baseline', 'candidate'):
            pair[arm][1]['prefix_cache'] = dict(prompt_tokens=16, cached_tokens=1)
        self.blocked(self.bundle, 'mixed:warning:cache_prefix_mismatch')

    def test_sse_counter_types_and_consistency(self):
        doc = self.bundle['documents'][0]
        events = doc['pairs'][0]['baseline'][0]['events']
        orig = events[-2][1]
        for value in (-1, 17, True, 1.5, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                events[-2][1] = orig.replace('"cached_tokens":0', '"cached_tokens":'+json.dumps(value))
                pipeline.normalize(doc)
        events[-2][1] = orig
        events.insert(-1, [events[-2][0]+1, orig.replace('"cached_tokens":0', '"cached_tokens":1')])
        with self.assertRaisesRegex(ValueError, 'cached token'):
            pipeline.normalize(doc)

    def test_interim_cache_count_cannot_replace_final_usage(self):
        doc = self.bundle['documents'][1]
        events = doc['pairs'][0]['candidate'][0]['events']
        interim = json.loads(events[1][1][5:])
        interim['usage'] = dict(prompt_tokens=16, completion_tokens=1,
                                prompt_tokens_details=dict(cached_tokens=0))
        events[1][1] = 'data: ' + json.dumps(interim)
        final = json.loads(events[-2][1][5:])
        final['usage'].pop('prompt_tokens_details')
        events[-2][1] = 'data: ' + json.dumps(final)
        with self.assertRaisesRegex(ValueError, 'missing final'):
            pipeline.normalize(doc)

    def test_invalid_image_counters_never_accepted(self):
        for change in (dict(lookups=0), dict(hits=True), dict(hits=3), dict(hits=-1),
                       dict(image_sha256='private-image'), dict(input='private-input')):
            with self.subTest(change=change), self.assertRaises(ValueError):
                doc = deepcopy(self.bundle['documents'][0])
                doc['image_cache'][0].update(change)
                pipeline.normalize(doc)

    def test_no_image_identifiers_or_raw_trace_data(self):
        doc = self.bundle['documents'][1]
        row = doc['image_cache'][0]
        row['payload'] = 'private-image'
        self.assertNotIn('private-image', json.dumps(pipeline.normalize(doc)))
        report = pipeline.run(self.bundle, self.policy)
        self.assertNotIn(row['image_sha256'], json.dumps(report))
        self.assertNotIn('private-image', json.dumps(report))
        self.assertEqual(report['review']['scenarios']['replay']['cache']['image_pairs'], 8)
        with self.assertRaisesRegex(ValueError, 'review drift'):
            pipeline.verify(self.bundle, self.policy, self.frozen)

    def test_cross_window_reuse_across_scenarios(self):
        image = self.bundle['documents'][0]['image_cache'][0]['image_sha256']
        for record in self.held['documents'][1]['image_cache']:
            record['image_sha256'] = image.upper()
        result = rollout.plan(self.bundle, self.frozen, self.policy, self.held)
        self.assertEqual(result['reasons'], ['reused_image'])
        self.assertEqual(result['suggestion']['topic'], 'cache')
        self.assertIsNone(result['rollback'])

    def test_loss_of_cache_evidence_blocks_rollback_attribution(self):
        doc = self.held['documents'][1]
        doc.pop('image_cache')
        events = doc['pairs'][0]['candidate'][0]['events']
        events[1][1] = events[1][1].replace('"ok"', '"different"')
        result = rollout.plan(self.bundle, self.frozen, self.policy, self.held)
        self.assertEqual(result['state'], 'hold')
        self.assertEqual(result['reasons'], ['cache_missing_image:replay'])
        self.assertIsNone(result['rollback'])
        self.assertFalse(result['auto_promote'])
