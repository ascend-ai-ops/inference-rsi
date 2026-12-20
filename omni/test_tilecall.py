"""Synthetic tile counts, foreign-call counts and per-image timing evidence."""
import unittest

from omni.test_ahead import IMAGES, PINS, arm, digest
from omni.test_defer import layout
from omni.tilecall_check import verify


def trial(origin, shape, label, batch, wait, expected, binary):
    tiles = 7 if shape == '7tiles' else 1
    batched = label == 'b' and tiles > 1
    record = arm(origin, False, batch, wait, False, expected, tiles, binary)
    # The second image starts first. The text and fifth image each publish
    # at times distinct from the last image publication.
    for event in record['events']:
        action, lane, key, _ = event
        if action == 'start' and lane == 'image' and key != 'v':
            if key == 'q':
                event[-1] = origin + 50
            elif label == 'b':
                event[-1] += 8
    record['events'].sort(key=lambda row: row[-1])
    record.update(layout=layout(shape, label), reset=[origin - 100, origin - 50],
                  check=[origin + 2200, origin + 2300],
                  foreign=dict.fromkeys(IMAGES, 1 if batched else tiles), build={})
    if batched:
        spans = dict(q=(65, 66, 214), r=(67, 68, 196), s=(69, 70, 280),
                     u=(71, 72, 290), v=(240, 245, 380))
        record['build'] = {k: [origin + n for n in span] for k, span in spans.items()}
    return record


def corpus(deltas=None, text_penalty=0):
    pins = {key: digest('tilecall/' + key) for key in PINS}
    loads = {'224': [], '7tiles': []}
    clock = 10_000
    for group in range(1, 6):
        for shape in loads:
            for index in range(1, 11):
                offset = len(loads[shape])
                order = 'AB' if index % 2 else 'BA'
                # The reference loses all 50 pairs. Only its correctness matters.
                delta = -20 if shape == '224' else (100 if deltas is None else deltas[offset])
                prefix = f'tilecall/{shape}/{group}/{index}/'
                inputs = {k: digest(prefix + k) for k in IMAGES}
                expected = {k: digest('output/' + prefix + k) for k in IMAGES}
                expected['w'] = digest('query')
                pair = dict(group=group, index=index, order=order, inputs=inputs, expected=expected)
                for label in order.lower():
                    batch = 700 + (delta if label == 'a' else 0)
                    wait = 100 + (text_penalty if label == 'b' and shape == '7tiles' else 0)
                    pair[label] = trial(clock, shape, label, batch, wait, expected, pins['binary'])
                    clock += 3000
                loads[shape].append(pair)
    return dict(pins=pins, loads=loads)


class TileCallTests(unittest.TestCase):
    def test_reference_is_for_correctness_and_rows_keep_label_order(self):
        result = verify(corpus())
        self.assertEqual(result['verdict'], 'supported')
        self.assertEqual(result['loads']['224']['wins'], 0)
        rows = result['loads']['7tiles']['rows']
        self.assertEqual(len(rows), 50)
        self.assertEqual(rows[0], [800, 700, 100, 100, 31, 39])
        self.assertEqual(rows[1], rows[0])

    def test_exactly_twenty_each_order_with_equal_text_wait(self):
        result = verify(corpus([0] * 10 + [20] * 40))
        self.assertEqual(result['verdict'], 'supported')
        stats = result['loads']['7tiles']
        self.assertEqual(stats['wins'], 40)
        for order in ('AB', 'BA'):
            self.assertEqual(stats['orders'][order]['wins'], 20)

    def test_overall_wins_cannot_mask_a_failing_order(self):
        for offset, order in enumerate(('AB', 'BA')):
            with self.subTest(order=order):
                deltas = [10] * 50
                deltas[offset:12:2] = [-2] * 6
                result = verify(corpus(deltas))
                self.assertEqual(result['verdict'], 'refuted')
                stats = result['loads']['7tiles']
                self.assertEqual(stats['wins'], 44)
                self.assertEqual(stats['orders'][order]['wins'], 19)

    def test_three_mads_must_be_strictly_exceeded(self):
        for center, verdict in [(30, 'refuted'), (31, 'supported')]:
            deltas = [center - 10] * 13 + [center] * 24 + [center + 10] * 13
            result = verify(corpus(deltas))
            self.assertEqual(result['verdict'], verdict)
            stats = result['loads']['7tiles']
            self.assertEqual((stats['delta_ns'], stats['mad_ns']), (center, 10))

    def test_text_wait_increases_by_one_nanosecond(self):
        self.assertEqual(verify(corpus(text_penalty=1))['verdict'], 'refuted')

    def test_foreign_calls_and_completed_tiles_are_distinct(self):
        for shape, label, key, value in [('7tiles', 'a', 'foreign', 1),
                                         ('7tiles', 'b', 'foreign', 7),
                                         ('7tiles', 'b', 'calls', 1),
                                         ('7tiles', 'a', 'calls', 6),
                                         ('224', 'b', 'foreign', 2),
                                         ('224', 'a', 'calls', 0)]:
            with self.subTest(shape=shape, label=label, field=key):
                doc = corpus()
                doc['loads'][shape][0][label][key]['r'] = value
                self.assertEqual(verify(doc)['verdict'], 'refuted')

    def test_descriptors_must_be_timed_inside_their_own_image(self):
        for field, value in [(0, 50), (1, 65), (2, 220)]:
            with self.subTest(field=field):
                doc = corpus()
                record = doc['loads']['7tiles'][1]['b']
                start = record['events'][0][-1]
                record['build']['q'][field] = start + value
                self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_missing_evidence(self):
        for field in ('build', 'foreign', 'active', 'binary', 'dispatch'):
            with self.subTest(field=field):
                doc = corpus()
                record = doc['loads']['7tiles'][2]['b']
                if field == 'dispatch':
                    events = record['events']
                    events[:] = [e for e in events if e[:3] != ['dispatch', 'image', 'v']]
                else:
                    del record[field]
                self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_outputs_and_sentinels_for_both_sizes(self):
        for shape in ('224', '7tiles'):
            for field in ('guards', 'outputs'):
                with self.subTest(shape=shape, field=field):
                    doc = corpus()
                    record = doc['loads'][shape][49]['b']
                    if field == 'guards':
                        record[field] = False
                    else:
                        record[field]['v'] = digest('wrong')
                    self.assertEqual(verify(doc)['verdict'], 'refuted')

    def test_memory_and_immediate_check_evidence(self):
        for change in ('input', 'overlap', 'length', 'reset', 'late', 'order'):
            with self.subTest(change=change):
                doc = corpus()
                pair = doc['loads']['7tiles'][0]
                a, b = pair['a'], pair['b']
                if change == 'input':
                    b['layout']['input'][1][0] += 4
                elif change == 'overlap':
                    base, size = a['layout']['output'][0]
                    b['layout']['output'][0][0] = base + size - 4
                elif change == 'length':
                    a['layout']['output'][1][1] -= 8
                elif change == 'reset':
                    a['reset'][1] = a['events'][0][-1]
                elif change == 'late':
                    a['check'] = [n + 200 for n in b['check']]
                else:
                    pair['order'] = 'BA'
                self.assertEqual(verify(doc)['verdict'], 'undetermined')


class TileCallHarnessTests(unittest.TestCase):
    def test_same_compiled_kernel_different_shapes_and_remainders(self):
        from pathlib import Path
        import random
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from omni import natural, tilecall

        with TemporaryDirectory() as work:
            lib, info = tilecall.build(Path(work))
            self.assertTrue(info['same_kernel'])
            self.assertIn('-fno-lto', info['flags'])
            self.assertIn('-fno-lto', info['link'])
            self.assertEqual(set(info['objects']), {'lookup.o', 'tiles.o'})
            table = tilecall.lut.lookup_table()
            for count in (1, 7):
                images, _, expected = natural.prepare(random.Random(241),
                                                      [(n, 1) for n in range(1, count + 1)], table)
                natural.reset(images)
                engine = tilecall.PerImage.__new__(tilecall.PerImage)
                engine.fn, engine.batch = lib.unroll4, lib.lookup_image
                engine.mark = lambda action, key: None
                engine.foreign = dict.fromkeys(images, 0)
                engine.calls = dict.fromkeys(images, 0)
                engine.build_times = {}
                engine.lanes = dict.fromkeys(images, 'image')
                engine.images = images
                results = {k: engine.compute(SimpleNamespace(request_id=k)) for k in images}
                self.assertEqual(natural.check_outputs(images, dict(results, w=b'query')),
                                 (expected, True))
                self.assertEqual(engine.calls, dict.fromkeys(images, count))
                if count == 7:
                    self.assertEqual(engine.foreign, dict.fromkeys(images, 1))
                    self.assertEqual(set(engine.build_times), set(images))
                else:
                    self.assertEqual(engine.build_times, {})

    def test_report_covers_first_and_last_pairs(self):
        from omni import tilecall
        doc = corpus()
        counts = tilecall.diagnostics(doc)
        self.assertEqual(counts['7tiles']['a']['foreign'], 1750)
        self.assertEqual(counts['7tiles']['b']['foreign'], 250)
        self.assertEqual(counts['7tiles']['b']['tiles'], 1750)
        self.assertEqual(counts['7tiles']['b']['spans'], 250)
        page = tilecall.report(verify(doc), counts)
        self.assertIn('|7tiles|1|1|AB|', page)
        self.assertIn('|7tiles|5|10|BA|', page)
