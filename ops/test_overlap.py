import json
import tempfile
import unittest
from pathlib import Path

from ops import overlap


def sample(**changes):
    states = dict(wall_us=10000, card_busy_us=5000, launch_thread_busy_us=500,
                  host_dispatch_card_busy_us=4000, host_dispatch_card_idle_us=2000,
                  host_blocked_card_busy_us=500, host_blocked_card_idle_us=1000,
                  host_python_card_busy_us=500, host_python_card_idle_us=2000)
    states.update(changes)
    return dict(tag='pipeline-states', trace='kunpeng-27b-cpu-device-trace.json.gz',
                step='step[EXTEND bs=1 toks=257]', step_us=10000.11, whole_step=states)


class OverlapTests(unittest.TestCase):
    def load(self, *rows):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'traces.jsonl'
            path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
            return overlap.load(path)

    def test_dispatch_denominator_and_lower_bound(self):
        raw = sample()
        graph = dict(raw, trace='intel-27b-graph-cpu-device-trace.json.gz')
        base, other = self.load(raw, graph)
        self.assertEqual((base['trace'], base['step']), (raw['trace'], raw['step']))
        self.assertEqual((base['platform'], base['graph_mode']), ('kp', 'baseline'))
        self.assertEqual((other['platform'], other['graph_mode']), ('x86', 'piecewise'))
        self.assertEqual((base['wall_ms'], base['dispatch_ms'], base['compute_ms']), (10, 6, 5))
        self.assertEqual((base['overlap_ms'], base['uncovered_ms'], base['lower_bound_ms']),
                         (4, 2, 1))
        self.assertAlmostEqual(base['coverage_pct'], 100 * 4 / 6)

    def test_no_dispatch_has_undefined_coverage(self):
        raw = sample(host_dispatch_card_busy_us=0, host_dispatch_card_idle_us=0,
                     host_python_card_busy_us=4500, host_python_card_idle_us=4000)
        row, = self.load(dict(raw, trace='unidentified.json.gz'))
        self.assertEqual(row['graph_mode'], 'unknown')
        self.assertIsNone(row['coverage_pct'])
        self.assertEqual(row['lower_bound_ms'], 0)

    def test_reject_partial_or_corrupt_data(self):
        absent = sample()
        del absent['whole_step']['host_blocked_card_idle_us']
        for bad in (sample(host_python_card_idle_us=2001), sample(card_busy_us=4900),
                    sample(host_blocked_card_idle_us=-1, host_python_card_idle_us=3001),
                    sample(host_python_card_busy_us=float('nan')), sample(launch_thread_busy_us=True),
                    sample(launch_thread_busy_us=11000), dict(sample(), step_us=9990),
                    dict(sample(), tag='service'), absent, None):
            with self.subTest(row=bad), self.assertRaisesRegex(ValueError, 'traces.jsonl:2:'):
                self.load(dict(sample(), trace='first'), bad)

    def test_reject_empty_or_duplicate_steps(self):
        with self.assertRaisesRegex(ValueError, 'no pipeline steps'):
            self.load()
        with self.assertRaisesRegex(ValueError, 'duplicate trace step'):
            self.load(sample(), sample())
