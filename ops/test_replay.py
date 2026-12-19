import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import feedback
import loop
import report
from ops import summary
from ops.evidence import collect, review_queue
from ops.omni_replay import verified_online, MIX, MAIN
from test_service_guard import trial


class ReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.policy = feedback.load(summary.POLICY)

    def test_live_review_then_stale_evidence(self):
        folder = self.root/'online'
        trial('aarch64', folder=folder)
        raw = folder/'mixed.raw'
        waves = list(map(json.loads, raw.read_text().splitlines()))
        # The toy protocol's clock normally resets every wave.
        for i, w in enumerate(waves):
            delta = i * 2_000_000_000
            for r in w['rows']+w['events']+w['cpu']:
                for key in ('start','end','target'):
                    if key in r:
                        r[key] += delta
                for item in r.get('items', []):
                    item[0] += delta
        raw.write_text('\n'.join(map(json.dumps, waves)))
        record = dict(kind='online', target='kp', decision='review')
        (folder/'record.json').write_text(json.dumps(record))
        manifest = {p.name:loop.digest(p) for p in folder.iterdir()}
        (folder/'manifest.json').write_text(json.dumps(manifest))
        result = verified_online(folder, self.policy)
        self.assertEqual(result['status'], 'review')
        self.assertEqual(result['batch_vs_device']['baseline']['requests'], 48)
        self.assertFalse(result['batch_vs_device']['auto_promote'])
        raw.write_text('corrupt')
        with self.assertRaisesRegex(ValueError, 'archive drift'):
            verified_online(folder, self.policy)
        self.assertIsNone(feedback.verified_service(folder, record))

    def test_queue_tracks_new_evidence(self):
        data = dict(gdn={}, traces=[], online={}, omni={MIX: {'E': {'input_unmatched': 32}}})
        self.assertEqual(review_queue(data)[0]['topic'], 'npu/batch')
        for state, topic in [('invalid','collection'), ('mismatch','omni-output'),
                             ('ops_unavailable','ops-parser'), ('regression','omni-review')]:
            data['online']['job'] = dict(status=state)
            tasks = review_queue(data)
            self.assertEqual([t['topic'] for t in tasks], [topic])
            self.assertEqual(tasks[0]['approval'], 'required')

    def test_follow_is_opt_in_and_failure_visible(self):
        runs = self.root/'runs'
        (runs/'ops').mkdir(parents=True)
        with patch.multiple(report, ROOT=self.root, DB=self.root/'archive'), \
                patch.object(summary, 'refresh', side_effect=ValueError('private-data')) as mock:
            report.refresh()
            mock.assert_not_called()
            (runs/'ops/follow').touch()
            report.refresh()
            mock.assert_called_once()
            text = (runs/'STATUS.md').read_text()
            self.assertIn('复算失败', text)
            self.assertNotIn('private-data', text)
            (self.root/'PAUSE').touch()
            report.refresh()
            mock.assert_called_once()

    def test_snapshots_are_repeatable_and_fail_closed(self):
        with patch.object(summary, 'render', return_value='summary'):
            data = dict(version=1)
            path = summary.save(self.root, data)
            self.assertEqual(path, summary.save(self.root, data))
            other = summary.save(self.root, dict(version=2))
            self.assertNotEqual(other, path)
            self.assertEqual(feedback.load(path), data)
            path.write_text('corrupt')
            with self.assertRaisesRegex(ValueError, 'snapshot drift'):
                summary.save(self.root, data)

    @unittest.skipUnless((loop.DB/'1216-omni').is_dir() and
                         (loop.ROOT.parents[1]/'kunpeng-x86-inference/collected/gdn1796715627796').is_dir(),
                         'requires local historical data')
    def test_historical_counterexamples(self):
        data = collect(loop.ROOT, self.policy)
        self.assertEqual(len(data['traces']), 4)
        self.assertEqual(len(data['omni']), 17)
        self.assertEqual(data['omni'][MAIN]['E']['state'], 'descriptive')
        mixed = data['omni'][MIX]['E']
        self.assertEqual(mixed['state'], 'unmatched')
        self.assertEqual(mixed['input_unmatched'], 32)
        self.assertIn('short.mean_ms.ttft', mixed['warnings'])
        for host in ('kp', 'x86'):
            self.assertEqual(data['gdn'][host]['state'], 'output_mismatch')
            self.assertEqual(len(data['gdn'][host]['differences']), 1)
        serialized = json.dumps(data)
        for field in ('input_ids', 'token_ids', 'request_begin_monotonic_ns', 'Passage number'):
            self.assertNotIn(field, serialized)
