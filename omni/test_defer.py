"""Synthetic clocks and disjoint buffer intervals for deferred validation."""
import unittest

from omni.defer_check import verify
from omni.local_search import LOADS
from omni.test_ahead import IMAGES, PINS, arm, digest


def layout(shape, label):
    # Relative byte offsets are local to each block. The input is shared,
    # and the two output allocations are fixed by label across both plans.
    sizes = [3 * w * h for _ in IMAGES for w, h in LOADS[shape]]
    cursor = 0

    def allocate(lengths):
        nonlocal cursor
        intervals = []
        for n in lengths:
            intervals.append([cursor, n])
            cursor += n + 64
        return intervals

    inputs = allocate(sizes)
    outputs = {key: allocate([4 * n + 8 for n in sizes]) for key in 'ab'}
    return dict(input=inputs, output=outputs[label])


def wave(origin, label, shape, expected, binary, position, difference):
    trial = arm(origin, False, 650, 100, False, expected, len(LOADS[shape]), binary)
    # The first dispatch belongs to q. The first image to run is r.
    # Dispatch shifts by 10 ns, so using the enqueue time gives a wrong delta.
    for event in trial['events']:
        kind, lane, key, _ = event
        if lane != 'image' or key == 'v':
            continue
        if kind in ('get', 'dispatch'):
            event[-1] += 10 * position
        if kind == 'start':
            starts = dict(q=180, r=145 + position * (10 + difference), s=181, u=182)
            event[-1] = origin + starts[key]
    trial['events'].sort(key=lambda event: event[-1])
    trial['reset'] = [origin - 100, origin - 50]
    trial['layout'] = layout(shape, label)
    return trial


def corpus(ab=None, ba=None):
    # Per-block C and D signed differences, indexed within each order.
    pairs = {'AB': [(-9, 3)] * 25 if ab is None else ab,
             'BA': [(9, -3)] * 25 if ba is None else ba}
    pins = {key: digest('defer/' + key) for key in PINS}
    loads = {'224': [], '7tiles': []}
    clock = 10_000
    for group in range(1, 6):
        for shape in loads:
            for index in range(1, 11):
                offset = len(loads[shape])
                order = 'AB' if index % 2 else 'BA'
                plan = 'CD' if offset % 4 in (0, 3) else 'DC'
                c, d = pairs[order][offset // 2] if shape == '7tiles' else (1, -8)
                prefix = f'defer/{shape}/{group}/{index}/'
                inputs = {k: digest(prefix + k) for k in IMAGES}
                expected = {k: digest('result/' + prefix + k) for k in IMAGES}
                expected['w'] = digest('query')
                block = dict(group=group, index=index, order=order, plan=plan,
                             inputs=inputs, expected=expected)
                for treatment in plan:
                    arms = block[treatment] = {}
                    for position, label in enumerate(order.lower()):
                        arms[label] = wave(clock, label, shape, expected, pins['binary'],
                                           position, c if treatment == 'C' else d)
                        clock += 3000
                        if treatment == 'C':
                            arms[label]['check'] = [clock - 500, clock - 400]
                    if treatment == 'D':
                        second, first = reversed(order.lower())
                        arms[second]['check'] = [clock - 500, clock - 400]
                        arms[first]['check'] = [clock - 300, clock - 200]
                loads[shape].append(block)
    return dict(pins=pins, loads=loads)


class DeferredCheckTests(unittest.TestCase):
    def test_signed_differences_by_execution_order_and_absolute_gain(self):
        result = verify(corpus())
        self.assertEqual(result['verdict'], 'supported')
        rows = result['loads']['7tiles']['rows']
        self.assertEqual(len(rows), 50)
        for i, (order, plan) in enumerate([('AB', 'CD'), ('BA', 'DC'),
                                            ('AB', 'DC'), ('BA', 'CD')]):
            row = rows[i]
            self.assertEqual((row['order'], row['plan']), (order, plan))
            self.assertEqual((row['c'], row['d']), (-9, 3) if order == 'AB' else (9, -3))
            self.assertEqual(row['gain'], 6)
        for order in ('AB', 'BA'):
            summary = result['loads']['7tiles']['orders'][order]
            self.assertEqual(summary['wins'], 25)
            self.assertEqual(summary['median_ns'], 6)
            self.assertEqual(result['loads']['224']['orders'][order]['wins'], 0)

    def test_twenty_wins_and_five_sign_reversals_with_equal_magnitude(self):
        edge = [(5, -4)] * 20 + [(-7, 7)] * 5
        result = verify(corpus(ab=edge, ba=edge))
        self.assertEqual(result['verdict'], 'supported')
        for stats in result['loads']['7tiles']['orders'].values():
            self.assertEqual(stats['wins'], 20)
            self.assertEqual(stats['median_ns'], 1)

    def test_one_failing_order_cannot_be_rescued_by_the_other(self):
        weak = [(8, -3)] * 19 + [(-4, 6)] * 6
        for order in ('AB', 'BA'):
            with self.subTest(order=order):
                result = verify(corpus(**{order.lower(): weak}))
                self.assertEqual(result['verdict'], 'refuted')
                summary = result['loads']['7tiles']['orders'][order]
                self.assertEqual(summary['wins'], 19)
                self.assertEqual(summary['median_ns'], 5)

    def test_immediate_and_deferred_timing_are_not_interchangeable(self):
        for treatment in ('C', 'D'):
            with self.subTest(treatment=treatment):
                doc = corpus()
                arms = doc['loads']['7tiles'][1][treatment]  # BA
                if treatment == 'C':
                    # Move the first check to after the second one.
                    end = arms['a']['check'][1]
                    arms['b']['check'] = [end + 1, end + 2]
                else:
                    # Move the deferred check into the gap between arms.
                    end = arms['b']['events'][-1][-1]
                    arms['b']['check'] = [end + 1, end + 2]
                self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_reset_and_validation_must_be_separate_from_timed_execution(self):
        for field, clock in [('reset', 0), ('check', -1)]:
            with self.subTest(field=field):
                doc = corpus()
                trial = doc['loads']['7tiles'][0]['C']['a']
                stamp = trial['events'][clock][-1]
                trial[field] = [stamp - 1, stamp + 1]
                self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_output_overlap_and_shared_input_aliasing(self):
        for target in ('input', 'output'):
            with self.subTest(target=target):
                doc = corpus()
                block = doc['loads']['7tiles'][0]
                for treatment in 'CD':
                    base, length = block[treatment]['a']['layout'][target][0]
                    # Four bytes of overlap, with the interval size intact.
                    block[treatment]['b']['layout']['output'][0][0] = base + length - 4
                self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_unshared_or_wrong_sized_buffers(self):
        for target, field in [('input', 0), ('output', 0), ('output', 1)]:
            with self.subTest(target=target, field=field):
                doc = corpus()
                block = doc['loads']['7tiles'][2]
                block['D']['b']['layout'][target][3][field] += 4
                self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_missing_signals_or_changed_plan(self):
        for field in ('plan', 'check', 'layout', 'active', 'binary', 'dispatch'):
            with self.subTest(field=field):
                doc = corpus()
                block = doc['loads']['7tiles'][0]
                trial = block['D']['a']
                if field == 'plan':
                    block['plan'] = 'DC'
                elif field == 'dispatch':
                    events = trial['events']
                    events[:] = [e for e in events if e[:3] != ['dispatch', 'image', 'q']]
                else:
                    del trial[field]
                self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_output_call_count_and_guard_failure(self):
        for treatment, field in [('D', 'outputs'), ('C', 'calls'), ('D', 'guards')]:
            with self.subTest(field=field):
                doc = corpus()
                trial = doc['loads']['7tiles'][49][treatment]['b']
                if field == 'outputs':
                    trial[field]['v'] = digest('wrong result')
                elif field == 'calls':
                    trial[field]['r'] = 6
                else:
                    trial[field] = False
                self.assertEqual(verify(doc)['verdict'], 'refuted')


class HarnessTests(unittest.TestCase):
    def test_both_methods_use_the_same_two_verified_destinations(self):
        import ctypes
        import random
        from unittest.mock import patch
        from omni import defer, natural
        from omni import local_search as lut

        original = natural.check_outputs
        tables = lut.lookup_table()
        images, _, expected = natural.prepare(random.Random(3), [(2, 2)], tables)
        buffers = {'a': images, 'b': defer.second_outputs(images)}
        trace = []

        class Engine:
            def wave(self, messages, storage, binary):
                trace.append('run-' + ('a' if storage is images else 'b'))
                natural.reset(storage)
                for tiles in storage.values():
                    for (x, ptr, n, table), _ in tiles:
                        ctypes.memmove(ptr, lut.reference(bytes(x), table), n * 4)
                outputs, guards = natural.check_outputs(storage, dict(storage, w=b'query'))
                return dict(outputs=outputs, guards=guards)

        def observe(storage, results):
            trace.append('check-' + ('a' if storage is images else 'b'))
            return original(storage, results)

        engines = dict(a=Engine(), b=Engine())
        with patch.object(natural, 'check_outputs', observe):
            c = defer.pair(engines, [], buffers, '', 'BA', 'C')
            d = defer.pair(engines, [], buffers, '', 'BA', 'D')
            self.assertIs(natural.check_outputs, observe)
        self.assertEqual(trace, ['run-b', 'check-b', 'run-a', 'check-a',
                                 'run-b', 'run-a', 'check-a', 'check-b'])
        for label in 'ab':
            self.assertEqual(c[label]['layout'], d[label]['layout'])
            for arms in (c, d):
                self.assertEqual(arms[label]['outputs'], expected)
                self.assertTrue(arms[label]['guards'])
        self.assertNotEqual(c['a']['layout']['output'], c['b']['layout']['output'])

    def test_report_retains_ties_and_negative_examples(self):
        from omni import defer
        doc = corpus(ab=[(2, 2), (3, 5)] + [(9, 3)] * 23)
        overview = defer.context(doc)
        page = defer.report(verify(doc), overview)
        self.assertEqual(overview['224']['extra_bytes'], 5 * (224 * 224 * 12 + 8))
        self.assertIn('|7tiles|1|1|AB|CD|2|2|0|', page)
        self.assertIn('|7tiles|1|3|AB|DC|3|5|-2|', page)
