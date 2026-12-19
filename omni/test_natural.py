"""Synthetic event clocks for scoring the ungated five-image and text workload."""
from hashlib import sha256
import unittest

from omni.natural_check import verify


IMAGES = 'qrsuv'
PINS = 'scheduler entry classifier source binary table'.split()


def digest(label):
    return sha256(label.encode()).hexdigest()


def wave(origin, split, delay, idle, tiles, expected, binary):
    events = []

    def add(key, steps, at=None):
        clock = at if at is not None else (events[-1][-1] + 1 if events else origin)
        for action in steps.split():
            events.append([action, 'text' if key == 'w' else 'image', key, clock])
            clock += 1

    for key in IMAGES[:4]:
        add(key, 'put get dispatch start')
    add('v', 'put' if split else 'put get dispatch')

    def first_done():
        add('q', 'done publish')
        add('v', 'get dispatch start' if split else 'start')

    if idle:
        first_done()
        for key in 'rsuv':
            add(key, 'done publish')
    add('w', 'put')
    arrival = events[-1][-1]
    if not split and not idle:
        first_done()
    add('w', 'get dispatch')
    add('w', 'start', arrival + delay)
    # Deliberately reverse the advantage at publication. Only wait to
    # computation start counts for the paired difference.
    add('w', 'done publish', arrival + delay + (500 if split else 20))
    if split:
        add('w', 'drain')
    if not idle:
        if split:
            first_done()
        for key in 'rsuv':
            add(key, 'done publish')
    for key in [k for action, _, k, _ in events if action == 'publish']:
        if key != 'w' or not split:
            add(key, 'drain')
    return dict(limits={'image': 4, 'text': 1} if split else {'all': 5},
                pools={'image': 4, 'text': 1}, drivers=2 if split else 1,
                binary=binary, events=events, active=0 if idle else 4,
                inflight=0 if idle else 5, outputs=expected.copy(),
                calls={k: tiles for k in IMAGES}, guards=True)


def corpus(small=None, large=None, idle_count=0):
    pins = {k: digest(k) for k in PINS}
    loads = {'224': [], '7tiles': []}
    clock = 10_000
    for group in range(1, 6):
        for shape, tiles, deltas in [('224', 1, small), ('7tiles', 7, large)]:
            for index in range(1, 11):
                offset = len(loads[shape])
                delta = deltas[offset] if deltas is not None else 100
                tag = f'{shape}/{group}/{index}/'
                inputs = {k: digest('input/' + tag + k) for k in IMAGES}
                expected = {k: digest('output/' + tag + k) for k in IMAGES}
                expected['w'] = digest('query')
                order = 'AB' if index % 2 else 'BA'
                pair = dict(group=group, index=index, order=order, inputs=inputs, expected=expected)
                for key in order.lower():
                    delay = 1000 + delta if key == 'a' else 1000
                    pair[key] = wave(clock, key == 'b', delay, offset < idle_count,
                                     tiles, expected, pins['binary'])
                    clock += 10_000
                loads[shape].append(pair)
    return dict(pins=pins, loads=loads)


class NaturalCheckTests(unittest.TestCase):
    def test_forty_wins_suffice_and_ties_do_not_win(self):
        stats = verify(corpus(small=[0] * 10 + [100] * 40, idle_count=10))
        self.assertEqual(stats['verdict'], 'supported')
        small = stats['loads']['224']
        self.assertEqual(small['wins'], 40)
        self.assertEqual(small['delta_ns'], 100)
        self.assertEqual(small['mad_ns'], 0)
        self.assertTrue(small['passed'])

    def test_unblocked_losses_still_count(self):
        stats = verify(corpus(large=[-5] * 11 + [100] * 39, idle_count=11))
        self.assertEqual(stats['verdict'], 'refuted')
        self.assertTrue(stats['loads']['224']['passed'])
        self.assertEqual(stats['loads']['7tiles']['wins'], 39)
        self.assertFalse(stats['loads']['7tiles']['passed'])

    def test_strict_three_mad_boundary_in_nanoseconds(self):
        boundary = [20] * 13 + [30] * 24 + [40] * 13
        stats = verify(corpus(small=boundary, large=[n + 1 for n in boundary]))
        self.assertEqual(stats['verdict'], 'refuted')
        for shape, center, passed in [('224', 30, False), ('7tiles', 31, True)]:
            row = stats['loads'][shape]
            self.assertEqual(row['wins'], 50)
            self.assertEqual(row['delta_ns'], center)
            self.assertEqual(row['mad_ns'], 10)
            self.assertEqual(row['passed'], passed)

    def test_missing_pins_or_incomplete_pairs(self):
        for key in PINS:
            with self.subTest(key=key):
                doc = corpus()
                del doc['pins'][key]
                self.assertEqual(verify(doc)['verdict'], 'undetermined')
        doc = corpus()
        doc['loads']['7tiles'].pop()
        self.assertEqual(verify(doc)['verdict'], 'undetermined')
        doc = corpus()
        doc['loads']['224'][1]['order'] = 'AB'
        self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_arrival_and_timestamp_evidence(self):
        for key in ('active', 'inflight', 'binary'):
            with self.subTest(key=key):
                doc = corpus()
                del doc['loads']['224'][17]['b'][key]
                self.assertEqual(verify(doc)['verdict'], 'undetermined')
        doc = corpus()
        events = doc['loads']['7tiles'][1]['a']['events']
        events[:] = [e for e in events if e[:3] != ['start', 'text', 'w']]
        self.assertEqual(verify(doc)['verdict'], 'undetermined')
        doc = corpus()
        events = doc['loads']['224'][2]['b']['events']
        events[3][-1] = events[2][-1]
        self.assertEqual(verify(doc)['verdict'], 'undetermined')

    def test_corrupt_outputs_or_changed_call_count_refute(self):
        for arm, key in [('a', 'v'), ('b', 'w')]:
            with self.subTest(arm=arm, key=key):
                doc = corpus()
                doc['loads']['224'][49][arm]['outputs'][key] = digest('wrong')
                self.assertEqual(verify(doc)['verdict'], 'refuted')
        for shape, count in [('224', 2), ('7tiles', 6)]:
            with self.subTest(shape=shape):
                doc = corpus()
                doc['loads'][shape][0]['b']['calls']['s'] = count
                self.assertEqual(verify(doc)['verdict'], 'refuted')
        doc = corpus()
        doc['loads']['7tiles'][20]['a']['guards'] = False
        self.assertEqual(verify(doc)['verdict'], 'refuted')


class LutChecks(unittest.TestCase):
    def test_reference_digest_and_guard(self):
        from omni import natural as probe
        from random import Random
        table=probe.lut.lookup_table()
        images,inputs,expected=probe.prepare(Random(13),[(3,5),(2,4)],table)
        self.assertEqual(len(set(inputs.values())),5)
        probe.reset(images)
        for tiles in images.values():
            for (values,_,n,_),output in tiles:
                for i in range(n):
                    output[i+1]=table[values[i]]
        results=dict(images,w=b'query')
        self.assertEqual(probe.check_outputs(images,results),(expected,True))
        images['s'][0][1][-1]=0
        self.assertEqual(probe.check_outputs(images,results),(expected,False))
        images['s'][0][1][1]=11
        self.assertNotEqual(probe.check_outputs(images,results)[0]['s'],expected['s'])

    def test_report_remains_paired(self):
        from omni.natural import report
        doc=corpus(small=[-1]*11+[8]*39)
        text=report(doc,verify(doc))
        self.assertIn('39/50',text)
        self.assertIn('50/50',text)
