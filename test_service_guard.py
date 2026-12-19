"""Guard the service credit and cross-host gates with synthetic waves only."""
import json
from pathlib import Path
import tempfile
import unittest

import comparison
import feedback
from omni import score
from omni.test_score import wave


def trial(arch, rounds=8, folder=None):
    cfg = dict(rounds=rounds, size=[1152, 768], images='assets',
               warmups_per_mode=1, delay_ms=90, version=score.VERSION)
    waves = [wave(n, m) for n in range(-1, rounds) for m in score.order(n)]
    for w in waves:
        if arch == 'aarch64' and w['mode'] == 'A':
            for row in w['rows'][2:]:
                row['items'][0][0] -= 10_000_000
                row['end'] -= 10_000_000
    result = score.evaluate(cfg, waves)
    if folder is not None:
        folder.mkdir()
        files = {
            'bench.json': cfg, 'score.json': result, 'card.json': {'device': '910B2'},
            'resources.json': dict(arch=arch, cores=4),
            'bundle.json': {'affinity14.py': 'digest'},
            'verification.txt': dict(status='ok', pinned=True, device='npu:0',
                                     tiles=90, images=15, sha256='digest'),
        }
        for name, data in files.items():
            (folder / name).write_text(json.dumps(data))
        (folder / 'exit.code').write_text('0')
        (folder / 'mixed.raw').write_text('\n'.join(map(json.dumps, waves)))
        (folder / 'metadata.txt').write_text(arch + '\nprocessor /test/processing_minicpmo.py\n')
    return dict(result, arch=arch, device='910B2', processor='processor', cores=4, bundle='bundle')


class ServiceGuard(unittest.TestCase):
    def test_credit_requires_verified_run(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d) / 'sample'
            trial('aarch64', folder=folder)

            def points(**fields):
                row, = feedback.measure(folder, dict(kind='online', **fields))
                return row['reward'], row['punish'], row['evidence']

            self.assertEqual(points(decision='review'), (3, 0, 1))
            self.assertEqual(points(decision='invalid'), (0, 0, 0))
            self.assertEqual(points(decision='regression'), (0, 0, 0))
            self.assertEqual(points(error='collection failed'), (0, 0, 0))
            for name, data in [('verification.txt', ''), ('bundle.json', '{}'),
                               ('score.json', '{}'), ('mixed.raw', '{'), ('exit.code', '1')]:
                with self.subTest(name=name):
                    path = folder / name
                    saved = path.read_text()
                    path.write_text(data)
                    self.assertEqual(points(decision='review'), (0, 0, 0))
                    path.write_text(saved)

    def test_round_count_and_architecture(self):
        for rounds in (1, 5):
            a, b = trial('aarch64', rounds), trial('x86_64', rounds)
            self.assertEqual(comparison.paired(a, b)['state'], 'unmatched')
        a, b = trial('aarch64'), trial('x86_64')
        self.assertEqual(comparison.paired(a, b)['state'], 'manual_review')
        self.assertEqual(comparison.paired(a, dict(b, arch='aarch64'))['state'], 'unmatched')
        self.assertEqual(comparison.paired(a, dict(b, workload='other'))['state'], 'unmatched')
        self.assertEqual(comparison.paired(a, dict(b, rounds=4))['state'], 'unmatched')
        # zip() alone silently drops the last baseline row on both hosts.
        for host in (a, b):
            host['records']['A'].pop()
        self.assertEqual(comparison.paired(a, b)['state'], 'unmatched')

    def test_previous_waves_must_still_match_their_order(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            trial('aarch64', folder=root / 'kp')
            current = trial('x86_64', folder=root / 'x86')
            args = root, {'prior': 'kp'}, root / 'x86', dict(arch='x86_64', cpus='0-3'), current
            self.assertEqual(comparison.comparison(*args)['state'], 'manual_review')
            path = root / 'kp/mixed.raw'
            lines = path.read_text().splitlines()
            lines[4], lines[5] = lines[5], lines[4]
            path.write_text('\n'.join(lines))
            self.assertEqual(comparison.comparison(*args)['state'], 'unmatched')
