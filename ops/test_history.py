import json
import tempfile
import unittest
from pathlib import Path

from ops import history


class HistoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def write(self, path, text):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def fixtures(self):
        for platform, (host, *_) in history.HOSTS.items():
            for rep, ttft in enumerate((50, 10, 20), start=1):
                requests = [dict(first_token_ms=ttft, total_ms=ttft+30, prompt=f'private-{i}',
                                 prompt_tokens=62, completion_tokens=16, output_ids=[i]*16)
                            for i in range(32)]
                sample = dict(tag='e2e', requests_at_once=4, measured_batches=8, warmup=2,
                              measured=32, first_token_median_ms=ttft, per_request=requests)
                self.write(history.SGLANG/f'{host}-27b-graph-paired/{rep*2}-graph/c4.jsonl',
                           'HOSTCARD ' + json.dumps(sample))
                for variant in ('original', 'patched'):
                    start = ttft if variant == 'original' else ttft/2
                    for wave, path in enumerate(history._vllm_files(platform, rep, variant)):
                        rows = [dict(request_index=i, input_ids=[i]*64, token_ids=[i]*16,
                                     finish_reason='length', ttft_ms=start, tpot_ms=1,
                                     chunk_arrival_ms=[start+j for j in range(16)],
                                     chunk_sizes=[1]*16) for i in range(16)]
                        if variant == 'patched' and wave == 0 and rep == 2:
                            rows[1]['token_ids'][0] = 17
                        file = self.write(path, '\n'.join(map(json.dumps, rows)))
                        (file.parents[1]/'complete').touch()

    def test_restart_medians_and_paired_output_check(self):
        self.fixtures()
        result = history.baselines(self.root)
        self.assertEqual(len(result), 4)
        for row in result:
            self.assertEqual((row['ttft_ms'], row['rounds'], row['n']), (20, 3, 96))
            self.assertTrue(all((self.root/f).is_file() for f in row['source']))
            if row['engine'] == 'vLLM-Ascend':
                self.assertEqual((row['candidate_ttft_ms'], row['candidate_exact']), (10, 95))
            else:
                self.assertEqual(row['tpot_ms'], 2)
        self.assertNotIn('private-', json.dumps(result))
        self.assertNotIn('token_ids', json.dumps(result))

    def test_incomplete_window_input_drift_or_invalid_timing(self):
        self.fixtures()
        path = self.root/history._vllm_files('kp', 2, 'patched')[0]
        rows = list(map(json.loads, path.read_text().splitlines()))
        for invalid in (rows[1:], rows[1:]+rows[:1], [dict(rows[0], input_ids=[4]*64)]+rows[1:],
                        [dict(rows[0], tpot_ms=float('nan'))]+rows[1:]):
            self.write(path, '\n'.join(map(json.dumps, invalid)))
            with self.assertRaises(ValueError):
                history.vllm_pairs(self.root, 'kp')

    def test_sglang_summary_drift(self):
        self.fixtures()
        path = self.root/history.SGLANG/'intel-27b-graph-paired/4-graph/c4.jsonl'
        sample = json.loads(path.read_text().split(' ', 1)[1])
        sample['first_token_median_ms'] += 1
        self.write(path, 'HOSTCARD ' + json.dumps(sample))
        with self.assertRaisesRegex(ValueError, 'median drift'):
            history.baselines(self.root)
