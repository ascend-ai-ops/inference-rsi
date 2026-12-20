import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from . import pipeline, scenarios


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.bundle = scenarios.fixture()
        self.policy = pipeline.read(Path(__file__).with_name('example_slo.json'))

    def test_smoke(self):
        result = scenarios.smoke()
        self.assertFalse(result['auto_promote'])
        self.assertEqual(result['checks'], dict(complete='manual_review', completion_parity='matched',
            engine_output_drift='hold', engine_request_order='hold', engine_image_drift='hold',
            joint_rehearsal='manual_review', joint_output_drift='hold', joint_arrival_spread='hold',
            stream_limits='manual_review', stream_pause='rollback_review', stream_tail='hold',
            stream_gap_unobserved='hold',
            series_independent='manual_review', series_input_reuse='hold', series_image_reuse='hold',
            partial_alarm='hold', partial_wrong_window='hold',
            healthy_retry='manual_review', retry_after_failure='hold',
            schedule_complete='manual_review', schedule_omission='hold', schedule_slot_change='hold',
            mixed_short_regression='hold', output_mismatch='hold', no_capacity='hold',
            numa_fragmented='hold', numa_colocated='manual_review', holdout_numa_changed='hold',
            duplicate_device='hold', partial_device_pool='manual_review', holdout_device_replacement='hold',
            memory_qualified='manual_review', memory_pooled='hold', holdout_memory_swapped='hold',
            node_loss_tolerated='manual_review', replica_shortfall='hold', holdout_failover_shortfall='hold',
            missing_mixed='hold', truncated_stream='rejected', holdout_reuse='hold',
            independent_window='manual_review', shadow_regression='rollback_review',
            replay_without_image_evidence='hold', replay_partial_hit='hold', holdout_cache_drift='hold',
            arrival_skew='hold', holdout_arrival_skew='hold',
            failed_wave='hold', token_total_mismatch='rejected', holdout_diversity_loss='hold'))

    def test_receipt_is_bound_to_inputs_and_policy(self):
        receipt = pipeline.run(self.bundle, self.policy)
        self.assertEqual(receipt, pipeline.verify(self.bundle, self.policy, receipt))
        with self.assertRaises(ValueError):
            pipeline.verify(self.bundle, dict(self.policy, name='changed'), receipt)
        with self.assertRaises(ValueError):
            pipeline.verify(dict(self.bundle, source='recorded'), self.policy, receipt)
        receipt['review']['auto_promote'] = True
        with self.assertRaises(ValueError):
            pipeline.verify(self.bundle, self.policy, receipt)

    def test_no_raw_events_in_receipt(self):
        row = self.bundle['documents'][0]['pairs'][0]['baseline'][0]
        row['events'][1][1] = row['events'][1][1].replace('"ok"', '"sensitive-token"')
        receipt = pipeline.run(self.bundle, self.policy)
        self.assertEqual(receipt['review']['state'], 'hold')
        for key in ('sensitive-token', 'data:', row['id'], row['input']):
            self.assertNotIn(key, json.dumps(receipt))

    def test_wave_and_sse_combination(self):
        docs = self.bundle['documents']
        before = pipeline.run(self.bundle, self.policy)
        docs[1] = pipeline.normalize(docs[1])
        after = pipeline.run(self.bundle, self.policy)
        self.assertEqual(after['review'], before['review'])
        self.assertNotEqual(after['inputs_sha256'], before['inputs_sha256'])

    def test_unrecognized_input_and_ambiguous_json(self):
        for key in ('schema','source'):
            with self.assertRaises(ValueError):
                pipeline.run(dict(self.bundle, **{key:'unknown'}), self.policy)
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/'input.json'
            for obj in ('{"a":true,"a":false}', '{"a":NaN}', '{"a":-Infinity}'):
                path.write_text(obj)
                with self.assertRaises(ValueError):
                    pipeline.read(path)
