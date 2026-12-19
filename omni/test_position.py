"""Synthetic A/A clocks that distinguish position and scheduler label effects."""
import unittest

from omni.position_check import verify
from omni.test_ahead import IMAGES, PINS, arm, digest


def corpus(ab=None, ba=None, small_delta=-20, idle=0):
    """AB and BA each supply 25 signed second-minus-first batch durations."""
    differences = {'AB': [80] * 25 if ab is None else ab,
                   'BA': [40] * 25 if ba is None else ba}
    pins = {name: digest('position/' + name) for name in PINS}
    loads = {'224': [], '7tiles': []}
    clock = 10_000
    for group in range(1, 6):
        for shape, tiles in [('224', 1), ('7tiles', 7)]:
            for index in range(1, 11):
                order = 'AB' if index % 2 else 'BA'
                offset = len(loads[shape])
                delta = small_delta if tiles == 1 else differences[order][offset // 2]
                prefix = f'position/{shape}/{group}/{index}/'
                inputs = {key: digest(prefix + key) for key in IMAGES}
                expected = {key: digest('expected/' + prefix + key) for key in IMAGES}
                expected['w'] = digest('query')
                pair = dict(group=group, index=index, order=order, inputs=inputs, expected=expected)
                for position, label in enumerate(order.lower()):
                    batch = 600 + position * delta
                    wait = 100 + position * 20
                    pair[label] = arm(clock, False, batch, wait, offset < idle,
                                      expected, tiles, pins['binary'])
                    clock += 5000
                loads[shape].append(pair)
    return dict(pins=pins, loads=loads)


class PositionTests(unittest.TestCase):
    def test_label_summaries_and_position_summaries(self):
        result = verify(corpus())
        self.assertEqual(result['verdict'], 'supported')
        self.assertEqual(result['loads']['224']['wins'], 0)
        stats = result['loads']['7tiles']
        self.assertEqual(stats['wins'], 50)
        self.assertEqual(stats['text_wins'], 50)
        self.assertEqual(stats['label_wins'], 25)
        self.assertEqual(stats['delta_ns'], 60)
        self.assertEqual(stats['orders']['AB']['delta_ns'], 80)
        self.assertEqual(stats['orders']['BA']['delta_ns'], 40)
        # In BA the label A is slower even though the first position wins.
        for key, batch, wait in [('a', 620, 110), ('b', 640, 110),
                                 ('first', 600, 100), ('second', 660, 120)]:
            with self.subTest(key=key):
                row = stats[key]
                self.assertEqual(row['batch_ns'], batch)
                self.assertEqual(row['wait_ns'], wait)
                self.assertEqual(row['fifth_dispatch_ns'], 206)
                self.assertEqual(row['fifth_start_ns'], 230)
                self.assertEqual(row['active_hist'], {'0': 50})
                self.assertEqual(row['inflight_hist'], {'5': 50})

    def test_twenty_wins_each_order_and_positive_median_suffice(self):
        # Ties with no in-flight images must remain in the sample. Median
        # is positive but smaller than three MADs, which is not a gate here.
        edge = [0] * 5 + [1] * 10 + [21] * 10
        result = verify(corpus(edge, edge, idle=10))
        self.assertEqual(result['verdict'], 'supported')
        stats = result['loads']['7tiles']
        self.assertEqual(stats['wins'], 40)
        self.assertEqual(stats['delta_ns'], 1)
        self.assertEqual(stats['first']['inflight_hist'], {'0': 10, '5': 40})
        for order in ('AB', 'BA'):
            self.assertEqual(stats['orders'][order]['wins'], 20)

    def test_overall_wins_cannot_hide_order_imbalance(self):
        weak, strong = [10] * 19 + [-1] * 6, [10] * 25
        for ab, ba, weak_order in [(weak, strong, 'AB'), (strong, weak, 'BA')]:
            with self.subTest(order=weak_order):
                result = verify(corpus(ab, ba, small_delta=80))
                self.assertEqual(result['verdict'], 'refuted')
                stats = result['loads']['7tiles']
                self.assertEqual(stats['wins'], 44)
                self.assertEqual(stats['orders'][weak_order]['wins'], 19)

    def test_label_a_always_winning_is_not_a_position_effect(self):
        result = verify(corpus([80] * 25, [-80] * 25, small_delta=80))
        self.assertEqual(result['verdict'], 'refuted')
        stats = result['loads']['7tiles']
        self.assertEqual(stats['wins'], 25)
        self.assertEqual(stats['label_wins'], 50)
        self.assertEqual(stats['delta_ns'], 0)
        self.assertEqual(stats['orders']['BA']['delta_ns'], -80)

    def test_equal_configuration_required(self):
        for key, value in [('limits', dict(image=5, text=1)), ('drivers', 1),
                           ('pools', dict(image=5, text=1)), ('binary', digest('different'))]:
            with self.subTest(key=key):
                doc = corpus()
                doc['loads']['7tiles'][37]['b'][key] = value
                self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_missing_timing_or_order_evidence(self):
        for step, key in [('dispatch', 'v'), ('start', 'w'), ('publish', 'u')]:
            with self.subTest(step=step):
                doc = corpus()
                events = doc['loads']['7tiles'][2]['a']['events']
                events[:] = [row for row in events if (row[0], row[2]) != (step, key)]
                self.assertEqual(verify(doc)['verdict'], 'undetermined')
        doc = corpus()
        del doc['loads']['224'][1]['b']['inflight']
        self.assertEqual(verify(doc)['verdict'], 'undetermined')
        doc = corpus()
        doc['loads']['7tiles'][1]['order'] = 'AB'
        self.assertEqual(verify(doc)['verdict'], 'undetermined')
        doc = corpus()
        del doc['pins']['source']
        self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_bad_outputs_and_calls_refute(self):
        for key, value in [('outputs', digest('incorrect')), ('calls', 6)]:
            with self.subTest(key=key):
                doc = corpus()
                doc['loads']['7tiles'][49]['a'][key]['v'] = value
                result = verify(doc)
                self.assertEqual(result['verdict'], 'refuted')
                self.assertTrue(result['loads']['7tiles']['errors'])


class PositionProtocolTests(unittest.TestCase):
    def test_report_shows_position_and_labels(self):
        from omni.position import report
        page=report(verify(corpus()))
        for role in ('先执行','后执行','A','A′'):
            self.assertIn('|7tiles|'+role+'|',page)
        self.assertIn('50/50',page)
        self.assertIn('25/50',page)

    def test_history_must_match(self):
        from omni.position import HISTORY, old_inputs
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            db=Path(tmp)
            for run in HISTORY:
                (db/run).mkdir()
                (db/run/'result.json').write_text('{}')
            with self.assertRaises(ValueError):
                old_inputs(db)
