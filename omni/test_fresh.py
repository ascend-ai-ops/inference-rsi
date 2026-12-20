"""Synthetic A/A pairs with two prebuilt input sets and immediate validation."""
import unittest

from omni.fresh_check import verify
from omni.test_ahead import IMAGES, PINS, digest
from omni.test_defer import wave


def corpus(ab=None, ba=None):
    # Each tuple contains the signed second-arm minus first-arm differences
    # for the earlier and later input sets, independent of the X/Y labels.
    differences = {'AB': [(-9, 3)] * 25 if ab is None else ab,
                   'BA': [(8, -2)] * 25 if ba is None else ba}
    pins = {key: digest('fresh/' + key) for key in PINS}
    loads = {'224': [], '7tiles': []}
    clock = 10_000
    for group in range(1, 6):
        for shape in loads:
            for index in range(1, 11):
                offset = len(loads[shape])
                order = 'AB' if index % 2 else 'BA'
                plan = 'XY' if offset % 4 in (0, 3) else 'YX'
                gaps = differences[order][offset // 2] if shape == '7tiles' else (1, -7)
                block = dict(group=group, index=index, order=order, plan=plan)
                for name in 'XY':
                    prefix = f'fresh/{shape}/{group}/{index}/{name}/'
                    inputs = {key: digest(prefix + key) for key in IMAGES}
                    expected = {key: digest('result/' + prefix + key) for key in IMAGES}
                    expected['w'] = digest('query')
                    block[name] = dict(prepare=[clock, clock + 100], inputs=inputs, expected=expected)
                    clock += 200
                block['ready'] = clock
                clock += 300
                for name, gap in zip(plan, gaps):
                    pair = block[name]
                    for position, label in enumerate(order.lower()):
                        trial = wave(clock, label, shape, pair['expected'], pins['binary'], position, gap)
                        if name == 'Y':
                            # Move Y beyond both output allocations. Each label
                            # reuses the very same output offsets in both pairs.
                            for span in trial['layout']['input']:
                                span[0] += 1 << 28
                        trial['check'] = [clock + 2300, clock + 2400]
                        pair[label] = trial
                        clock += 3000
                loads[shape].append(block)
    return dict(pins=pins, loads=loads)


class FreshTests(unittest.TestCase):
    def test_signed_differences_use_execution_position_not_input_name(self):
        result = verify(corpus())
        self.assertEqual(result['verdict'], 'supported')
        rows = result['loads']['7tiles']['rows']
        self.assertEqual(len(rows), 50)
        for row, (order, plan) in zip(rows, [('AB', 'XY'), ('BA', 'YX'),
                                             ('AB', 'YX'), ('BA', 'XY')]):
            self.assertEqual((row['order'], row['plan']), (order, plan))
            self.assertEqual((row['first'], row['second']), (-9, 3) if order == 'AB' else (8, -2))
            self.assertEqual(row['gain'], 6)
        for order in ('AB', 'BA'):
            self.assertEqual(result['loads']['224']['orders'][order]['wins'], 0)
            stats = result['loads']['7tiles']['orders'][order]
            self.assertEqual((stats['wins'], stats['median_ns']), (25, 6))

    def test_twenty_strict_wins_with_five_equal_magnitudes(self):
        edge = [(7, -6)] * 20 + [(-5, 5)] * 5
        result = verify(corpus(ab=edge, ba=edge))
        self.assertEqual(result['verdict'], 'supported')
        for stats in result['loads']['7tiles']['orders'].values():
            self.assertEqual((stats['wins'], stats['median_ns']), (20, 1))

    def test_one_order_with_nineteen_wins_refutes(self):
        weak = [(-3, 1)] * 19 + [(1, -6)] * 6
        for order in ('AB', 'BA'):
            with self.subTest(order=order):
                result = verify(corpus(**{order.lower(): weak}))
                self.assertEqual(result['verdict'], 'refuted')
                stats = result['loads']['7tiles']['orders'][order]
                self.assertEqual((stats['wins'], stats['median_ns']), (19, 2))

    def test_duplicate_input_within_or_across_blocks(self):
        for shape, index, name in [('7tiles', 0, 'X'), ('7tiles', 0, 'Y'),
                                   ('7tiles', 49, 'Y'), ('224', 0, 'X')]:
            with self.subTest(shape=shape, index=index, name=name):
                doc = corpus()
                source = doc['loads']['7tiles'][0]['X']['inputs']['q']
                doc['loads'][shape][index][name]['inputs']['v'] = source
                self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_preparation_finishes_before_either_pair_runs(self):
        for error in ('overlap', 'ready', 'reset', 'plan', 'order'):
            with self.subTest(error=error):
                doc = corpus()
                block = doc['loads']['7tiles'][1]  # YX, BA
                if error == 'overlap':
                    block['Y']['prepare'][0] = block['X']['prepare'][1] - 1
                elif error == 'ready':
                    block['ready'] = block['Y']['prepare'][1] - 1
                elif error == 'reset':
                    block['ready'] = block['Y']['b']['reset'][1]
                elif error == 'plan':
                    block['plan'] = 'XY'
                else:
                    block['order'] = 'AB'
                self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_neither_pair_can_defer_the_first_check(self):
        for name in 'XY':
            with self.subTest(name=name):
                doc = corpus()
                pair = doc['loads']['7tiles'][0][name]  # AB
                end = pair['b']['check'][1]
                pair['a']['check'] = [end + 1, end + 2]
                self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_distinct_inputs_and_nonoverlapping_outputs(self):
        for other in ('input', 'output'):
            with self.subTest(other=other):
                doc = corpus()
                block = doc['loads']['7tiles'][2]
                start, size = block['X']['a']['layout'][other][0]
                for label in 'ab':
                    block['Y'][label]['layout']['input'][0][0] = start + size - 4
                self.assertEqual(verify(doc)['verdict'], 'undetermined')
        doc = corpus()
        block = doc['loads']['7tiles'][3]
        for name in 'XY':
            block[name]['b']['layout']['output'] = block[name]['a']['layout']['output']
        self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_buffer_reuse_and_interval_sizes(self):
        for kind, field in [('input', 0), ('output', 0), ('output', 1)]:
            with self.subTest(kind=kind, field=field):
                doc = corpus()
                doc['loads']['7tiles'][8]['Y']['b']['layout'][kind][7][field] += 4
                self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_missing_phase_or_event(self):
        for key in ('prepare', 'check', 'active', 'dispatch', 'binary'):
            with self.subTest(key=key):
                doc = corpus()
                pair = doc['loads']['224'][0]['X']
                if key == 'prepare':
                    del pair[key]
                elif key == 'dispatch':
                    events = pair['a']['events']
                    events[:] = [e for e in events if e[:3] != ['dispatch', 'image', 'q']]
                else:
                    del pair['a'][key]
                self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_bad_outputs_calls_or_guards_refute(self):
        for name, key in [('X', 'outputs'), ('Y', 'calls'), ('X', 'guards')]:
            with self.subTest(name=name, key=key):
                doc = corpus()
                trial = doc['loads']['7tiles'][49][name]['b']
                if key == 'outputs':
                    trial[key]['q'] = digest('wrong')
                elif key == 'calls':
                    trial[key]['s'] = 6
                else:
                    trial[key] = False
                self.assertEqual(verify(doc)['verdict'], 'refuted')


class FreshHarnessTests(unittest.TestCase):
    def test_cross_binding_preserves_source_and_destination(self):
        from omni import fresh, natural
        import random
        import ctypes
        lut = fresh.lut.lookup_table()
        rng = random.Random(21)
        x, y = (natural.prepare(rng, [(3, 3)], lut)[0] for _ in range(2))
        for source, dest in ((x, y), (y, x)):
            crossed = fresh.bind(source, dest)
            for key in 'qrsuv':
                (buf, ptr, n, table), out = crossed[key][0]
                self.assertIs(buf, source[key][0][0][0])
                self.assertIs(out, dest[key][0][1])
                self.assertEqual(ptr.value, ctypes.addressof(out) + 4)
                self.assertEqual(n, 27)
                self.assertIs(table, lut)

    def test_report_lists_both_input_orders_and_all_blocks(self):
        from omni import fresh
        page = fresh.report(verify(corpus()))
        self.assertEqual(page.count('|7tiles|'), 66)
        self.assertEqual(page.count('|224|'), 66)
        self.assertIn('|7tiles|1|2|BA|YX|8|-2|6|缩小|', page)
        self.assertIn('|224|1|1|AB|XY|1|-7|-6|增大|', page)
